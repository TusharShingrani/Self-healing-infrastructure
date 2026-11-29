"""Synthetic users: the independent measure of whether the service works.

Each user sends nonce-checked requests through HAProxy over a keep-alive
connection. A request only counts as a success if HAProxy returns 200 *and* the
body echoes the nonce, so a changed setting alone can never look like recovery.
"""
import collections
import http.client
import secrets
import socket
import threading
import time

from ..healing.model import ClientView


class Traffic:
    def __init__(self, host, port, users=8, think_s=0.04, timeout_s=3.0):
        self.host, self.port = host, port
        self.think_s = think_s
        self.timeout_s = timeout_s
        self.samples = collections.deque(maxlen=200000)
        self.lock = threading.Lock()
        self.base_users = users
        self.threads = []
        self.stop_flags = []
        self.running = True
        self.set_users(users)

    def set_users(self, count):
        with self.lock:
            while len(self.threads) < count:
                flag = threading.Event()
                thread = threading.Thread(target=self._user, args=(flag,), daemon=True)
                self.threads.append(thread)
                self.stop_flags.append(flag)
                thread.start()
            while len(self.threads) > count:
                self.threads.pop()
                self.stop_flags.pop().set()

    @property
    def users(self):
        return len(self.threads)

    def _user(self, stop):
        connection = None
        while not stop.is_set() and self.running:
            if connection is None:
                connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout_s)
            nonce = secrets.token_hex(6)
            start = time.monotonic()
            ok = False
            try:
                connection.request('GET', '/tx?n=' + nonce)
                response = connection.getresponse()
                body = response.read()
                ok = response.status == 200 and body.endswith((':' + nonce + '\n').encode())
                if response.getheader('Connection', '').lower() == 'close':
                    connection.close()
                    connection = None
            except (OSError, http.client.HTTPException):
                if connection is not None:
                    connection.close()
                connection = None
            elapsed = time.monotonic() - start
            self.samples.append((time.time(), ok, elapsed * 1000))
            if not ok:
                time.sleep(0.05)
            time.sleep(self.think_s)
        if connection is not None:
            connection.close()

    def view(self, window_s=3.0):
        cutoff = time.time() - window_s
        recent = [s for s in list(self.samples) if s[0] >= cutoff]
        if not recent:
            return ClientView(window_s, 0, 0.0, 0.0, 0.0)
        good = sum(1 for s in recent if s[1])
        latencies = sorted(s[2] for s in recent)
        p95 = latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))]
        return ClientView(window_s, len(recent), good / len(recent), p95, len(recent) / window_s)

    def stop(self):
        self.running = False
        self.set_users(0)


class Leak:
    """Long-held connections (a misbehaving long-poll client) that pin ports."""

    def __init__(self, host, port, connections=80, hold_s=45):
        self.sockets = []
        self.lock = threading.Lock()
        self.host, self.port = host, port
        self.hold_s = hold_s
        self.target = connections
        threading.Thread(target=self._open, daemon=True).start()

    def _open(self):
        for _ in range(self.target):
            try:
                sock = socket.create_connection((self.host, self.port), timeout=2)
                sock.sendall(f'GET /hold?s={self.hold_s} HTTP/1.1\r\nHost: demo\r\n\r\n'.encode())
                with self.lock:
                    self.sockets.append(sock)
            except OSError:
                pass
            time.sleep(0.01)

    def close(self):
        with self.lock:
            for sock in self.sockets:
                try:
                    sock.close()
                except OSError:
                    pass
            self.sockets.clear()
