"""Offline tests of the multi-fault healer. Mocked environments are not live evidence."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from platform_healer.healing.detect import Thresholds, diagnose
from platform_healer.healing.haproxy import HAProxyRuntime
from platform_healer.healing.healer import Healer
from platform_healer.healing.memory import Memory
from platform_healer.healing.model import ClientView, Observation, Probe, ServerView


def server(name, replica=None, role='primary', status='UP', admin='ready', responses=0, errors=0, econ=0,
           pool_used=2, pool_size=64, probe=None, scur=0):
    return ServerView(name=name, replica=replica or name, role=role, status=status, admin=admin, check='L7OK',
                      weight=1, scur=scur, qcur=0, econ=econ, eresp=0, hrsp_5xx=errors, responses=responses,
                      rtime_ms=50, pool_size=pool_size, pool_used=pool_used,
                      direct=probe if probe is not None else Probe(True, 2.0, 8, 1, 0))


GOOD = ClientView(3, 200, 1.0, 90.0, 66.0)
BAD = ClientView(3, 200, 0.7, 90.0, 66.0)


def obs(t, servers, client=GOOD, max_replicas=6):
    return Observation(t, 'app', {s.name: s for s in servers}, client, max_replicas)


class Diagnosis(unittest.TestCase):
    def test_stale_telemetry_is_never_healthy_or_actionable(self):
        broken = Observation(1, '', {}, GOOD, 6, error='socket refused')
        [finding] = diagnose([broken])
        self.assertEqual(finding.fault, 'telemetry_unavailable')
        self.assertFalse(finding.actionable)

    def test_dead_replica_needs_a_failed_direct_probe(self):
        dead = Probe(False, error='process exited')
        history = [obs(0, [server('r1'), server('r2', status='DOWN', probe=dead)]),
                   obs(3, [server('r1'), server('r2', status='DOWN', probe=dead)])]
        self.assertEqual([(f.fault, f.subject) for f in diagnose(history)], [('replica_down', 'r2')])

    def test_down_in_haproxy_but_alive_with_full_pool_is_port_exhaustion(self):
        before = [server('r1'), server('r2')]
        after = [server('r1', status='DOWN', econ=9, pool_used=64), server('r2')]
        findings = diagnose([obs(0, before), obs(3, after, BAD)])
        self.assertEqual([(f.fault, f.subject) for f in findings], [('source_port_exhaustion', 'r1')])

    def test_port_exhaustion_on_several_replicas_is_one_backend_finding(self):
        before = [server('r1'), server('r2')]
        after = [server('r1', status='DOWN', econ=4, pool_used=64), server('r2', status='DOWN', econ=5, pool_used=63)]
        [finding] = diagnose([obs(0, before), obs(3, after, BAD)])
        self.assertEqual((finding.fault, finding.subject), ('source_port_exhaustion', 'backend'))
        self.assertEqual(set(finding.evidence['replicas']), {'r1', 'r2'})

    def test_localised_errors_are_an_error_storm(self):
        before = [server('r1', responses=100), server('r2', responses=100), server('r3', responses=100)]
        after = [server('r1', responses=130), server('r2', responses=130, errors=20), server('r3', responses=130)]
        findings = diagnose([obs(0, before), obs(3, after, BAD)])
        self.assertEqual([(f.fault, f.subject) for f in findings], [('error_storm', 'r2')])

    def test_errors_everywhere_are_a_shared_dependency_not_replica_faults(self):
        before = [server(n, responses=100) for n in ('r1', 'r2', 'r3')]
        after = [server(n, responses=130, errors=25) for n in ('r1', 'r2', 'r3')]
        [finding] = diagnose([obs(0, before), obs(3, after, BAD)])
        self.assertEqual(finding.fault, 'shared_dependency_failure')
        self.assertFalse(finding.actionable)

    def test_errors_without_a_clean_peer_are_not_blamed_on_one_replica(self):
        before = [server(n, responses=100) for n in ('r1', 'r2', 'r3')]
        after = [server('r1', responses=130, errors=12), server('r2', responses=130, errors=20),
                 server('r3', responses=130, errors=3)]
        self.assertNotIn('error_storm', [f.fault for f in diagnose([obs(0, before), obs(3, after, BAD)])])

    def test_slow_replica_is_relative_to_peers(self):
        slow = Probe(True, 700.0, 8, 8, 4)
        history = [obs(0, [server('r1'), server('r2', probe=slow), server('r3')])] * 2
        self.assertEqual([(f.fault, f.subject) for f in diagnose(history)], [('slow_replica', 'r2')])

    def test_saturation_needs_user_impact_and_busy_workers(self):
        busy = Probe(True, 2.0, 8, 8, 6)
        slow_users = ClientView(3, 300, 1.0, 400.0, 100.0)
        history = [obs(0, [server('r1', probe=busy), server('r2', probe=busy)], slow_users)] * 2
        [finding] = diagnose(history)
        self.assertEqual(finding.fault, 'capacity_saturation')
        self.assertEqual(finding.evidence['demand'], 28)
        self.assertEqual(diagnose([obs(0, [server('r1', probe=busy), server('r2', probe=busy)], GOOD)] * 2), [])

    def test_unexplained_user_impact_is_escalated_not_repaired(self):
        history = [obs(0, [server('r1'), server('r2')], BAD)] * 2
        [finding] = diagnose(history)
        self.assertEqual(finding.fault, 'unexplained_degradation')
        self.assertFalse(finding.actionable)


class FakeLab:
    """A tiny model of the lab: replicas with faults, and a call log."""

    def __init__(self, replicas=('r1', 'r2', 'r3')):
        self.t = 0.0
        self.calls = []
        self.replicas = {r: {'fault': None, 'sticky': False, 'state': 'ready', 'responses': 0, 'errors': 0, 'alive': True}
                         for r in replicas}
        self.counter = len(replicas)

    def clock(self):
        return self.t

    def observe(self):
        servers, impacted = [], False
        for name, r in self.replicas.items():
            if r['state'] == 'ready' and r['alive']:
                r['responses'] += 30
                if r['fault'] == 'errors':
                    r['errors'] += 20
                    impacted = True
            probe = Probe(True, 2.0, 8, 1, 0) if r['alive'] else Probe(False, error='process exited')
            status = 'UP' if r['alive'] else 'DOWN'
            if r['state'] == 'maint':
                status = 'MAINT'
            servers.append(server(name, status=status, admin=r['state'], responses=r['responses'],
                                  errors=r['errors'], probe=probe))
        return obs(self.t, servers, BAD if impacted else GOOD)

    # Actuator
    def set_state(self, slot, state):
        self.calls.append(('set_state', slot, state))
        self.replicas[slot]['state'] = state

    def restart_replica(self, replica):
        self.calls.append(('restart', replica))
        r = self.replicas[replica]
        r['alive'] = True
        if not r['sticky']:
            r['fault'] = None

    def replace_replica(self, replica):
        self.counter += 1
        name = f'r{self.counter}'
        self.calls.append(('replace', replica, name))
        self.replicas.pop(replica)
        self.replicas[name] = {'fault': None, 'sticky': False, 'state': 'ready', 'responses': 0, 'errors': 0, 'alive': True}
        return name

    def add_replica(self):
        raise AssertionError('not expected')

    def remove_replica(self, replica):
        self.replicas.pop(replica, None)

    def extend_pool(self, replica, ports):
        raise AssertionError('not expected')

    def remove_slot(self, slot):
        raise AssertionError('not expected')


def run(healer, lab, ticks):
    for _ in range(ticks):
        lab.t += 1
        healer.tick()


class Loop(unittest.TestCase):
    def make(self, mode='auto', memory=None):
        lab = FakeLab()
        memory = memory or Memory()
        self.addCleanup(memory.close)
        healer = Healer(lab.observe, lab, memory, mode=mode, clock=lab.clock, cooldown_s=0)
        run(healer, lab, 4)
        return lab, healer

    def test_error_storm_is_repaired_and_verified_then_learned(self):
        lab, healer = self.make()
        lab.replicas['r2']['fault'] = 'errors'
        run(healer, lab, 15)
        self.assertIn(('restart', 'r2'), lab.calls)
        [closed] = [i for i in healer.closed if i['fault'] == 'error_storm']
        self.assertEqual(closed['state'], 'resolved')
        self.assertEqual(healer.memory.stats('error_storm', 'restart_replica')['successes'], 1)

    def test_observe_mode_plans_but_executes_nothing(self):
        lab, healer = self.make(mode='observe')
        lab.replicas['r2']['fault'] = 'errors'
        run(healer, lab, 10)
        self.assertEqual(lab.calls, [])
        [inc] = healer.incidents.values()
        self.assertEqual(inc['state'], 'observing')
        self.assertEqual(inc['plan']['action'], 'restart_replica')

    def test_sticky_fault_rolls_back_and_climbs_the_ladder(self):
        lab, healer = self.make()
        lab.replicas['r2'].update(fault='errors', sticky=True)
        run(healer, lab, 30)
        names = [c[0] for c in lab.calls]
        self.assertIn('restart', names)
        self.assertIn('replace', names)
        self.assertLess(names.index('restart'), names.index('replace'))
        self.assertEqual(healer.memory.stats('error_storm', 'restart_replica'), {'attempts': 1, 'successes': 0, 'mean_recovery_s': None})

    def test_learning_reorders_the_ladder(self):
        memory = Memory()
        for _ in range(2):
            memory.record('error_storm', 'restart_replica', False)
        lab, healer = self.make(memory=memory)
        lab.replicas['r2']['fault'] = 'errors'
        run(healer, lab, 6)
        [inc] = [i for i in list(healer.incidents.values()) + list(healer.closed) if i['fault'] == 'error_storm']
        self.assertEqual(inc['attempts'][0].action, 'replace_replica')
        self.assertTrue(any('learned' in o for o in inc['plan']['options']))

    def test_assist_mode_waits_for_approval_of_medium_risk(self):
        memory = Memory()
        for _ in range(2):
            memory.record('error_storm', 'restart_replica', False)
        lab, healer = self.make(mode='assist', memory=memory)
        lab.replicas['r2']['fault'] = 'errors'
        run(healer, lab, 6)
        [inc] = healer.incidents.values()
        self.assertEqual(inc['state'], 'awaiting_approval')
        self.assertEqual([c for c in lab.calls if c[0] == 'replace'], [])
        healer.approve(inc['id'], 'tester')
        run(healer, lab, 2)
        self.assertEqual(len([c for c in lab.calls if c[0] == 'replace']), 1)

    def test_shared_dependency_is_escalated_without_any_effect(self):
        lab, healer = self.make()
        for r in lab.replicas.values():
            r['fault'] = 'errors'
        run(healer, lab, 10)
        self.assertEqual(lab.calls, [])
        [inc] = healer.incidents.values()
        self.assertEqual((inc['fault'], inc['state']), ('shared_dependency_failure', 'escalated'))

    def test_action_budget_stops_flapping(self):
        lab = FakeLab()
        memory = Memory()
        self.addCleanup(memory.close)
        healer = Healer(lab.observe, lab, memory, clock=lab.clock, cooldown_s=0, budget=1)
        run(healer, lab, 3)
        lab.replicas['r2'].update(fault='errors', sticky=True)
        run(healer, lab, 30)
        self.assertEqual(len([c for c in lab.calls if c[0] in ('restart', 'replace')]), 1)
        self.assertTrue(any('budget' in e['text'] for e in healer.events))

    def test_stale_telemetry_blocks_effects(self):
        lab, healer = self.make()
        lab.replicas['r2']['fault'] = 'errors'
        healer.observe_fn = lambda: (_ for _ in ()).throw(OSError('stats socket gone'))
        run(healer, lab, 10)
        self.assertEqual(lab.calls, [])


class Runtime(unittest.TestCase):
    def test_runtime_commands_reject_injection_and_out_of_bounds_values(self):
        runtime = HAProxyRuntime('/nonexistent.sock', 'app')
        with self.assertRaises(ValueError):
            runtime.set_state('r1/x; shutdown', 'ready')
        with self.assertRaises(ValueError):
            runtime.set_state('r1', 'delete')
        with self.assertRaises(ValueError):
            runtime.add_server('r9', '10.0.0.5', 19109, 20800, 20863, 64)
        with self.assertRaises(ValueError):
            runtime.add_server('r9', '127.0.0.1', 19109, 1000, 2000, 64)


if __name__ == '__main__':
    unittest.main()
