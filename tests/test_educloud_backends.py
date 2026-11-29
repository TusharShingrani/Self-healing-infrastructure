"""Offline tests of the EduCloud multi-backend path (broker plugin, journal, controller side).

Fakes stand in for HAProxy, systemd and the observer. These are not live evidence;
experiments/educloud_rehearsal.py exercises real HAProxy and the real broker.
"""
import secrets
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from platform_healer.edu_healer import EduCloud
from platform_healer.leases import Broker
from platform_healer.model import authenticate
from platform_healer.plugins.gateway_backends import GatewayBackends

SPEC = {'id': 'gateway-backends', 'kind': 'gateway_backends', 'namespace': 'platform-healer-gateway',
        'replicas': ['r1', 'r2', 'r3', 'r4']}
HEADER = ('# pxname,svname,qcur,qmax,scur,smax,slim,stot,bin,bout,dreq,dresp,ereq,econ,eresp,wretr,wredis,'
          'status,weight,act,bck,chkfail,chkdown,lastchg,downtime,qlimit,pid,iid,sid,throttle,lbtot,tracked,type,'
          'rate,rate_lim,rate_max,check_status,check_code,check_duration,hrsp_1xx,hrsp_2xx,hrsp_3xx,hrsp_4xx,'
          'hrsp_5xx,hrsp_other,hanafail,req_rate,req_rate_max,req_tot,cli_abrt,srv_abrt,comp_in,comp_out,comp_byp,'
          'comp_rsp,lastsess,last_chk,last_agt,qtime,ctime,rtime,ttime')


class FakeHost:
    def __init__(self):
        self.admin = {'r1': 'ready', 'r2': 'ready', 'r3': 'ready', 'r4': 'maint'}
        self.up = {'r1': True, 'r2': True, 'r3': True, 'r4': False}
        self.active = {'r1': True, 'r2': True, 'r3': True, 'r4': False}
        self.faults = {}
        self.commands = []
        self.window_ok = True

    def identity(self):
        return 'gateway-identity'

    def runtime(self, command):
        self.commands.append(command)
        if command == 'show stat':
            rows = [HEADER]
            for r in ('r1', 'r2', 'r3', 'r4'):
                status = {'maint': 'MAINT', 'drain': 'DRAIN'}.get(self.admin[r], 'UP' if self.up[r] else 'DOWN')
                fields = ['upstream', r] + ['0'] * 15 + [status] + ['0'] * 44
                fields[36] = 'L7OK'
                rows.append(','.join(fields))
            return '\n'.join(rows)
        _, _, target, _, state = command.split()
        self.admin[target.split('/')[1]] = state
        return ''

    def unit(self, replica, verb):
        if verb == 'is-active':
            return self.active[replica]
        self.commands.append(f'{verb} {replica}')
        self.active[replica] = verb != 'stop'
        self.up[replica] = verb != 'stop'
        return True

    def probe(self, replica):
        ok = self.active[replica]
        return {'ok': ok, 'latency_ms': 1.0, 'workers': 100, 'busy': 0, 'waiting': 0, 'error': '' if ok else 'down'}

    def window(self):
        return {'target': 'http://10.203.0.2:18080', 'time': time.time() if self.window_ok else 0,
                'requests': 100, 'success_rate': 1.0, 'p95_ms': 3.0, 'rps': 10.0, 'window_s': 10}

    def ports(self):
        return {'range': [40000, 40015], 'range_size': 16, 'used_ports': 1, 'active_connections': 0}

    def clear_fault(self, replica, force=False):
        if force or not self.faults.get(replica, {}).get('sticky'):
            self.faults.pop(replica, None)


class Plugin(unittest.TestCase):
    def setUp(self):
        self.host = FakeHost()
        self.plugin = GatewayBackends(SPEC, self.host)

    def test_only_the_reviewed_layout_is_admitted(self):
        with self.assertRaises(ValueError):
            GatewayBackends(dict(SPEC, replicas=['r1', 'r9']), self.host)
        with self.assertRaises(ValueError):
            GatewayBackends(dict(SPEC, id='other'), self.host)

    def test_never_removes_the_last_serving_replica(self):
        self.host.admin.update(r1='maint', r2='maint')
        with self.assertRaisesRegex(ValueError, 'last serving'):
            self.plugin.validate({'op': 'state', 'replica': 'r3', 'state': 'drain'})

    def test_restart_requires_the_replica_out_of_rotation(self):
        with self.assertRaisesRegex(ValueError, 'out of rotation'):
            self.plugin.validate({'op': 'restart', 'replica': 'r2'})
        self.host.admin['r2'] = 'maint'
        self.plugin.validate({'op': 'restart', 'replica': 'r2'})

    def test_replace_requires_an_idle_spare_and_rejects_free_form_input(self):
        with self.assertRaisesRegex(ValueError, 'not idle'):
            self.plugin.validate({'op': 'replace', 'replica': 'r2', 'spare': 'r3'})
        for bad in ({'op': 'shell', 'replica': 'r2'}, {'op': 'restart', 'replica': 'r2', 'command': 'x'},
                    {'op': 'state', 'replica': 'r9', 'state': 'ready'}, {'op': 'state', 'replica': 'r2', 'state': 'del'}):
            with self.assertRaises(ValueError):
                self.plugin.validate(bad)

    def test_stale_independent_evidence_blocks_every_operation(self):
        self.host.window_ok = False
        self.assertFalse(self.plugin.sample().valid())
        with self.assertRaisesRegex(ValueError, 'Fresh independent'):
            self.plugin.validate({'op': 'state', 'replica': 'r2', 'state': 'drain'})

    def test_replace_promotes_spare_and_retires_old(self):
        self.host.admin['r2'] = 'maint'
        operation = {'op': 'replace', 'replica': 'r2', 'spare': 'r4'}
        self.plugin.apply(operation)
        self.assertTrue(self.plugin.readback(operation))
        self.assertEqual((self.host.admin['r4'], self.host.active['r2']), ('ready', False))

    def test_restart_clears_a_transient_fault_but_keeps_a_sticky_one(self):
        self.host.admin['r2'] = 'maint'
        self.host.faults = {'r2': {'error_rate': 0.7}}
        self.plugin.apply({'op': 'restart', 'replica': 'r2'})
        self.assertNotIn('r2', self.host.faults)
        self.host.faults = {'r2': {'error_rate': 0.7, 'sticky': True}}
        self.plugin.apply({'op': 'restart', 'replica': 'r2'})
        self.assertIn('r2', self.host.faults)


class Signed(unittest.TestCase):
    """Controller signs, root broker re-validates, journals and completes."""

    def setUp(self):
        self.host = FakeHost()
        self.key = secrets.token_bytes(32)
        self.broker = Broker(':memory:', self.key, {'gateway-backends': GatewayBackends(SPEC, self.host)})
        self.addCleanup(self.broker.db.close)
        sent = self.sent = []
        broker, plugin = self.broker, self.broker.plugins['gateway-backends']

        class Client:
            def request(self, path, data=None):
                if path == '/sample/gateway-backends':
                    return plugin.sample().json()
                sent.append(data)
                return broker.execute(data)
        self.edu = EduCloud(Client(), self.key, {'baseline': [40000, 40015], 'expanded': [40000, 40255]})

    def test_signed_backend_operation_completes_without_a_lease(self):
        self.edu.set_state('r2', 'maint')
        [envelope] = self.sent
        payload = authenticate(envelope, self.key)
        self.assertEqual(payload['parameters'], {'value': {'op': 'state', 'replica': 'r2', 'state': 'maint'}})
        [row] = self.broker.db.execute('SELECT status FROM operations').fetchall()
        self.assertEqual(row[0], 'completed')
        self.assertEqual(self.broker.active(), [])

    def test_refused_operation_is_journalled_and_raised(self):
        self.host.admin.update(r1='maint', r3='maint')
        with self.assertRaisesRegex(ValueError, 'last serving'):
            self.edu.set_state('r2', 'drain')
        self.assertEqual(self.broker.db.execute('SELECT count(*) FROM refusals').fetchone()[0], 1)

    def test_stale_compare_and_set_value_is_refused(self):
        self.edu._sample('gateway-backends')
        sample = self.broker.plugins['gateway-backends'].sample()
        self.host.admin['r3'] = 'drain'   # someone changed the layout after the controller looked
        from platform_healer.model import intent
        envelope = intent('gateway-backends', sample.identity, 'backend_operation', sample.metrics['control_value'],
                          {'value': {'op': 'state', 'replica': 'r2', 'state': 'drain'}}, 'test', self.key, lease=5)
        with self.assertRaisesRegex(ValueError, 'Compare-and-set'):
            self.broker.execute(envelope)

    def test_observation_uses_the_spare_and_shared_port_pool(self):
        obs = self.edu.observe()
        self.assertFalse(obs.elastic)
        self.assertEqual(obs.spares, ('r4',))
        self.assertEqual(obs.servers['r1'].pool_size, 16)


if __name__ == '__main__':
    unittest.main()
