"""One upstream replica with a bounded worker pool and injectable faults.

Faults are read from a JSON file owned by the demo supervisor, so the fault a
replica has is decided outside the request path:
  latency_ms   extra delay on every request, including /health
  error_rate   fraction of /tx requests answered with ``error_status``
  crash_on_start  exit immediately (a crash loop that survives restarts)
The health check is deliberately shallow: it reports liveness and load, not
correctness, as many real health checks do.
"""
import argparse
import json
import os
import random
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


class Faults:
    def __init__(self, path):
        self.path = Path(path) if path else None
        self.value = {}
        self.mtime = None
        self.checked = 0.0
        self.lock = threading.Lock()

    def current(self):
        now = time.monotonic()
        with self.lock:
            if self.path and now - self.checked > 0.2:
                self.checked = now
                try:
                    mtime = self.path.stat().st_mtime
                    if mtime != self.mtime:
                        self.value = json.loads(self.path.read_text() or '{}')
                        self.mtime = mtime
                except FileNotFoundError:
                    self.value, self.mtime = {}, None
                except (OSError, ValueError):
                    pass
            return dict(self.value)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--name', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--service-ms', type=float, default=60)
    parser.add_argument('--faults', default='')
    args = parser.parse_args()
    faults = Faults(args.faults)
    if faults.current().get('crash_on_start'):
        print(f'{args.name}: crash_on_start fault active, exiting', file=sys.stderr)
        sys.exit(3)
    pool = threading.BoundedSemaphore(args.workers)
    state = {'busy': 0, 'waiting': 0}
    state_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def send(self, status, body, content_type='text/plain'):
            raw = body.encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            url = urlparse(self.path)
            fault = faults.current()
            delay = float(fault.get('latency_ms', 0)) / 1000
            if url.path == '/health':
                if delay:
                    time.sleep(delay)
                with state_lock:
                    load = dict(state)
                return self.send(200, json.dumps({'name': args.name, 'workers': args.workers, **load}),
                                 'application/json')
            if url.path == '/hold':
                seconds = min(float(parse_qs(url.query).get('s', ['30'])[0]), 90)
                time.sleep(seconds)
                return self.send(200, 'held\n')
            if url.path != '/tx':
                return self.send(404, 'unknown\n')
            nonce = parse_qs(url.query).get('n', [''])[0][:40]
            with state_lock:
                state['waiting'] += 1
            acquired = pool.acquire(timeout=2.0)
            with state_lock:
                state['waiting'] -= 1
                if acquired:
                    state['busy'] += 1
            if not acquired:
                return self.send(503, 'overloaded\n')
            try:
                time.sleep(args.service_ms / 1000 * random.uniform(0.8, 1.2) + delay)
                if random.random() < float(fault.get('error_rate', 0)):
                    return self.send(int(fault.get('error_status', 500)), 'upstream error\n')
                return self.send(200, f'ok:{args.name}:{nonce}\n')
            finally:
                with state_lock:
                    state['busy'] -= 1
                pool.release()

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        request_queue_size = 512
        allow_reuse_address = True

    server = Server(('127.0.0.1', args.port), Handler)
    print(f'{args.name} ready on {args.port} pid {os.getpid()}', file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
