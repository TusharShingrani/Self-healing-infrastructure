"""Administrator fault injection for the multi-backend gateway lab on k8s-worker-2.

Run as root on k8s-worker-2 only, for example:

    sudo PYTHONPATH=/opt/platform-healer/src python3 -m platform_healer.gateway_chaos errors r2

Only a fixed catalogue of faults can be injected, and only into the owned backend
replicas r1-r4 of the lab gateway. Nothing here repairs anything: repair is the
healer's job. ``reset`` returns the lab to its baseline layout between runs.
Source-port exhaustion is injected from probe-1 with ``platform_healer.gateway_load``.
"""
import argparse
import json
import os
import socket
import subprocess
import time
from pathlib import Path

ROOT = Path('/run/platform-healer/gateway')
FAULTS = Path('/run/platform-healer/gateway-faults')
REPLICAS = ('r1', 'r2', 'r3', 'r4')
CATALOGUE = {
    'crash': 'kill the replica process (SIGKILL); it stays down until repaired',
    'crash-loop': 'kill it and make every restart exit immediately (needs a spare)',
    'errors': '70% HTTP 500 from the replica; cleared by a restart',
    'bad-deploy': '70% HTTP 500 that survives restarts (needs a spare)',
    'slow': '+700 ms on every request for 25 s, then recovers by itself',
    'slow-stuck': '+700 ms until the replica is restarted',
    'dependency': 'every running replica returns 503 for 25 s (no gateway repair applies)',
    'clear': 'remove every injected fault file',
    'reset': 'baseline layout: r1-r3 running and in rotation, r4 idle spare',
    'status': 'print backend state and active faults',
}


def unit(replica):
    return f'platform-gateway-upstream@{REPLICAS.index(replica) + 1}.service'


def systemctl(*args):
    subprocess.run(['systemctl', *args], check=True, stdin=subprocess.DEVNULL, timeout=15)


def runtime(command):
    with socket.socket(socket.AF_UNIX) as stream:
        stream.settimeout(2)
        stream.connect(str(ROOT / 'haproxy.sock'))
        stream.sendall(command.encode() + b'\n')
        raw = b''
        while True:
            part = stream.recv(65536)
            if not part:
                return raw.decode(errors='replace').strip()
            raw += part


def write_fault(replica, value):
    FAULTS.mkdir(mode=0o755, exist_ok=True)
    path = FAULTS / f'{replica}.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value))
    temporary.chmod(0o644)
    os.replace(temporary, path)


def running():
    states = {}
    for line in runtime('show stat').splitlines():
        fields = line.split(',')
        if len(fields) > 17 and fields[0] == 'upstream' and fields[1] in REPLICAS:
            states[fields[1]] = fields[17]
    return [r for r in REPLICAS if not states.get(r, 'MAINT').startswith('MAINT')]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog='\n'.join(f'  {k:11} {v}' for k, v in CATALOGUE.items()))
    parser.add_argument('fault', choices=sorted(CATALOGUE))
    parser.add_argument('replica', nargs='?', choices=REPLICAS, default='r2')
    args = parser.parse_args()
    if os.geteuid() != 0 or socket.gethostname() != 'k8s-worker-2':
        raise SystemExit('Run as root on k8s-worker-2 (the owned lab gateway host)')
    r = args.replica
    if args.fault == 'crash':
        systemctl('kill', '--signal=SIGKILL', unit(r))
    elif args.fault == 'crash-loop':
        write_fault(r, {'crash_on_start': True, 'sticky': True})
        systemctl('kill', '--signal=SIGKILL', unit(r))
    elif args.fault == 'errors':
        write_fault(r, {'error_rate': 0.7, 'error_status': 500})
    elif args.fault == 'bad-deploy':
        write_fault(r, {'error_rate': 0.7, 'error_status': 500, 'sticky': True})
    elif args.fault == 'slow':
        write_fault(r, {'latency_ms': 700, 'expires': time.time() + 25})
    elif args.fault == 'slow-stuck':
        write_fault(r, {'latency_ms': 700})
    elif args.fault == 'dependency':
        for replica in running():
            write_fault(replica, {'error_rate': 0.8, 'error_status': 503, 'expires': time.time() + 25})
    elif args.fault == 'clear':
        for path in FAULTS.glob('r*.json'):
            path.unlink()
    elif args.fault == 'reset':
        for path in FAULTS.glob('r*.json'):
            path.unlink()
        for replica in REPLICAS[:3]:
            systemctl('start', unit(replica))
        time.sleep(1.5)
        for replica in REPLICAS[:3]:
            runtime(f'set server upstream/{replica} state ready')
        runtime('set server upstream/r4 state maint')
        systemctl('stop', unit('r4'))
    if args.fault != 'status':
        time.sleep(0.5)
    for line in runtime('show stat').splitlines():
        fields = line.split(',')
        if len(fields) > 17 and fields[0] == 'upstream':
            print(f'{fields[1]:8} {fields[17]:12} sessions={fields[4]}')
    for path in sorted(FAULTS.glob('r*.json')):
        print(f'fault {path.stem}: {path.read_text()}')
    print(f'{args.fault} {r if args.fault not in ("clear", "reset", "status", "dependency") else ""}: '
              f'{CATALOGUE[args.fault]}')


if __name__ == '__main__':
    main()
