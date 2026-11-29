"""Multi-fault healer controller for the EduCloud HAProxy gateway.

Runs the closed-loop healer (``healing``) against the real gateway on
k8s-worker-2. It observes only through the node agent (mTLS) and acts only by
signing bounded intents that the root broker re-validates, journals and
applies. The controller has no shell, no Kubernetes token and no direct access
to HAProxy, systemd or the namespace.

Backend repairs (state / restart / replace) go to the ``gateway-backends``
target. Source-port exhaustion reuses the qualified ``gateway-ports`` lease.
"""
from __future__ import annotations

import argparse
import hmac
import json
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .demo.page import PAGE
from .healing.detect import Thresholds
from .healing.healer import Healer
from .healing.memory import Memory
from .healing.model import ClientView, Observation, Probe, ServerView
from .model import Sample, intent
from .transport import RemoteClient

LADDERS = {
    'replica_down': ['restart_replica', 'replace_replica'],
    'error_storm': ['restart_replica', 'replace_replica'],
    'slow_replica': ['drain_replica', 'restart_replica', 'replace_replica'],
    'source_port_exhaustion': ['expand_namespace_port_range'],
    'capacity_saturation': [],   # no capacity can be added to the fixed lab layout: escalate
}
# The independent client window on probe-1 spans 10 s at ~10 requests/s.
THRESHOLDS = Thresholds(window_s=5.0, min_client_requests=10)
PROBE_FIELDS = ('ok', 'latency_ms', 'workers', 'busy', 'waiting', 'error')


class EduCloud:
    """Observer and Actuator for the real gateway, through agent and broker only."""

    def __init__(self, client, key, settings, clock=time.time):
        self.client = client
        self.key = key
        self.backends = settings.get('backends_target', 'gateway-backends')
        self.ports = settings.get('ports_target', 'gateway-ports')
        self.baseline = settings['baseline']
        self.expanded = settings['expanded']
        self.lease = settings.get('lease', 30)
        self.clock = clock
        self.spares = ()

    def _sample(self, target):
        sample = Sample(**self.client.request('/sample/' + target))
        if sample.target != target:
            raise ValueError('Agent returned a different target')
        return sample

    # ------------------------------------------------------------ observe
    def observe(self):
        sample = self._sample(self.backends)
        if not sample.valid(self.clock()):
            return Observation(self.clock(), 'upstream', {}, ClientView(0, 0, 0.0, 0.0, 0.0), 4,
                               error=sample.error or 'Stale or unsupported gateway sample')
        m = sample.metrics
        ports = m['ports']
        servers = {}
        for name, v in m['servers'].items():
            servers[name] = ServerView(
                name=name, replica=name, role='primary', status=v['status'], admin=v['admin'], check=v['check'],
                weight=1, scur=v['scur'], qcur=v['qcur'], econ=v['econ'], eresp=v['eresp'], hrsp_5xx=v['hrsp_5xx'],
                responses=v['responses'], rtime_ms=v['rtime_ms'],
                # One namespace pool is shared by every replica; the detector merges them.
                pool_size=ports['range_size'], pool_used=ports['used_ports'],
                direct=Probe(**{k: v['probe'][k] for k in PROBE_FIELDS}))
        self.spares = tuple(r for r, v in m['servers'].items() if v['admin'] == 'maint' and not v['unit_active'])
        c = m['client']
        return Observation(sample.time, 'upstream', servers,
                           ClientView(c['window_s'], c['requests'], c['success_rate'], c['p95_ms'], c['rps']),
                           max_replicas=len(servers), elastic=False, spares=self.spares)

    # ------------------------------------------------------------ actuate
    def _operate(self, operation):
        sample = self._sample(self.backends)
        if not sample.valid(self.clock()):
            raise RuntimeError('Fresh gateway evidence is required before acting')
        envelope = intent(self.backends, sample.identity, 'backend_operation', sample.metrics['control_value'],
                          {'value': operation}, 'healer:' + operation['op'], self.key, lease=5, now=self.clock())
        result = self.client.request('/execute', envelope)
        if result.get('status') != 'completed':
            raise RuntimeError('Broker did not complete the operation: ' + str(result.get('detail', ''))[:160])
        return result['id']

    def set_state(self, slot, state):
        return self._operate({'op': 'state', 'replica': slot, 'state': state})

    def restart_replica(self, replica):
        return self._operate({'op': 'restart', 'replica': replica})

    def replace_replica(self, replica):
        spares = [r for r in self.spares if r != replica]
        if not spares:
            raise RuntimeError('No idle spare backend')
        self._operate({'op': 'replace', 'replica': replica, 'spare': spares[0]})
        return spares[0]

    def remove_replica(self, replica):
        # The fixed layout cannot delete slots; taking it out of rotation is the undo.
        return self.set_state(replica, 'maint')

    def expand_port_range(self):
        sample = self._sample(self.ports)
        if not sample.valid(self.clock()):
            raise RuntimeError('Fresh gateway port evidence is required before acting')
        current = sample.metrics.get('range')
        if current != self.baseline:
            raise RuntimeError('Observed port range is not the reviewed baseline')
        envelope = intent(self.ports, sample.identity, 'expand_port_range', current, {'value': self.expanded},
                          'healer:source_port_exhaustion', self.key, lease=self.lease, now=self.clock())
        result = self.client.request('/execute', envelope)
        if result.get('status') != 'applied':
            raise RuntimeError('Broker has not confirmed the port lease')
        return result['id']

    def add_replica(self):
        raise RuntimeError('The EduCloud gateway layout has a fixed set of backends')

    def extend_pool(self, replica, ports):
        raise RuntimeError('Use the namespace port lease on the EduCloud gateway')

    def remove_slot(self, slot):
        raise RuntimeError('The EduCloud gateway layout has a fixed set of backends')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default='/etc/platform-healer/controller.json')
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    token = Path(config['token_file']).read_text().strip()
    if len(token) < 32:
        raise ValueError('A private operator token is required')
    settings = config['multi_fault']
    agent = settings['agent']
    client = RemoteClient(agent['url'], False, agent['tls_directory'])
    environment = EduCloud(client, Path(agent['key_file']).read_bytes(), settings)
    # Separate file: the original controller's Knowledge schema lives in config['database'].
    memory = Memory(settings.get('database', '/state/healer.db'))
    healer = Healer(environment.observe, environment, memory, thresholds=THRESHOLDS,
                    mode=settings.get('mode', 'assist'), ladders=LADDERS, deadline_extra_s=10.0)
    sessions = {}
    last = {'tick': 0.0, 'error': ''}

    def loop():
        while True:
            started = time.time()
            try:
                healer.tick()
                last['tick'], last['error'] = time.time(), ''
            except Exception as exc:  # stay alive and visible; never treat as healthy
                last['error'] = type(exc).__name__
            time.sleep(max(0.1, 1.0 - (time.time() - started)))

    def state():
        snap = healer.snapshot()
        snap.update(scenario={'name': None, 'status': 'idle', 'results': []}, scenarios=[], faults={}, users=0,
                    environment={'name': 'EduCloud gateway on k8s-worker-2',
                                 'note': 'Faults are injected by an administrator on worker-2 or probe-1; '
                                         'see docs/educloud-multi-fault.md.'})
        return snap

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def reply(self, status, value, content_type='application/json', cookie=None):
            raw = value.encode() if isinstance(value, str) else json.dumps(value, default=str).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.end_headers()
            self.wfile.write(raw)

        def authorised(self):
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get('Cookie', ''))
            except Exception:
                return False
            session = cookie.get('platform_session')
            return bool(session and sessions.get(session.value, 0) > time.time())

        def do_GET(self):
            if self.path == '/':
                return self.reply(200, PAGE, 'text/html; charset=utf-8')
            if self.path == '/healthz':
                fresh = time.time() - last['tick'] < 15
                return self.reply(200 if fresh else 503, {'loop_fresh': fresh, 'error': last['error']})
            if self.path == '/metrics':
                snap = healer.snapshot()
                lines = [f'platform_controller_loop_fresh {int(time.time() - last["tick"] < 15)}',
                         f'platform_healer_open_incidents {len(snap["incidents"])}',
                         f'platform_healer_leases {len(snap["leases"])}']
                return self.reply(200, '\n'.join(lines) + '\n', 'text/plain; version=0.0.4')
            if not self.authorised():
                return self.reply(401, {'error': 'Sign in with the local operator token'})
            if self.path == '/api/state':
                return self.reply(200, state())
            self.reply(404, {'error': 'Unknown route'})

        def do_POST(self):
            try:
                if self.headers.get('Origin') not in config['allowed_origins']:
                    raise ValueError('Origin refused')
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 4096 or self.headers.get('Transfer-Encoding'):
                    raise ValueError('Bounded JSON required')
                data = json.loads(self.rfile.read(size))
                if self.path == '/login':
                    if not hmac.compare_digest(str(data.get('token', '')), token):
                        time.sleep(0.3)
                        return self.reply(403, {'error': 'Invalid token'})
                    for ident in list(sessions):
                        if sessions[ident] < time.time():
                            del sessions[ident]
                    if len(sessions) > 32:
                        raise ValueError('Session limit reached')
                    session = secrets.token_urlsafe(32)
                    sessions[session] = time.time() + 3600
                    secure = '' if config.get('operator_http_over_ssh', False) else '; Secure'
                    return self.reply(200, {'signed_in': True}, cookie='platform_session=' + session
                                      + '; HttpOnly; SameSite=Strict; Path=/; Max-Age=3600' + secure)
                if not self.authorised():
                    return self.reply(401, {'error': 'Authentication required'})
                actor = 'operator console'
                if self.path == '/api/mode':
                    healer.set_mode(str(data['mode']), actor)
                elif self.path == '/api/approve':
                    healer.approve(int(data['id']), actor)
                elif self.path == '/api/decline':
                    healer.decline(int(data['id']), actor)
                elif self.path == '/api/acknowledge':
                    healer.acknowledge(int(data['id']), actor)
                else:
                    return self.reply(404, {'error': 'Fault injection is not available from the console'})
                self.reply(200, {'ok': True})
            except (ValueError, KeyError, RuntimeError) as exc:
                self.reply(409, {'error': str(exc)[:160]})

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    threading.Thread(target=loop, daemon=True).start()
    Server(('0.0.0.0', 8085), Handler).serve_forever()


if __name__ == '__main__':
    main()
