"""Fixed backend operations for the multi-backend HAProxy gateway layout.

The root broker exposes exactly three one-shot operations on the owned
backend replicas r1-r4 behind the gateway's ``upstream`` backend:

  state    put a replica into ready / drain / maint through the runtime API
  restart  restart an out-of-rotation replica's systemd unit
  replace  start an idle spare, put it in rotation, retire the old replica

Root-side rules hold whatever the controller sends: never take the last
serving replica out of rotation, only restart a replica that is already in
maintenance, only promote a spare that is idle, and require fresh independent
client evidence. HAProxy itself is never restarted or reconfigured.
"""
from __future__ import annotations

import csv
import io
import json
import socket
import subprocess
import time
from pathlib import Path

from ..model import Sample
from ..tls import client_context
from ..transport import fixed_opener
from .gateway import ROOT, Gateway, unix_request

FAULTS = Path('/run/platform-healer/gateway-faults')
OBSERVER = 'https://10.1.1.84:9106/window'
STATES = ('ready', 'drain', 'maint')


def parse_stats(raw, backend='upstream'):
    servers = {}
    for row in csv.DictReader(io.StringIO(raw.lstrip('# '))):
        if row.get('pxname') != backend or row.get('svname') in ('FRONTEND', 'BACKEND'):
            continue

        def number(key):
            try:
                return int(row.get(key) or 0)
            except ValueError:
                return 0
        status = (row.get('status') or 'UNKNOWN').strip()
        servers[row['svname']] = {
            'status': status,
            'admin': 'maint' if status.startswith('MAINT') else 'drain' if status.startswith('DRAIN') else 'ready',
            'check': (row.get('check_status') or '').strip(), 'scur': number('scur'), 'qcur': number('qcur'),
            'econ': number('econ'), 'eresp': number('eresp'), 'hrsp_5xx': number('hrsp_5xx'),
            'responses': sum(number(k) for k in ('hrsp_1xx', 'hrsp_2xx', 'hrsp_3xx', 'hrsp_4xx', 'hrsp_5xx', 'hrsp_other')),
            'rtime_ms': number('rtime')}
    return servers


class WorkerHost(Gateway):
    """Real side effects on k8s-worker-2. Tests substitute a fake host."""

    def __init__(self, spec):
        # Gateway.__init__ only admits the ports target; reuse its identity checks.
        self.spec = spec
        self.target = spec['id']
        self.context = client_context('/etc/platform-healer/tls')
        self.observer = fixed_opener(self.context)

    def identity(self):
        return self.state()

    def runtime(self, command):
        return unix_request(ROOT / 'haproxy.sock', command.encode() + b'\n', 262144).decode(errors='replace').strip()

    def probe(self, replica):
        index = self.spec['replicas'].index(replica) + 1
        start = time.monotonic()
        try:
            with socket.socket(socket.AF_UNIX) as stream:
                stream.settimeout(1.5)
                stream.connect(str(ROOT / f'upstream-{index}.sock'))
                stream.sendall(b'GET /health HTTP/1.0\r\n\r\n')
                raw = b''
                while len(raw) < 4096:
                    part = stream.recv(4096)
                    if not part:
                        break
                    raw += part
            head, body = raw.split(b'\r\n\r\n', 1)
            if head.split()[1] != b'200':
                raise ValueError('health status')
            data = json.loads(body)
            return {'ok': True, 'latency_ms': (time.monotonic() - start) * 1000, 'workers': int(data['workers']),
                    'busy': int(data['busy']), 'waiting': int(data['waiting']), 'error': ''}
        except (OSError, ValueError, IndexError, KeyError) as exc:
            return {'ok': False, 'latency_ms': (time.monotonic() - start) * 1000, 'workers': 0, 'busy': 0,
                    'waiting': 0, 'error': type(exc).__name__}

    def unit(self, replica, verb):
        if verb not in ('start', 'stop', 'restart', 'is-active'):
            raise ValueError('Unsupported unit operation')
        index = self.spec['replicas'].index(replica) + 1
        result = subprocess.run(['systemctl', verb, f'platform-gateway-upstream@{index}.service'],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        if verb == 'is-active':
            return result.stdout.strip() == 'active'
        if result.returncode:
            raise RuntimeError(f'systemctl {verb} refused for {replica}')
        return True

    def window(self):
        with self.observer.open(OBSERVER, timeout=0.7) as response:
            return json.loads(response.read(4097))

    def ports(self):
        return self.helper('sample')

    def clear_fault(self, replica, force=False):
        path = FAULTS / f'{replica}.json'
        try:
            sticky = json.loads(path.read_text() or '{}').get('sticky') is True
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            sticky = False
        if force or not sticky:
            path.unlink(missing_ok=True)


class GatewayBackends:
    action = 'backend_operation'
    actions = {'backend_operation'}
    leased = False                 # one-shot, journalled operations
    cooldown_seconds = 0
    rate_limit = (30, 300)         # root-enforced anti-flapping budget

    def __init__(self, spec, host=None):
        if spec['id'] != 'gateway-backends' or spec['namespace'] != 'platform-healer-gateway':
            raise ValueError('Unreviewed backend target')
        if spec.get('replicas') != ['r1', 'r2', 'r3', 'r4']:
            raise ValueError('Backend replica set outside reviewed layout')
        self.spec = spec
        self.target = spec['id']
        self.kind = 'gateway_backends'
        self.host = host or WorkerHost(spec)

    # ------------------------------------------------------------ monitor
    def _servers(self):
        stats = parse_stats(self.host.runtime('show stat'))
        missing = [r for r in self.spec['replicas'] if r not in stats]
        if missing:
            raise ValueError('HAProxy backend layout differs from policy')
        return {r: stats[r] for r in self.spec['replicas']}

    def value(self):
        servers = self._servers()
        return {r: [servers[r]['admin'], bool(self.host.unit(r, 'is-active'))] for r in self.spec['replicas']}

    def sample(self):
        identity = self.host.identity()
        servers = self._servers()
        for replica, server in servers.items():
            server['unit_active'] = bool(self.host.unit(replica, 'is-active'))
            server['probe'] = self.host.probe(replica) if server['unit_active'] else {
                'ok': False, 'latency_ms': 0.0, 'workers': 0, 'busy': 0, 'waiting': 0, 'error': 'unit inactive'}
        ports = self.host.ports()
        metrics = {'servers': servers,
                   'ports': {k: ports[k] for k in ('range', 'range_size', 'used_ports', 'active_connections')},
                   'control_value': {r: [servers[r]['admin'], servers[r]['unit_active']] for r in servers}}
        error = ''
        try:
            window = self.host.window()
            fields = ('requests', 'success_rate', 'p95_ms', 'rps', 'window_s')
            if window.get('target') != 'http://10.203.0.2:18080' or not -2 <= time.time() - window['time'] <= 5 \
                    or any(not isinstance(window.get(k), (int, float)) for k in fields):
                raise ValueError('stale or mismatched')
            metrics['client'] = {k: window[k] for k in fields}
        except (OSError, ValueError, KeyError, TypeError):
            metrics['client'] = {'requests': 0, 'success_rate': 0.0, 'p95_ms': 0.0, 'rps': 0.0, 'window_s': 0}
            error = 'Independent client window unavailable or stale'
        return Sample(self.target, self.kind, identity, time.time(), metrics, error=error)

    def verify(self):
        sample = self.sample()
        c = sample.metrics['client']
        return sample.valid() and c['requests'] > 0 and c['success_rate'] >= 0.98

    # ------------------------------------------------------------- execute
    def validate(self, value):
        if not isinstance(value, dict) or value.get('op') not in ('state', 'restart', 'replace'):
            raise ValueError('Unsupported backend operation')
        expected_keys = {'state': {'op', 'replica', 'state'}, 'restart': {'op', 'replica'},
                         'replace': {'op', 'replica', 'spare'}}[value['op']]
        if set(value) != expected_keys:
            raise ValueError('Unsupported backend operation parameters')
        for key in ('replica', 'spare'):
            if key in value and value[key] not in self.spec['replicas']:
                raise ValueError('Replica outside policy')
        sample = self.sample()
        if not sample.valid():
            raise ValueError('Fresh independent client evidence required')
        servers = sample.metrics['servers']
        replica = servers[value['replica']]
        if value['op'] == 'state':
            if value['state'] not in STATES:
                raise ValueError('Unsupported server state')
            if value['state'] == 'ready':
                if not (replica['unit_active'] and replica['probe']['ok']):
                    raise ValueError('Only a running, healthy replica may return to rotation')
            else:
                others = [r for r, s in servers.items() if r != value['replica']
                          and s['admin'] == 'ready' and s['status'].startswith('UP')]
                if not others:
                    raise ValueError('Refused: it is the last serving replica')
        elif value['op'] == 'restart':
            if replica['admin'] != 'maint':
                raise ValueError('Take the replica out of rotation before restarting it')
        else:
            spare = servers[value['spare']]
            if value['spare'] == value['replica']:
                raise ValueError('A replica cannot replace itself')
            if spare['admin'] != 'maint' or spare['unit_active']:
                raise ValueError('Spare is not idle')
        return value

    def _wait_healthy(self, replica, seconds=4.0):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.host.unit(replica, 'is-active') and self.host.probe(replica)['ok']:
                return
            time.sleep(0.2)
        raise RuntimeError(f'{replica} did not become healthy')

    def _set(self, replica, state):
        reply = self.host.runtime(f'set server upstream/{replica} state {state}')
        if reply:
            raise RuntimeError('HAProxy refused state change: ' + reply[:120])

    def apply(self, value):
        self.validate(value)
        self.host.identity()
        if value['op'] == 'state':
            self._set(value['replica'], value['state'])
        elif value['op'] == 'restart':
            self.host.clear_fault(value['replica'])
            self.host.unit(value['replica'], 'restart')
            self._wait_healthy(value['replica'])
        else:
            spare, old = value['spare'], value['replica']
            self.host.clear_fault(spare, force=True)
            self.host.unit(spare, 'start')
            self._wait_healthy(spare)
            self._set(spare, 'ready')
            self._set(old, 'maint')
            self.host.unit(old, 'stop')

    def readback(self, value):
        servers = self._servers()
        if value['op'] == 'state':
            return servers[value['replica']]['admin'] == value['state']
        if value['op'] == 'restart':
            return bool(self.host.unit(value['replica'], 'is-active')) and self.host.probe(value['replica'])['ok']
        return (servers[value['spare']]['admin'] == 'ready' and servers[value['replica']]['admin'] == 'maint'
                and bool(self.host.unit(value['spare'], 'is-active')))

    def rollback_ready(self, value):
        return False

