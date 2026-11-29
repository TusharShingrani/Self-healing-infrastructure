"""Single-machine rehearsal of the EduCloud multi-fault path. Root on Linux only.

What is real here: a network namespace named like the lab's with the 16-port
baseline, HAProxy 2.x with the multi-backend configuration that
host/bootstrap-gateway.sh writes, the owned upstream replicas
(platform_healer.gateway_upstream --instance N), the root broker journal
(leases.Broker), both broker plugins (gateway-backends and the qualified
gateway-ports lease, including host_helper entering the namespace), signed
intents, the EduCloud observer/actuator and the healer.

What is simulated: systemd (replica processes are started directly), the pinned
HAProxy process identity (/proc, cgroup and executable checks need the lab
host), and the agent/mTLS hop (requests go straight to the broker).

This is local rehearsal evidence. It is not EduCloud evidence.

    sudo PYTHONPATH=src python3 experiments/educloud_rehearsal.py [scenario ...]
"""
import collections
import hashlib
import http.client
import io
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
os.environ['PYTHONPATH'] = str(SRC)   # as the broker unit sets it, for host_helper subprocesses

from platform_healer import edu_healer, gateway_observer  # noqa: E402
from platform_healer.healing.healer import Healer  # noqa: E402
from platform_healer.healing.memory import Memory  # noqa: E402
from platform_healer.leases import Broker  # noqa: E402
from platform_healer.model import digest  # noqa: E402
from platform_healer.plugins import gateway, gateway_backends  # noqa: E402

NS = 'platform-healer-rehearsal'
FRONT = '10.203.9.2'
SCENARIOS = {
    'crash': ('replica_down', 'Kill r2'),
    'errors': ('error_storm', 'r2 returns 70% HTTP 500'),
    'bad-deploy': ('error_storm', 'r2 returns 70% HTTP 500 that survives restarts'),
    'slow': ('slow_replica', 'r3 +700 ms for 25 s'),
    'port-exhaustion': ('source_port_exhaustion', '64 held connections from outside the namespace'),
    'dependency': ('shared_dependency_failure', 'every running replica returns 503 for 25 s'),
}


def sh(*args, check=True):
    return subprocess.run(args, check=check, capture_output=True, text=True)


class Lab:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix='edu-rehearsal-'))
        self.gw = self.dir / 'gw'
        self.faults = self.dir / 'faults'
        self.gw.mkdir()
        self.faults.mkdir()
        self.procs = {}
        self.samples = collections.deque(maxlen=4000)
        self.latest = {}
        self.running = True
        self.holds = []

    def setup(self):
        sh('ip', 'netns', 'add', NS)
        sh('ip', '-n', NS, 'link', 'set', 'lo', 'up')
        sh('ip', 'link', 'add', 'ph-rh-h', 'type', 'veth', 'peer', 'name', 'ph-rh-p')
        sh('ip', 'link', 'set', 'ph-rh-p', 'netns', NS)
        sh('ip', 'addr', 'add', '10.203.9.1/30', 'dev', 'ph-rh-h')
        sh('ip', 'link', 'set', 'ph-rh-h', 'up')
        sh('ip', '-n', NS, 'addr', 'add', FRONT + '/30', 'dev', 'ph-rh-p')
        sh('ip', '-n', NS, 'link', 'set', 'ph-rh-p', 'up')
        sh('ip', 'netns', 'exec', NS, 'sysctl', '-qw', 'net.ipv4.ip_local_port_range=40000 40015')
        self.inode = os.stat('/run/netns/' + NS).st_ino
        cfg = self.dir / 'gateway.cfg'
        # Same global/defaults/backend as host/bootstrap-gateway.sh --multi-backend.
        cfg.write_text(f"""global
    maxconn 128
    nbthread 1
    stats socket {self.gw}/haproxy.sock mode 600 level admin
defaults
    mode http
    timeout connect 500ms
    timeout client 50s
    timeout server 50s
    retries 0
    option http-server-close
    option abortonclose
frontend gateway
    bind {FRONT}:18080
    bind {self.gw}/frontend.sock mode 660
    default_backend upstream
backend upstream
    http-reuse never
    option httpchk GET /health
    server r1 127.0.0.1:19080 maxconn 40 check inter 1s fall 2 rise 2
    server r2 127.0.0.2:19080 maxconn 40 check inter 1s fall 2 rise 2
    server r3 127.0.0.3:19080 maxconn 40 check inter 1s fall 2 rise 2
    server r4 127.0.0.4:19080 maxconn 40 check inter 1s fall 2 rise 2 disabled
""")
        self.cfg_hash = hashlib.sha256(cfg.read_bytes()).hexdigest()
        for replica in ('r1', 'r2', 'r3'):
            self.start(replica)
        self.haproxy = subprocess.Popen(['ip', 'netns', 'exec', NS, 'haproxy', '-db', '-f', str(cfg)],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(3)
        for _ in range(2):
            threading.Thread(target=self.user, daemon=True).start()
        threading.Thread(target=self.status_loop, daemon=True).start()

    # replica "units"
    def start(self, replica):
        n = replica[1]
        env = dict(os.environ, PYTHONPATH=str(SRC))
        self.procs[replica] = subprocess.Popen(
            ['ip', 'netns', 'exec', NS, sys.executable, '-m', 'platform_healer.gateway_upstream', '--instance', n,
             '--root', str(self.gw), '--faults', str(self.faults)], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self, replica, sig=signal.SIGTERM):
        proc = self.procs.get(replica)
        if proc and proc.poll() is None:
            proc.send_signal(sig)
            proc.wait(5)

    def active(self, replica):
        proc = self.procs.get(replica)
        return bool(proc and proc.poll() is None)

    # independent users outside the namespace
    def check(self):
        nonce = secrets.token_hex(12)
        start = time.monotonic()
        ok = False
        try:
            c = http.client.HTTPConnection(FRONT, 18080, timeout=1)
            c.request('GET', '/transaction?nonce=' + nonce)
            r = c.getresponse()
            ok = r.status == 200 and r.read(4097) == ('gateway-ok:' + nonce + '\n').encode()
            c.close()
        except (OSError, http.client.HTTPException):
            pass
        return {'time': time.time(), 'target': gateway_observer.TARGET, 'success': ok,
                'latency_seconds': time.monotonic() - start}

    def user(self):
        while self.running:
            self.samples.append(self.check())
            time.sleep(0.1)

    def status_loop(self):
        while self.running:
            self.latest = self.check()
            self.samples.append(self.latest)
            time.sleep(1)

    def hold(self, count=64, seconds=25):
        def one():
            try:
                c = http.client.HTTPConnection(FRONT, 18080, timeout=40)
                c.request('GET', f'/hold?seconds={seconds}&nonce=' + secrets.token_hex(12))
                c.getresponse().read()
            except (OSError, http.client.HTTPException):
                pass
        for _ in range(count):
            threading.Thread(target=one, daemon=True).start()

    def runtime(self, command):
        return gateway.unix_request(self.gw / 'haproxy.sock', command.encode() + b'\n', 262144).decode().strip()

    def write_fault(self, replica, value):
        (self.faults / f'{replica}.json').write_text(json.dumps(value))

    def reset(self):
        for path in self.faults.glob('*.json'):
            path.unlink()
        for replica in ('r1', 'r2', 'r3'):
            if not self.active(replica):
                self.start(replica)
        time.sleep(1.5)
        for replica in ('r1', 'r2', 'r3'):
            self.runtime(f'set server upstream/{replica} state ready')
        self.runtime('set server upstream/r4 state maint')
        self.stop('r4')

    def teardown(self):
        self.running = False
        for replica in list(self.procs):
            try:
                self.stop(replica, signal.SIGKILL)
            except Exception:
                pass
        self.haproxy.kill()
        sh('ip', 'link', 'del', 'ph-rh-h', check=False)
        sh('ip', 'netns', 'del', NS, check=False)
        shutil.rmtree(self.dir, ignore_errors=True)


def build(lab):
    gateway.ROOT = lab.gw
    gateway_backends.ROOT = lab.gw
    gateway_backends.FAULTS = lab.faults
    identity = digest({'cfg': lab.cfg_hash, 'haproxy': lab.haproxy.pid, 'rehearsal': True})
    spec = {'namespace': NS, 'namespace_inode': lab.inode, 'uid': 0, 'executable_sha256': '', 'config_sha256': lab.cfg_hash}

    class Host(gateway_backends.WorkerHost):
        def __init__(self, spec):
            self.spec = spec
            self.target = spec['id']

        def identity(self):
            return identity

        def unit(self, replica, verb):
            if verb == 'is-active':
                return lab.active(replica)
            if verb in ('stop', 'restart'):
                lab.stop(replica)
            if verb in ('start', 'restart'):
                lab.start(replica)
            return True

        def window(self):
            return gateway_observer.summary(list(lab.samples), time.time())

    class Opener:
        def open(self, url, timeout):
            raw = json.dumps(lab.latest).encode()

            class Response(io.BytesIO):
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False
            return Response(raw)

    class Ports(gateway.Gateway):
        def __init__(self, spec):
            self.spec = spec
            self.target = spec['id']
            self.kind = 'gateway_ports'
            self.cooldown_seconds = spec['cooldown_seconds']
            self.observer = Opener()

        def state(self):
            return identity

    backends_spec = dict(spec, id='gateway-backends', kind='gateway_backends', replicas=['r1', 'r2', 'r3', 'r4'])
    ports_spec = dict(spec, id='gateway-ports', kind='gateway_ports', baseline=[40000, 40015], expanded=[40000, 40255],
                      minimum_memory_bytes=268435456, minimum_memory_ratio=.15, cooldown_seconds=5)
    # The plugin only admits the lab's namespace name; the simulated host enters the rehearsal namespace.
    plugins = {'gateway-backends': gateway_backends.GatewayBackends(dict(backends_spec, namespace='platform-healer-gateway'),
                                                                    Host(backends_spec)),
               'gateway-ports': Ports(ports_spec)}
    key = secrets.token_bytes(32)
    broker = Broker(str(lab.dir / 'journal.db'), key, plugins)

    def watchdog():
        while lab.running:
            try:
                broker.reconcile()
            except Exception:
                pass
            time.sleep(1)
    threading.Thread(target=watchdog, daemon=True).start()

    class Direct:
        """The agent is a pass-through; call the broker directly."""
        def request(self, path, data=None):
            if path.startswith('/sample/'):
                return plugins[path.removeprefix('/sample/')].sample().json()
            if path == '/execute':
                return broker.execute(data)
            raise ValueError('unsupported')

    settings = {'baseline': [40000, 40015], 'expanded': [40000, 40255], 'lease': 30}
    environment = edu_healer.EduCloud(Direct(), key, settings)
    healer = Healer(environment.observe, environment, Memory(), thresholds=edu_healer.THRESHOLDS, mode='auto',
                    ladders=edu_healer.LADDERS, deadline_extra_s=10.0)
    return healer, broker


def settled(healer):
    snap = healer.snapshot()
    o = snap['observation']
    if not o or o['error'] or snap['incidents'] or snap['leases']:
        return False
    c = o['client']
    return c['requests'] >= 10 and c['success_rate'] >= 0.99 and o['servers'] and \
        sum(1 for s in o['servers'] if s['admin'] == 'ready' and s['status'].startswith('UP')) == 3


def run(names):
    lab = Lab()
    results = []
    try:
        lab.setup()
        healer, broker = build(lab)

        def loop():
            while lab.running:
                started = time.time()
                try:
                    healer.tick()
                except Exception as exc:
                    print('tick error', type(exc).__name__, exc)
                time.sleep(max(0.05, 1 - (time.time() - started)))
        threading.Thread(target=loop, daemon=True).start()
        for name in names:
            expected, description = SCENARIOS[name]
            lab.reset()
            deadline = time.time() + 90
            while time.time() < deadline and not settled(healer):
                time.sleep(1)
            first = len(healer.events)
            t0 = time.time()
            print(f'\n== {name}: {description} ==', flush=True)
            if name == 'crash':
                lab.stop('r2', signal.SIGKILL)
            elif name == 'errors':
                lab.write_fault('r2', {'error_rate': 0.7, 'error_status': 500})
            elif name == 'bad-deploy':
                lab.write_fault('r2', {'error_rate': 0.7, 'error_status': 500, 'sticky': True})
            elif name == 'slow':
                lab.write_fault('r3', {'latency_ms': 700, 'expires': time.time() + 25})
            elif name == 'port-exhaustion':
                lab.hold()
            elif name == 'dependency':
                for replica in ('r1', 'r2', 'r3'):
                    lab.write_fault(replica, {'error_rate': 0.8, 'error_status': 503, 'expires': time.time() + 25})
            worst = 1.0
            while time.time() - t0 < 100:
                time.sleep(1)
                o = healer.snapshot()['observation']
                if o and o['client']['requests']:
                    worst = min(worst, o['client']['success_rate'])
                if time.time() - t0 > 30 and settled(healer):
                    break
            events = list(healer.events)[first:]
            for e in events:
                print(f'   [{e["stage"]:9}] {e["text"]}', flush=True)
            incidents = [i for i in list(healer.closed) + list(healer.incidents.values())
                         if i['opened'] >= t0 - 1 and i['fault'] == expected]
            actions = [(a.action, a.outcome) for i in incidents for a in i['attempts']]
            verified = any(o == 'verified' for _, o in actions)
            escalated = any(e['stage'] == 'escalate' for e in events)
            passed = bool(incidents) and (verified or (expected == 'shared_dependency_failure' and escalated and not actions))
            ops = broker.db.execute("SELECT status,count(*) FROM operations GROUP BY status").fetchall()
            results.append({'scenario': name, 'diagnosed': expected if incidents else None, 'actions': actions,
                            'escalated': escalated, 'worst_success': round(worst, 3), 'passed': passed})
            print(f'   result: {"PASS" if passed else "FAIL"} {results[-1]}  broker journal: {[tuple(r) for r in ops]}',
                  flush=True)
    finally:
        lab.teardown()
    return results


if __name__ == '__main__':
    if os.geteuid() != 0:
        raise SystemExit('Run as root on a disposable Linux machine (it creates a network namespace)')
    chosen = sys.argv[1:] or list(SCENARIOS)
    outcome = run(chosen)
    print('\n' + '\n'.join(f'{r["scenario"]:16} {"pass" if r["passed"] else "FAIL"}  {r["actions"] or ("escalated" if r["escalated"] else "-")}'
                           for r in outcome))
    sys.exit(0 if all(r['passed'] for r in outcome) else 1)
