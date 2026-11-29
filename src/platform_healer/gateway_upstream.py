"""Owned bounded upstream test instrument for the real HAProxy gateway.

Only nonce echo, a capped hold and a liveness/load report are supported. No
banking/business operations.

Without ``--instance`` this is the original single responder (127.0.0.1:19080
plus ``upstream.sock``). With ``--instance N`` (1-4) it is backend replica rN of
the multi-backend layout: 127.0.0.N:19080 plus ``upstream-N.sock``. Replicas
read root-written lab faults from ``/run/platform-healer/gateway-faults/rN.json``
so that administrator fault injection never needs a request-path command.
"""
import argparse
import json
import random
import re
import socketserver
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path('/run/platform-healer/gateway')
FAULTS = Path('/run/platform-healer/gateway-faults')
SOCKET = str(ROOT / 'upstream.sock')
CAPACITY = 100
slots = threading.BoundedSemaphore(CAPACITY)
load = {'busy': 0}
load_lock = threading.Lock()


class Faults:
    """Bounded lab faults; unreadable or absent files mean no fault."""

    def __init__(self, path):
        self.path = path
        self.value, self.mtime, self.checked = {}, None, 0.0
        self.lock = threading.Lock()

    def current(self):
        if self.path is None:
            return {}
        now = time.monotonic()
        with self.lock:
            if now - self.checked > 0.2:
                self.checked = now
                try:
                    mtime = self.path.stat().st_mtime
                    if mtime != self.mtime:
                        self.value, self.mtime = parse_fault(self.path.read_text()), mtime
                except FileNotFoundError:
                    self.value, self.mtime = {}, None
                except (OSError, ValueError):
                    pass
            if self.value.get('expires') and time.time() > self.value['expires']:
                return {}
            return dict(self.value)


def parse_fault(text):
    raw = json.loads(text or '{}')
    fault = {}
    if 'latency_ms' in raw:
        fault['latency_ms'] = min(max(float(raw['latency_ms']), 0.0), 900.0)
    if 'error_rate' in raw:
        fault['error_rate'] = min(max(float(raw['error_rate']), 0.0), 1.0)
        fault['error_status'] = 503 if raw.get('error_status') == 503 else 500
    fault['crash_on_start'] = raw.get('crash_on_start') is True
    if isinstance(raw.get('expires'), (int, float)):
        fault['expires'] = float(raw['expires'])
    return fault


faults = Faults(None)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        query = urlsplit(self.path)
        values = parse_qs(query.query)
        fault = faults.current()
        delay = fault.get('latency_ms', 0) / 1000
        if query.path == '/health':
            if delay:
                time.sleep(delay)
            with load_lock:
                busy = load['busy']
            raw = json.dumps({'workers': CAPACITY, 'busy': busy, 'waiting': 0}).encode()
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                pass  # HAProxy closes health checks abortively once it has the status
            return
        nonce = values.get('nonce', [''])[0]
        if query.path not in ('/transaction', '/hold') or not re.fullmatch('[a-f0-9]{16,64}', nonce):
            self.send_error(400)
            return
        try:
            hold = float(values.get('seconds', ['0'])[0]) if query.path == '/hold' else 0
        except ValueError:
            self.send_error(400)
            return
        if not 0 <= hold <= 45 or not slots.acquire(blocking=False):
            self.send_error(429)
            return
        with load_lock:
            load['busy'] += 1
        try:
            if hold:
                time.sleep(hold)
            if delay:
                time.sleep(delay)
            if query.path == '/transaction' and random.random() < fault.get('error_rate', 0):
                self.send_error(fault['error_status'])
                return
            raw = ('gateway-ok:' + nonce + '\n').encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with load_lock:
                load['busy'] -= 1
            slots.release()

    def log_message(self, *args):
        pass


class UnixHTTP(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class TCPHTTP(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    global faults
    parser = argparse.ArgumentParser()
    parser.add_argument('--instance', type=int, choices=[1, 2, 3, 4])
    parser.add_argument('--root', default=str(ROOT), help=argparse.SUPPRESS)
    parser.add_argument('--faults', default=str(FAULTS), help=argparse.SUPPRESS)
    args = parser.parse_args()
    root = Path(args.root)
    if args.instance:
        faults = Faults(Path(args.faults) / f'r{args.instance}.json')
        if faults.current().get('crash_on_start'):
            print(f'r{args.instance}: lab crash_on_start fault active', file=sys.stderr)
            sys.exit(3)
        address, socket_path = f'127.0.0.{args.instance}', root / f'upstream-{args.instance}.sock'
    else:
        address, socket_path = '127.0.0.1', root / 'upstream.sock'
    socket_path.unlink(missing_ok=True)
    unix = UnixHTTP(str(socket_path), Handler)
    socket_path.chmod(0o660)
    threading.Thread(target=unix.serve_forever, daemon=True).start()
    TCPHTTP((address, 19080), Handler).serve_forever()


if __name__ == '__main__':
    main()
