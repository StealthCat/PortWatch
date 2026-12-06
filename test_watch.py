import contextlib
import http.server
import json
import socketserver
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from unittest.mock import MagicMock

import watch


@contextlib.contextmanager
def serving(server):
    with server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join()


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ready")

    def do_POST(self):
        self.server.received = (self.path, self.headers["X-API-Key"],
                                json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


class Banner(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(b"SSH-2.0-test\r\n")


class Tests(unittest.TestCase):
    def test_protocol_fixtures(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.code = 200
        response.status = 204
        response.read.return_value = b"service ready"
        with patch.object(watch, "client") as client:
            client.return_value.open.return_value = response
            c = dict(type="http", url="http://test/", status=200, contains="ready", timeout_seconds=1)
            self.assertEqual(watch.probe(c), "ok")
            self.assertEqual(watch.probe(dict(c, contains="other")), "response text missing")
            self.assertEqual(watch.cycle("https://test/ports/7/actions", "abc"), 204)
            request = client.return_value.open.call_args.args[0]
            self.assertEqual(json.loads(request.data), {"action": "POWER_CYCLE"})
            self.assertEqual(request.get_header("X-api-key"), "abc")
        with patch.object(watch.socket, "create_connection") as connect:
            connect.return_value.__enter__.return_value.recv.side_effect = [b"S", b"SH-2"]
            self.assertEqual(watch.probe(dict(type="tcp", host="test", port=22,
                                              timeout_seconds=1, contains="SSH-")), "ok")

    def test_http_and_action(self):
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        with serving(server) as port:
            url = f"http://127.0.0.1:{port}"
            check = dict(type="http", url=url, status=200, contains="ready", timeout_seconds=2)
            self.assertEqual(watch.sample(check), "ok")
            self.assertEqual(watch.sample(dict(check, contains="other")), "response text missing")
            self.assertEqual(watch.sample(dict(check, status=204)), "HTTP 200")
            self.assertEqual(watch.cycle(url + "/ports/7/actions", "test-key"), 204)
            self.assertEqual(server.received, ("/ports/7/actions", "test-key", {"action":"POWER_CYCLE"}))

    def test_tcp(self):
        with serving(socketserver.TCPServer(("127.0.0.1", 0), Banner)) as port:
            self.assertEqual(watch.sample(dict(type="tcp", host="127.0.0.1", port=port,
                                               contains="SSH-", timeout_seconds=2)), "ok")

    def test_incidents(self):
        cfg = watch.config(Path(__file__).with_name("watch.toml"))
        d = dict(cfg["device"][0], check=[{}], failure_seconds=2, recovery_seconds=2)
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "db")
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")

            def run(readings, dry=False):
                with patch.object(watch, "sample", side_effect=readings), \
                     patch.object(watch.time, "monotonic", side_effect=range(len(readings))), \
                     patch.object(watch.time, "sleep"), patch.object(watch, "cycle") as cycle:
                    with self.assertRaises(StopIteration):
                        watch.monitor(dict(cfg, dry_run=dry), d, path, "key")
                    return cycle.call_count

            self.assertEqual(run(["bad", "ok", "bad", "bad"]), 0)
            self.assertEqual(run(["bad"] * 5, dry=True), 0)
            self.assertEqual(run(["bad"] * 6), 1)
            self.assertEqual(run(["bad"] * 5), 0)
            self.assertEqual(run(["ok", "bad", "bad", "bad"]), 0)
            self.assertEqual(run(["ok"] * 3 + ["bad"] * 3), 1)


if __name__ == "__main__":
    unittest.main()
