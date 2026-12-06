import contextlib
import http.server
import json
import socketserver
import sqlite3
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch
from unittest.mock import MagicMock

import dashboard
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


class Silent(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.recv(1)


def rejected(code):
    return urllib.error.HTTPError("https://test/actions", code, "refused", {}, None)


class Tests(unittest.TestCase):
    def test_database_listeners(self):
        # Each simulated listener sends its pre-authentication reply on a nonstandard port.
        class Listener(socketserver.BaseRequestHandler):
            def handle(self):
                if self.server.request_bytes:
                    incoming = self.request.makefile("rb").read(len(self.server.request_bytes))
                    self.server.requests.append(incoming)
                self.request.sendall(self.server.reply)

        mysql = b"\x0a8.4.0\x00" + bytes(13) + b"\xff\xff"
        mysql = len(mysql).to_bytes(3, "little") + b"\x00" + mysql
        tds_request = bytes.fromhex("1201001a00000100 00000b0006 0100110001 ff 100000000000 01")
        tds_reply = bytes.fromhex("0401001a00110100 00000b0006 0100110001 ff 100003e80000 03")
        ssl_request = bytes.fromhex("0000000804d2162f")
        for wire, request, reply, phrase in (
            ("mysql", b"", mysql, "8.4.0"),
            ("mssql", tds_request, tds_reply, "16.0.1000"),
            ("postgresql", ssl_request, b"S", "TLS supported"),
            ("postgresql", ssl_request, b"N", "TLS unavailable"),
        ):
            with self.subTest(wire=wire, phrase=phrase), socketserver.TCPServer(("127.0.0.1", 0), Listener) as server:
                server.request_bytes, server.reply, server.requests = request, reply, []
                with serving(server) as port:
                    check = dict(type="tcp", host="127.0.0.1", port=port, timeout_seconds=2, wire=wire)
                    watch.validate_check(check)
                    self.assertEqual(watch.sample(check), "ok")
                    grab = json.loads(watch.sample(dict(check, match=dict(mode="all", patterns=[phrase])), grab=True))
                    self.assertEqual(grab["result"], "ok")
                    self.assertIn(phrase, grab["text"])
                    self.assertEqual(watch.probe(dict(check, contains="missing")), "response pattern missing")
                    server.reply = b"HTTP/1.0 200 OK\r\n\r\n"
                    self.assertNotEqual(watch.probe(check), "ok")
                    if request:
                        self.assertEqual(server.requests, [request] * 4)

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
        cfg = watch.config(Path(__file__).with_name("fixtures") / "monitor.toml")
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

            d["enabled"] = False
            with patch.object(watch, "reserve") as reserve:
                for dry in (False, True):
                    self.assertEqual(run(["bad"] * 6, dry=dry), 0)
                reserve.assert_not_called()
            d["enabled"] = True
            self.assertEqual(run(["bad", "ok", "bad", "bad"]), 0)
            self.assertEqual(run(["bad"] * 5, dry=True), 0)
            self.assertEqual(run(["bad"] * 6), 1)
            self.assertEqual(run(["bad"] * 5), 0)
            self.assertEqual(run(["ok", "bad", "bad", "bad"]), 0)
            self.assertEqual(run(["ok"] * 3 + ["bad"] * 3), 1)

    def test_controller_failures(self):
        cfg = dict(watch.config(Path(__file__).with_name("fixtures") / "monitor.toml"), dry_run=False)
        d = dict(cfg["device"][0], check=[{}], failure_seconds=2, recovery_seconds=2)
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "db")
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")

            def run(count, error):
                with patch.object(watch, "sample", side_effect=["bad"] * count), \
                     patch.object(watch.time, "monotonic", side_effect=range(count)), \
                     patch.object(watch.time, "sleep"), patch.object(watch, "cycle", side_effect=error) as cycle:
                    with self.assertRaises(StopIteration), self.assertLogs("portwatch", "ERROR") as logs:
                        watch.monitor(cfg, d, path, "key")
                    return cycle.call_count, logs.output

            def held():
                with contextlib.closing(sqlite3.connect(path)) as db:
                    return db.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]

            # A refusal sent no cycle: rearm and try again one failure window later.
            calls, logs = run(7, rejected(401))
            self.assertEqual(calls, 3)
            self.assertIn("rejected HTTP 401", logs[0])
            self.assertEqual(held(), 0)
            # Uncertain outcomes keep the reservation, including across a restart.
            for error in (rejected(503), TimeoutError()):
                calls, logs = run(7, error)
                self.assertEqual(calls, 1)
                self.assertIn("unconfirmed", logs[0])
                self.assertEqual(held(), 1)
                with patch.object(watch, "sample", side_effect=["bad"] * 7), \
                     patch.object(watch.time, "monotonic", side_effect=range(7)), \
                     patch.object(watch.time, "sleep"), patch.object(watch, "cycle") as cycle:
                    with self.assertRaises(StopIteration):
                        watch.monitor(cfg, d, path, "key")
                    self.assertEqual(cycle.call_count, 0)
                with contextlib.closing(sqlite3.connect(path)) as db, db:
                    db.execute("DELETE FROM incidents")

    def test_probe_failures_are_results(self):
        check = dict(type="tcp", host="repeater..example.net", port=22, timeout_seconds=1)
        self.assertEqual(watch.sample(check), "UnicodeEncodeError")
        self.assertEqual(watch.sample(dict(type="http", url="http://repeater..example.net/", status=200,
                                           timeout_seconds=1)), "UnicodeEncodeError")
        crashed = subprocess.CompletedProcess([], 1, stdout="", stderr="Traceback")
        with patch.object(watch.subprocess, "run", return_value=crashed):
            self.assertEqual(watch.sample(check), "probe error")
        with patch.object(watch.subprocess, "run", side_effect=subprocess.TimeoutExpired([], 1)):
            self.assertEqual(watch.sample(check), "timeout")
        # The deadline belongs to the worker, so its start-up time is not charged to the endpoint.
        with serving(socketserver.TCPServer(("127.0.0.1", 0), Silent)) as port:
            started = time.monotonic()
            result = watch.sample(dict(type="tcp", host="127.0.0.1", port=port, contains="SSH-", timeout_seconds=1))
            self.assertIn(result, ("timeout", "TimeoutError"))
            self.assertLess(time.monotonic() - started, 1 + watch.STARTUP_GRACE)

    def test_config_rejections(self):
        text = (Path(__file__).with_name("fixtures") / "monitor.toml").read_text()
        cases = [
            ('timeout_seconds = 5\n', '', "missing timeout_seconds"),
            ('name = "mesh-repeater"', 'name = 5', "name must be text"),
            ('name = "mesh-repeater"', 'name = " "', "name cannot be blank"),
            ('[[device]]', '[device]', "[[device]] table"),
            ('site_id = "00000000-0000-4000-8000-000000000001"', 'site_id = "site"', "site_id must be a UUID"),
            ('port = 7', 'port = "7"', "port must be a whole number"),
            ('dry_run = true', 'dry_run = "yes"', "dry_run must be true or false"),
            ('dry_run = true\n', '', "missing dry_run"),
            ('type = "http"', 'type = "icmp"', "unknown check type"),
            ('status = 200', 'status = 200\nsend = "x"', "unknown settings"),
            ('https://unifi.example.net', 'http://unifi.example.net', "invalid URL"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "watch.toml"
            for old, new, message in cases:
                self.assertIn(old, text)
                path.write_text(text.replace(old, new, 1))
                with self.assertRaises(ValueError) as caught:
                    watch.config(path)
                self.assertIn(message, str(caught.exception))
            path.write_text(text[:text.index("[[device.check]]")])
            with self.assertRaisesRegex(ValueError, r"\[\[device.check\]\] table"):
                watch.config(path)
            device = text[text.index("[[device]]"):]
            path.write_text(text + device.replace("mesh-repeater", "second", 1))
            with self.assertRaisesRegex(ValueError, "unique name and port mapping"):
                watch.config(path)
            path.write_text(text)
            with patch.dict(watch.os.environ, CONFIG=str(path)), patch.object(watch.sys, "argv", ["watch", "validate"]):
                watch.main()
            path.write_text(text.replace("dry_run = true", "dry_run = false"))
            env = {k: v for k, v in watch.os.environ.items() if k != "UNIFI_API_KEY"}
            with patch.dict(watch.os.environ, dict(env, CONFIG=str(path)), clear=True), \
                 patch.object(watch.sys, "argv", ["watch"]):
                with self.assertRaisesRegex(SystemExit, "live mode requires UNIFI_API_KEY"):
                    watch.main()
            path.write_text("dry_run = ")
            with patch.dict(watch.os.environ, CONFIG=str(path)), patch.object(watch.sys, "argv", ["watch", "validate"]):
                with self.assertRaisesRegex(SystemExit, "Invalid configuration"):
                    watch.main()

    def test_dashboard_web_checks_show_the_resolved_protocol(self):
        cfg = watch.config(Path(__file__).with_name("fixtures") / "monitor.toml")
        device = cfg["device"][0]
        device["host"] = "repeater.example.net"
        device["check"] = [
            dict(type="http", url="http://repeater.example.net:443", status=307),
            dict(type="http", scheme="https", port=8443, path="/", status=200),
            dict(type="http", url="https://repeater.example.net/health", method="HEAD", status=200),
        ]
        checks = dashboard.Dashboard(cfg).devices[device["name"]]["checks"]
        self.assertEqual([c["name"] for c in checks], ["HTTP /", "HTTPS /", "HTTPS /health (HEAD)"])

    def test_dashboard_snapshot(self):
        cfg = watch.config(Path(__file__).with_name("fixtures") / "monitor.toml")
        board = dashboard.Dashboard(cfg)
        device = board.devices["mesh-repeater"]
        self.assertEqual([c["name"] for c in device["checks"]], ["HTTP /health", "TCP :22"])
        self.assertEqual(device["checks"][0]["expected"], "200 + ready")
        self.assertEqual(device["status"], "Pending")
        board.update("mesh-repeater", ["ok", "timeout"], 100.0, False, None)
        self.assertEqual((device["status"], device["since"], device["reserved"]), ("Failing", 100.0, False))
        self.assertEqual([msg for _, msg in device["events"]], ["TCP :22 · timeout", "HTTP /health · ok"])
        board.update("mesh-repeater", ["ok", "ok"], None, True, "Recovered and rearmed")
        self.assertEqual(device["status"], "Healthy")
        self.assertEqual(device["events"][0][1], "Recovered and rearmed")
        for _ in range(50):
            board.update("mesh-repeater", ["ok", "ok"], None, False, "note")
        self.assertEqual(len(device["events"]), 40)
        json.dumps(list(board.devices.values()))


if __name__ == "__main__":
    unittest.main()
