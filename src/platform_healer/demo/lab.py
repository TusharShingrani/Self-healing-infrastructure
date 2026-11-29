"""Local demo lab: owns a real HAProxy, its replicas, users and fault injection.

The lab also implements the healer's ``Actuator`` (HAProxy runtime API plus a
supervisor for the lab's own replica processes) and its observer. HAProxy is
never restarted or reconfigured from disk after start: every repair is a
runtime change that is visible in ``show stat``.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from ..healing.haproxy import HAProxyRuntime, server_view_fields
from ..healing.model import Observation, Probe, ServerView
from .traffic import Leak, Traffic

SRC = str(Path(__file__).resolve().parents[2])
PRIMARY_POOL = 64
TCP_STATES_HOLDING = {'01', '02', '03', '04', '05', '07', '08', '09', '0B'}  # all but TIME_WAIT/LISTEN


def count_ports(low, high):
    """Sockets currently holding a local port in [low, high] (Linux only)."""
    used = set()
    for table in ('/proc/net/tcp', '/proc/net/tcp6'):
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            if table.endswith('tcp'):
                return -1
            continue
        for line in lines:
            fields = line.split()
            port = int(fields[1].rsplit(':', 1)[1], 16)
            if low <= port <= high and fields[3] in TCP_STATES_HOLDING:
                used.add(port)
    return len(used)


class Lab:
    def __init__(self, frontend_port=18080, base_port=19100, replicas=3, max_replicas=6,
                 workers=8, service_ms=60, users=8, directory=None):
        if shutil.which('haproxy') is None:
            raise RuntimeError('HAProxy is not installed; see docs/demo.md or use Dockerfile.demo')
        self.dir = Path(directory or tempfile.mkdtemp(prefix='healer-demo-'))
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / 'faults').mkdir(exist_ok=True)
        self.frontend_port = frontend_port
        self.base_port = base_port
        self.initial = replicas
        self.max_replicas = max_replicas
        self.workers = workers
        self.service_ms = service_ms
        self.socket = self.dir / 'admin.sock'
        self.runtime = HAProxyRuntime(self.socket, 'app')
        self.lock = threading.RLock()
        self.replicas = {}     # name -> {'port', 'proc'}
        self.slots = {}        # slot -> {'replica', 'role', 'low', 'high'}
        self.faults = {}       # replica -> {'value': {...}, 'sticky': bool, 'until': float}
        self.counter = 0
        self.next_extension = 25000
        self.leaks = []
        self.surge_until = 0.0
        self.haproxy = None
        self.traffic = None
        self.users = users
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)
        self.timers = []

    # ------------------------------------------------------------- lifecycle
    def start(self):
        names = [self._new_name() for _ in range(self.initial)]
        lines = []
        for name in names:
            port = self._port_for(name)
            low = 20000 + (int(name[1:]) - 1) * 100
            high = low + PRIMARY_POOL - 1
            self.slots[name] = {'replica': name, 'role': 'primary', 'low': low, 'high': high}
            lines.append(f'    server {name} 127.0.0.1:{port} check inter 1s fall 2 rise 2 maxconn 128 '
                         f'source 127.0.0.1:{low}-{high}')
            self._spawn(name, port)
        config = self.dir / 'haproxy.cfg'
        config.write_text(f"""global
    maxconn 4000
    stats socket {self.socket} mode 600 level admin
defaults
    mode http
    timeout connect 1s
    timeout client 60s
    timeout server 60s
    timeout queue 3s
    timeout check 2s
    retries 1
    option abortonclose
frontend web
    bind 127.0.0.1:{self.frontend_port}
    default_backend app
backend app
    balance leastconn
    option httpchk GET /health
    http-reuse safe
""" + '\n'.join(lines) + '\n')
        subprocess.run(['haproxy', '-c', '-q', '-f', str(config)], check=True)
        log = open(self.dir / 'haproxy.log', 'ab')
        self.haproxy = subprocess.Popen(['haproxy', '-db', '-f', str(config)], stdout=log, stderr=log)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                self.runtime.stats()
                break
            except (OSError, RuntimeError):
                time.sleep(0.1)
        else:
            raise RuntimeError('HAProxy did not start; see ' + str(self.dir / 'haproxy.log'))
        for name in names:
            self._wait_healthy(name)
        self.traffic = Traffic('127.0.0.1', self.frontend_port, users=self.users)
        return self

    def stop(self):
        for timer in self.timers:
            timer.cancel()
        if self.traffic:
            self.traffic.stop()
        for leak in self.leaks:
            leak.close()
        with self.lock:
            for info in self.replicas.values():
                self._kill(info)
        if self.haproxy and self.haproxy.poll() is None:
            self.haproxy.terminate()
            try:
                self.haproxy.wait(5)
            except subprocess.TimeoutExpired:
                self.haproxy.kill()
        self.pool.shutdown(wait=False)

    # ------------------------------------------------------------ processes
    def _new_name(self):
        self.counter += 1
        return f'r{self.counter}'

    def _port_for(self, name):
        return self.base_port + int(name[1:])

    def _fault_file(self, name):
        return self.dir / 'faults' / f'{name}.json'

    def _write_faults(self, name):
        entry = self.faults.get(name)
        path = self._fault_file(name)
        if entry:
            path.write_text(json.dumps(entry['value']))
        elif path.exists():
            path.unlink()

    def _spawn(self, name, port):
        self._write_faults(name)
        log = open(self.dir / f'{name}.log', 'ab')
        env = dict(os.environ, PYTHONPATH=SRC + os.pathsep + os.environ.get('PYTHONPATH', ''))
        proc = subprocess.Popen([sys.executable, '-m', 'platform_healer.demo.replica', '--name', name,
                                 '--port', str(port), '--workers', str(self.workers),
                                 '--service-ms', str(self.service_ms), '--faults', str(self._fault_file(name))],
                                stdout=log, stderr=log, env=env)
        self.replicas[name] = {'port': port, 'proc': proc}

    @staticmethod
    def _kill(info, sig=signal.SIGTERM):
        proc = info['proc']
        if proc.poll() is None:
            proc.send_signal(sig)
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(3)

    def _wait_healthy(self, name, timeout=6.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            probe = self.probe(name, timeout=0.5)
            if probe.ok:
                return True
            if self.replicas[name]['proc'].poll() is not None:
                break
            time.sleep(0.1)
        raise RuntimeError(f'{name} did not become healthy')

    def probe(self, name, timeout=1.5):
        info = self.replicas.get(name)
        if info is None:
            return Probe(False, error='no such replica')
        if info['proc'].poll() is not None:
            return Probe(False, error='process exited')
        start = time.monotonic()
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{info["port"]}/health', timeout=timeout) as response:
                data = json.loads(response.read(4096))
            return Probe(True, (time.monotonic() - start) * 1000, int(data['workers']), int(data['busy']),
                         int(data['waiting']))
        except Exception as exc:
            return Probe(False, (time.monotonic() - start) * 1000, error=type(exc).__name__)

    # -------------------------------------------------------------- observe
    def observe(self):
        backend, rows = self.runtime.stats()
        with self.lock:
            slots = {k: dict(v) for k, v in self.slots.items()}
            replicas = list(self.replicas)
        probes = dict(zip(replicas, self.pool.map(self.probe, replicas)))
        servers = {}
        for name, row in rows.items():
            meta = slots.get(name)
            if meta is None:
                continue
            servers[name] = ServerView(
                name=name, replica=meta['replica'], role=meta['role'],
                pool_size=meta['high'] - meta['low'] + 1, pool_used=count_ports(meta['low'], meta['high']),
                direct=probes.get(meta['replica']), **server_view_fields(row))
        return Observation(time.time(), 'app', servers, self.traffic.view(), self.max_replicas,
                           self.runtime.rate_limit())

    # ------------------------------------------------------ actuator (healer)
    def set_state(self, slot, state):
        self.runtime.set_state(slot, state)

    def restart_replica(self, replica):
        with self.lock:
            info = self.replicas[replica]
            self._kill(info)
            entry = self.faults.get(replica)
            if entry and not entry['sticky']:
                self.faults.pop(replica)   # a transient fault does not survive a restart
            self._spawn(replica, info['port'])
        self._wait_healthy(replica)

    def add_replica(self):
        with self.lock:
            if len(self.replicas) >= self.max_replicas:
                raise RuntimeError('Approved replica maximum reached')
            name = self._new_name()
            port = self._port_for(name)
            low = 20000 + (int(name[1:]) - 1) * 100
            self._spawn(name, port)
        self._wait_healthy(name)
        with self.lock:
            self.runtime.add_server(name, '127.0.0.1', port, low, low + PRIMARY_POOL - 1, 128)
            self.slots[name] = {'replica': name, 'role': 'scaled', 'low': low, 'high': low + PRIMARY_POOL - 1}
        return name

    def _delete_slot(self, slot, timeout=6.0):
        """Maintenance first, then delete once HAProxy has let go of the connections."""
        self.runtime.set_state(slot, 'maint')
        deadline = time.time() + timeout
        while True:
            try:
                self.runtime.delete_server(slot)
                return
            except RuntimeError:
                if time.time() > deadline:
                    raise
                time.sleep(0.2)

    def remove_replica(self, replica):
        with self.lock:
            slots = [s for s, m in self.slots.items() if m['replica'] == replica]
            for slot in slots:
                self.runtime.set_state(slot, 'maint')
            info = self.replicas.pop(replica, None)
            self.faults.pop(replica, None)
            if info:
                self._kill(info)   # closes idle keep-alive connections held by HAProxy
            self._write_faults(replica)
            for slot in slots:
                self._delete_slot(slot)
                self.slots.pop(slot)

    def replace_replica(self, replica):
        with self.lock:
            name = self._new_name()
            port = self._port_for(name)
            low = 20000 + (int(name[1:]) - 1) * 100
            self._spawn(name, port)
        self._wait_healthy(name)
        with self.lock:
            role = 'primary' if self.slots.get(replica, {}).get('role') == 'primary' else 'scaled'
            self.runtime.add_server(name, '127.0.0.1', port, low, low + PRIMARY_POOL - 1, 128)
            self.slots[name] = {'replica': name, 'role': role, 'low': low, 'high': low + PRIMARY_POOL - 1}
            for slot in [s for s, m in self.slots.items() if m['replica'] == replica]:
                self.runtime.set_state(slot, 'maint')
        time.sleep(0.3)
        self.remove_replica(replica)
        return name

    def extend_pool(self, replica, ports):
        with self.lock:
            if self.next_extension + ports - 1 > 29999:
                raise RuntimeError('No approved source-port block left')
            index = sum(1 for m in self.slots.values() if m['replica'] == replica and m['role'] == 'pool-extension') + 1
            slot = f'{replica}-x{index}'
            low, high = self.next_extension, self.next_extension + ports - 1
            self.next_extension = high + 1
            self.runtime.add_server(slot, '127.0.0.1', self.replicas[replica]['port'], low, high, 256)
            self.slots[slot] = {'replica': replica, 'role': 'pool-extension', 'low': low, 'high': high}
        return slot

    def remove_slot(self, slot):
        with self.lock:
            self._delete_slot(slot)
            self.slots.pop(slot, None)

    # ------------------------------------------------------- fault injection
    def serving_replica(self, preferred=None):
        with self.lock:
            names = sorted(self.replicas, key=lambda n: int(n[1:]))
        if preferred in names:
            return preferred
        return names[1] if len(names) > 1 else names[0]

    def _later(self, seconds, fn):
        timer = threading.Timer(seconds, fn)
        timer.daemon = True
        timer.start()
        self.timers.append(timer)

    def _set_fault(self, replica, value, sticky=False, seconds=None):
        with self.lock:
            self.faults[replica] = {'value': value, 'sticky': sticky}
            self._write_faults(replica)
        if seconds:
            def expire():
                with self.lock:
                    if self.faults.get(replica, {}).get('value') == value:
                        self.faults.pop(replica)
                        self._write_faults(replica)
            self._later(seconds, expire)

    def inject(self, kind, target=None):
        """Inject one of the catalogued faults into the lab's own components."""
        replica = self.serving_replica(target)
        if kind == 'crash':
            with self.lock:
                self._kill(self.replicas[replica], signal.SIGKILL)
            return f'Killed {replica} (SIGKILL)'
        if kind == 'crash_loop':
            self._set_fault(replica, {'crash_on_start': True}, sticky=True)
            with self.lock:
                self._kill(self.replicas[replica], signal.SIGKILL)
            return f'{replica} now crashes on every start'
        if kind == 'errors':
            self._set_fault(replica, {'error_rate': 0.7, 'error_status': 500})
            return f'{replica} returns HTTP 500 for 70% of requests'
        if kind == 'bad_deploy':
            self._set_fault(replica, {'error_rate': 0.7, 'error_status': 500}, sticky=True)
            return f'{replica} has a bad build: 70% HTTP 500, survives restarts'
        if kind == 'slow':
            self._set_fault(replica, {'latency_ms': 700}, seconds=20)
            return f'{replica} is 700 ms slower for 20 s, then recovers by itself'
        if kind == 'slow_stuck':
            self._set_fault(replica, {'latency_ms': 700})
            return f'{replica} is 700 ms slower until restarted'
        if kind == 'surge':
            self.traffic.set_users(self.users + 100)
            self.surge_until = time.time() + 40
            self._later(40, lambda: self.traffic.set_users(self.users))
            return 'Traffic surge: +100 users for 40 s'
        if kind == 'port_leak':
            leak = Leak('127.0.0.1', self.frontend_port, connections=240, hold_s=60)
            self.leaks.append(leak)
            self._later(35, leak.close)
            return 'A long-poll client pins 240 backend connections for 35 s'
        if kind == 'dependency':
            with self.lock:
                names = list(self.replicas)
            for name in names:
                self._set_fault(name, {'error_rate': 0.8, 'error_status': 503}, seconds=25)
            return 'Shared dependency outage: every replica returns 503 for 25 s'
        raise ValueError('Unknown fault')

    def clear(self):
        with self.lock:
            names = list(self.faults)
            self.faults.clear()
            for name in names:
                self._write_faults(name)
            for leak in self.leaks:
                leak.close()
            self.leaks.clear()
        self.traffic.set_users(self.users)
        return 'All injected faults cleared'


FAULTS = {
    'crash': 'Replica crash',
    'crash_loop': 'Crash loop (survives restart)',
    'errors': 'Error storm',
    'bad_deploy': 'Bad deploy (errors survive restart)',
    'slow': 'Slow replica (recovers by itself)',
    'slow_stuck': 'Slow replica (stuck until restart)',
    'surge': 'Traffic surge',
    'port_leak': 'Source-port exhaustion (connection leak)',
    'dependency': 'Shared dependency outage',
}
