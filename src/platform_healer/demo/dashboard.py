"""Live demo dashboard. Local only by default; it controls only the demo lab."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .page import PAGE


def serve(app, host='127.0.0.1', port=8090):
    if host not in ('127.0.0.1', 'localhost', '::1'):
        print('Warning: the demo dashboard has no authentication; expose it only on a trusted network.')

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, value, content_type='application/json'):
            raw = value.encode() if isinstance(value, str) else json.dumps(value, default=str).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == '/':
                return self.reply(200, PAGE, 'text/html; charset=utf-8')
            if self.path == '/api/state':
                return self.reply(200, app.state())
            if self.path == '/healthz':
                return self.reply(200, {'ok': True})
            self.reply(404, {'error': 'not found'})

        def do_POST(self):
            try:
                origin = self.headers.get('Origin')
                if origin and origin.split('//', 1)[-1] != self.headers.get('Host'):
                    raise ValueError('Cross-origin request refused')
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                    raise ValueError('JSON required')
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 <= size <= 2048:
                    raise ValueError('Request too large')
                data = json.loads(self.rfile.read(size) or b'{}')
                if self.path == '/api/fault':
                    return self.reply(200, {'message': app.inject(str(data['kind']), data.get('target'))})
                if self.path == '/api/clear':
                    return self.reply(200, {'message': app.clear()})
                if self.path == '/api/mode':
                    app.healer.set_mode(str(data['mode']), 'dashboard')
                elif self.path == '/api/approve':
                    app.healer.approve(int(data['id']), 'dashboard operator')
                elif self.path == '/api/decline':
                    app.healer.decline(int(data['id']), 'dashboard operator')
                elif self.path == '/api/acknowledge':
                    app.healer.acknowledge(int(data['id']), 'dashboard operator')
                elif self.path == '/api/tour':
                    if app.scenario_lock.locked():
                        raise ValueError('A guided tour is already running')
                    names = data.get('names') or None
                    threading.Thread(target=app.run_all, args=(names,), daemon=True).start()
                else:
                    return self.reply(404, {'error': 'not found'})
                self.reply(200, {'ok': True})
            except (ValueError, KeyError, RuntimeError) as exc:
                self.reply(409, {'error': str(exc)[:200]})

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    Server((host, port), Handler).serve_forever()
