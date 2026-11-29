"""Bounded HAProxy runtime API client.

Only a fixed vocabulary of runtime commands can be produced, and every name,
address and number is validated before it is formatted into a command. No
caller (and no telemetry) can supply raw runtime API text.
"""
from __future__ import annotations

import csv
import io
import re
import socket

NAME = re.compile(r'[a-z][a-z0-9_-]{0,31}')
ADDRESS = re.compile(r'127\.0\.0\.1')


def _name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError('Invalid HAProxy object name')
    return value


def _int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError('Runtime value outside reviewed bounds')
    return value


class HAProxyRuntime:
    def __init__(self, socket_path, backend, timeout=2.0):
        self.path = str(socket_path)
        self.backend = _name(backend)
        self.timeout = timeout

    # -- transport -------------------------------------------------------
    def _send(self, command, check=True):
        with socket.socket(socket.AF_UNIX) as stream:
            stream.settimeout(self.timeout)
            stream.connect(self.path)
            stream.sendall(command.encode() + b'\n')
            chunks = []
            size = 0
            while True:
                part = stream.recv(65536)
                if not part:
                    break
                size += len(part)
                if size > 4 * 1024 * 1024:
                    raise ValueError('Runtime API response exceeds bound')
                chunks.append(part)
        reply = b''.join(chunks).decode(errors='replace').strip()
        lowered = reply.lower()
        refusals = ('unknown command', 'not found', 'no such', 'require', 'invalid', 'error',
                    'cannot', "can't", 'unable', 'not allowed', 'denied')
        if check and any(word in lowered for word in refusals):
            raise RuntimeError('HAProxy refused command: ' + reply[:160])
        return reply

    # -- monitor ---------------------------------------------------------
    def stats(self):
        raw = self._send('show stat', check=False)
        rows = list(csv.DictReader(io.StringIO(raw.lstrip('# '))))
        servers = {}
        backend = None
        for row in rows:
            if row.get('pxname') != self.backend:
                continue
            if row['svname'] == 'BACKEND':
                backend = row
            elif row['svname'] != 'FRONTEND':
                servers[row['svname']] = row
        if backend is None:
            raise RuntimeError('Managed backend is absent from HAProxy statistics')
        return backend, servers

    def rate_limit(self):
        for line in self._send('show info', check=False).splitlines():
            if line.startswith('SessRateLimit:'):
                return int(line.split(':', 1)[1].strip() or 0)
        return 0

    # -- execute (fixed vocabulary) ---------------------------------------
    def set_state(self, server, state):
        if state not in ('ready', 'drain', 'maint'):
            raise ValueError('Unsupported server state')
        return self._send(f'set server {self.backend}/{_name(server)} state {state}')

    def set_weight(self, server, weight):
        return self._send(f'set server {self.backend}/{_name(server)} weight {_int(weight, 0, 256)}')

    def add_server(self, server, address, port, source_low, source_high, maxconn):
        if not ADDRESS.fullmatch(address):
            raise ValueError('Only the owned loopback upstream address is permitted')
        _int(port, 1024, 65535)
        _int(source_low, 20000, 29999)
        _int(source_high, source_low, 29999)
        command = (f'add server {self.backend}/{_name(server)} {address}:{port} '
                   f'check inter 1s fall 2 rise 2 maxconn {_int(maxconn, 1, 1024)} '
                   f'source 127.0.0.1:{source_low}-{source_high}')
        self._send(command)
        self._send(f'enable health {self.backend}/{server}')
        return self._send(f'enable server {self.backend}/{server}')

    def delete_server(self, server):
        self._send(f'set server {self.backend}/{_name(server)} state maint')
        return self._send(f'del server {self.backend}/{server}')

    def set_rate_limit(self, sessions_per_second):
        return self._send(f'set rate-limit sessions global {_int(sessions_per_second, 0, 100000)}')


def server_view_fields(row):
    """Translate one ``show stat`` row into ServerView keyword arguments."""
    def number(key):
        value = row.get(key) or '0'
        try:
            return int(value)
        except ValueError:
            return 0
    status = (row.get('status') or 'UNKNOWN').strip()
    admin = 'maint' if status.startswith('MAINT') else 'drain' if status.startswith('DRAIN') else 'ready'
    responses = sum(number(k) for k in ('hrsp_1xx', 'hrsp_2xx', 'hrsp_3xx', 'hrsp_4xx', 'hrsp_5xx', 'hrsp_other'))
    return dict(status=status, admin=admin, check=(row.get('check_status') or '').strip(),
                weight=number('weight'), scur=number('scur'), qcur=number('qcur'),
                econ=number('econ'), eresp=number('eresp'), hrsp_5xx=number('hrsp_5xx'),
                responses=responses, rtime_ms=number('rtime'))
