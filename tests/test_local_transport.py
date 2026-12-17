import http.server
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.local import request
from nexus.state import Store, Blocked


class TransportTests(unittest.TestCase):
    def test_stop_interrupts_inflight_local_response(self):
        received = threading.Event()
        release = threading.Event()
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                received.set()
                release.wait(3)
                try:
                    self.send_response(200); self.end_headers(); self.wfile.write(b'{}')
                except (OSError, BrokenPipeError): pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            def stop():
                if received.wait(2): (Path(directory) / 'STOP').touch()
            stopper = threading.Thread(target=stop, daemon=True)
            stopper.start()
            try:
                with patch('nexus.local.PORT', server.server_port):
                    began=time.monotonic()
                    with self.assertRaises(Blocked): request('/api/chat', {'model':'test'}, store)
                    self.assertTrue(received.is_set(), 'loopback access required; cannot count connection denial as STOP success')
                    self.assertLess(time.monotonic()-began, 1.5)
            finally:
                stopper.join(timeout=3)
                release.set(); store.close(); server.shutdown(); server.server_close()

    def test_launcher_refuses_unowned_server(self):
        from nexus.launcher import start
        class Reply:
            status=200
            def read(self, _): return json.dumps({'version':'1'}).encode()
        with patch('nexus.launcher.Path') as path, patch('nexus.launcher.http.client.HTTPConnection') as conn:
            path.return_value.__truediv__.return_value.read_text.side_effect=FileNotFoundError
            conn.return_value.getresponse.return_value=Reply()
            with self.assertRaises(Blocked): start()


if __name__ == '__main__': unittest.main()
