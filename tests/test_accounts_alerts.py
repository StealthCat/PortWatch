import http.client
import json
import logging
import os
import tempfile
import urllib.error
import unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import MagicMock, patch
from accounts import Accounts
from integrations import Integrations


class Features(unittest.TestCase):
    def test_sample_migration(self):
        import tomllib
        from management import Preferences
        fixture = Path(__file__).parent / "fixtures" / "monitor.toml"
        cfg = tomllib.loads(fixture.read_text())
        cfg["device"].append(dict(cfg["device"][0],name="Custom"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"preferences.json"
            path.write_text(json.dumps(dict(config=cfg,admin="obsolete")))
            data = Preferences(path).data
            self.assertNotIn("admin", data)
            self.assertEqual([d["name"] for d in data["config"]["device"]], ["Custom"])
            self.assertEqual(json.loads(path.read_text()),data)

    def test_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            users=Accounts(Path(tmp)/"state")
            users.change(dict(name="bob",password="a-long-password",role="admin"),bootstrap=True)
            cookie="pw_session="+users.login("bob","a-long-password")
            self.assertEqual(users.session(cookie),("admin",))
            with self.assertRaises(ValueError):
                users.change(dict(name="bob",action="delete"))
            users.change(dict(name="viewer",role="viewer",password="other-password"))
            viewer="pw_session="+users.login("viewer","other-password")
            self.assertEqual(users.session(viewer),("viewer",))
            users.change(dict(action="delete",name="viewer"))
            self.assertIsNone(users.session(viewer))
            users.session(cookie,logout=True)
            self.assertIsNone(users.session(cookie))

    def test_post_restart_notifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            service=Integrations(Path(tmp)/"state","https://example.test","test")
            service.save(dict(enabled=True,token="app",user="user",grace=5))
            with patch("integrations.time.time",side_effect=[100,101,102,109,110]):
                for restart in [False,True,False,False,False]:
                    service.observe("target","radio",False,restart)
            with closing(service.db()) as db:
                alerts=[r[0] for r in db.execute("SELECT message FROM push_queue ORDER BY id")]
            self.assertEqual(len(alerts),3)
            self.assertIn("accepted",alerts[1])
            self.assertIn("still down",alerts[2])
            with patch("integrations.client") as client:
                response=client.return_value.open.return_value.__enter__.return_value
                response.read.return_value=b'{"data":[]}'
                service.heartbeat()
                self.assertEqual(service.health["state"],"Up")
                response.read.return_value=b"{}"
                service.heartbeat()
                self.assertEqual(service.health["state"],"Down")
                response.read.return_value=b'{"status":1}'
                service.deliver()
                with closing(service.db()) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM push_queue").fetchone()[0],2)

    def test_recovery_is_announced_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/"state")
            # A database from an earlier release has no record of restarts.
            with closing(__import__("sqlite3").connect(path)) as db, db:
                db.execute("CREATE TABLE alert_state(endpoint TEXT PRIMARY KEY, failed INTEGER, deadline REAL)")
                db.execute("INSERT INTO alert_state VALUES('old',1,NULL)")
            service=Integrations(path,"","")
            service.save(dict(enabled=True,token="app",user="user",grace=5))
            def alerts():
                with closing(service.db()) as db, db:
                    rows=[r[0] for r in db.execute("SELECT message FROM push_queue ORDER BY id")]
                    db.execute("DELETE FROM push_queue")
                return rows
            # Healthy from the start, and staying healthy, says nothing.
            service.observe("t","radio",True,False)
            service.observe("t","radio",True,False)
            self.assertEqual(alerts(),[])
            # Down, restarted, down past the deadline, then back: the recovery names the restart.
            with patch("integrations.time.time",side_effect=[100,101,110,120,121]):
                service.observe("t","radio",False,False)
                service.observe("t","radio",False,True)
                service.observe("t","radio",False,False)
                service.observe("t","radio",True,False)
                service.observe("t","radio",True,False)
            self.assertEqual(alerts(),["radio: Endpoint check failed","radio: UniFi accepted the PoE restart",
                                       "radio: Endpoint still down after PoE restart (5s recovery window)",
                                       "radio: Endpoint restored after PoE restart"])
            # An outage that clears without a restart, including after an earlier restarted one.
            service.observe("t","radio",False,False)
            service.observe("t","radio",True,False)
            self.assertEqual(alerts(),["radio: Endpoint check failed","radio: Endpoint restored"])
            # An endpoint that was already down before the upgrade is announced when it returns.
            service.observe("old","camera",True,False)
            self.assertEqual(alerts(),["camera: Endpoint restored"])
            # With notifications off nothing is queued, and state is still tracked.
            service.save(dict(enabled=False,grace=5))
            service.observe("t","radio",False,False)
            service.observe("t","radio",True,False)
            self.assertEqual(alerts(),[])

    def test_alerts_name_the_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            service=Integrations(str(Path(tmp)/"state"),"","")
            service.save(dict(enabled=True,token="app",user="user",grace=5))
            def alerts():
                with closing(service.db()) as db, db:
                    rows=[r[0] for r in db.execute("SELECT message FROM push_queue ORDER BY id")]
                    db.execute("DELETE FROM push_queue")
                return rows
            # The failure names the failing check and its result; the passing check is left out.
            service.observe("t","radio",False,False,[("TCP :22","timeout")])
            self.assertEqual(alerts(),["radio: Endpoint check failed: TCP :22 (timeout)"])
            # Another check failing later in the same outage is not a new alert, but is named on recovery.
            service.observe("t","radio",False,False,[("HTTP /login","HTTP 500")])
            service.observe("t","radio",False,True,[("TCP :22","timeout"),("HTTP /login","HTTP 500")])
            service.observe("t","radio",True,False,[])
            self.assertEqual(alerts(),["radio: UniFi accepted the PoE restart",
                                       "radio: Endpoint restored after PoE restart: TCP :22, HTTP /login"])
            # The next outage starts a fresh list.
            service.observe("t","radio",False,False,[("DNS A example.com","DNS SERVFAIL")])
            service.observe("t","radio",True,False,[])
            self.assertEqual(alerts(),["radio: Endpoint check failed: DNS A example.com (DNS SERVFAIL)",
                                       "radio: Endpoint restored: DNS A example.com"])
            # Long lists are shortened.
            many=[(f"TCP :{port}","timeout") for port in range(1,9)]
            service.observe("t","radio",False,False,many)
            service.observe("t","radio",True,False,[])
            first,second=alerts()
            self.assertTrue(first.endswith("TCP :5 (timeout) and 3 more"),first)
            self.assertTrue(second.endswith("TCP :5 and 3 more"),second)

    def test_monitor_reports_failing_checks_by_name(self):
        import dashboard
        import watch
        cfg = watch.config(Path(__file__).parent / "fixtures" / "monitor.toml")
        d = cfg["device"][0]
        with tempfile.TemporaryDirectory() as tmp, patch.object(Integrations, "start"), \
             patch.dict(os.environ, STATE_DB=str(Path(tmp) / "watch.sqlite")):
            path = str(Path(tmp) / "db")
            with closing(__import__("sqlite3").connect(path)) as db:
                db.execute("CREATE TABLE incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")
            board = dashboard.Dashboard(cfg)
            names = [c["name"] for c in board.devices[d["name"]]["checks"]]
            results = ["timeout"] + ["ok"] * (len(names) - 1)
            board.integrations = MagicMock()
            observe = board.integrations.observe
            with patch.object(watch, "sample", side_effect=results), \
                 patch.object(watch.time, "sleep", side_effect=StopIteration), self.assertRaises(StopIteration):
                watch.monitor(cfg, d, path, None, board)
            self.assertEqual(observe.call_args.args[2:], (False, False, [(names[0], "timeout")]))

    def test_login_throttle_is_per_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            users = Accounts(Path(tmp) / "state")
            users.change(dict(name="bob", password="a-long-password", role="admin"), bootstrap=True)
            with patch("accounts.hashlib.pbkdf2_hmac", wraps=__import__("hashlib").pbkdf2_hmac) as hashed:
                for _ in range(12):
                    self.assertIsNone(users.login("bob", "wrong-password", "203.0.113.9"))
                    self.assertIsNone(users.login("nobody", "wrong-password", "203.0.113.9"))
                # Ten guesses per name are hashed; later ones are refused without work.
                self.assertEqual(hashed.call_count, 20)
            # The guessing address is limited, even with the right password ...
            self.assertIsNone(users.login("bob", "a-long-password", "203.0.113.9"))
            # ... but the administrator signing in from elsewhere is not locked out.
            self.assertTrue(users.login("bob", "a-long-password", "198.51.100.7"))
            # A password changed while a sign-in is being hashed does not yield a session.
            real = __import__("hashlib").pbkdf2_hmac

            def racing(*args):
                digest = real(*args)
                with closing(users.db()) as db, db:
                    db.execute("UPDATE accounts SET digest=? WHERE name='bob'", (b"changed",))
                return digest

            with patch("accounts.hashlib.pbkdf2_hmac", side_effect=racing):
                self.assertIsNone(users.login("bob", "a-long-password", "198.51.100.8"))

    def test_rejected_alerts_are_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = Integrations(Path(tmp) / "state", "", "")
            service.save(dict(enabled=True, token="app", user="user", grace=5))

            def queued():
                with closing(service.db()) as db:
                    return db.execute("SELECT count(*),max(tries) FROM push_queue").fetchone()

            service.observe("target", "radio", False, False)
            refused = urllib.error.HTTPError("https://api.pushover.net", 400, "Bad Request", {}, None)
            with patch("integrations.client") as client, self.assertLogs(level="ERROR"):
                client.return_value.open.side_effect = refused
                service.deliver()
            self.assertEqual(queued()[0], 0)
            self.assertIn("rejected", service.settings()["error"])
            # Outages and rate limits are retried, up to a ceiling.
            service.observe("other", "radio", False, False)
            busy = urllib.error.HTTPError("https://api.pushover.net", 429, "Slow down", {}, None)
            with patch("integrations.client") as client, self.assertLogs(level="WARNING"):
                client.return_value.open.side_effect = busy
                service.deliver()
            self.assertEqual(queued(), (1, 1))
            import integrations
            with closing(service.db()) as db, db:
                db.execute("UPDATE push_queue SET next=0,tries=?", (integrations.MAX_TRIES - 1,))
            with patch("integrations.client") as client, self.assertLogs(level="ERROR"):
                client.return_value.open.side_effect = TimeoutError()
                service.deliver()
            self.assertEqual(queued()[0], 0)
            # The queue keeps only the newest alerts while delivery is failing.
            for number in range(integrations.QUEUE_LIMIT + 5):
                service.observe(f"t{number}", "radio", False, False)
            self.assertEqual(queued()[0], integrations.QUEUE_LIMIT)
            service.save(dict(enabled=True, grace=5))
            self.assertEqual(service.settings()["error"], "")

    def test_alert_failure_does_not_stop_monitoring(self):
        import watch
        cfg = dict(dry_run=True, api_base="https://example.test/api")
        d = dict(name="radio", site_id="s", switch_id="w", port=1, interval_seconds=1,
                 failure_seconds=5, recovery_seconds=5, check=[{}])
        board = MagicMock(retired=False)
        board.integrations.observe.side_effect = __import__("sqlite3").OperationalError("database is locked")
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "db")
            with closing(__import__("sqlite3").connect(path)) as db:
                db.execute("CREATE TABLE incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")
            with patch.object(watch, "sample", side_effect=["bad", "bad", "bad"]), patch.object(watch.time, "sleep"), \
                 self.assertLogs("portwatch", "ERROR") as logs, self.assertRaises(StopIteration):
                watch.monitor(cfg, d, path, None, board)
        self.assertEqual(board.integrations.observe.call_count, 3)
        self.assertEqual(board.update.call_count, 3)
        self.assertIn("alert state update failed", logs.output[0])

    def test_http_access_rules(self):
        import dashboard
        import management
        import watch
        cfg = watch.validate(dict(dry_run=True, api_base="", device=[]))
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, STATE_DB=str(Path(tmp) / "watch.sqlite"), PORTWATCH_PROXY_DIR=tmp), \
             patch.object(Integrations, "start"):
            users = Accounts(os.environ["STATE_DB"])
            users.change(dict(name="root", password="a-long-password", role="admin"), bootstrap=True)
            users.change(dict(name="guest", password="other-password", role="viewer"))
            server = dashboard.Dashboard(cfg).serve(management.Preferences(Path(tmp) / "preferences.json"), cfg,
                                                    ("127.0.0.1", 0))
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

            def call(method, path, body=None, cookie="", source=None):
                conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
                headers = {"Cookie": cookie}
                if body is not None:
                    headers["Content-Type"] = "application/json"
                if source:
                    headers["X-Forwarded-For"] = source
                conn.request(method, path, None if body is None else json.dumps(body), headers)
                response = conn.getresponse()
                text = response.read().decode()
                conn.close()
                return response.status, text, response.getheader("Set-Cookie", "").split(";")[0]

            def login(name, password, **extra):
                return call("POST", "/api/login", dict(name=name, password=password), **extra)

            admin, viewer = login("root", "a-long-password")[2], login("guest", "other-password")[2]
            self.assertTrue(admin.startswith("pw_session=") and viewer.startswith("pw_session="))
            pages = ["/settings", "/settings/accounts", "/settings/tls"]
            reads = ["/api/settings", "/api/users", "/api/pushover", "/api/tls"]
            writes = ["/api/settings", "/api/users", "/api/pushover", "/api/tls", "/api/grab", "/api/network"]
            # Anonymous: only the sign-in page.
            self.assertEqual(call("GET", "/login")[0], 200)
            self.assertEqual([call("GET", p)[0] for p in ["/"] + pages], [303] * 4)
            self.assertEqual([call("GET", p)[0] for p in ["/api/status"] + reads], [401] * 5)
            self.assertEqual([call("POST", p, {})[0] for p in writes], [403] * 6)
            # Viewer: the dashboard and its status only.
            self.assertEqual([call("GET", p, cookie=viewer)[0] for p in ["/", "/api/status"]], [200, 200])
            self.assertFalse(json.loads(call("GET", "/api/status", cookie=viewer)[1])["admin"])
            self.assertEqual([call("GET", p, cookie=viewer)[0] for p in pages + reads], [403] * 7)
            self.assertEqual([call("POST", p, {}, cookie=viewer)[0] for p in writes], [403] * 6)
            # Administrator: everything, and secrets are never echoed.
            self.assertEqual([call("GET", p, cookie=admin)[0] for p in ["/", "/api/status"] + pages + reads], [200] * 9)
            self.assertNotIn("digest", call("GET", "/api/users", cookie=admin)[1])
            self.assertEqual(call("GET", "/nothing", cookie=admin)[0], 404)
            # Validation messages arrive intact, including non-Latin-1 text.
            status, text, _ = call("POST", "/api/users", dict(name="new", role="viewer", password="short"), cookie=admin)
            self.assertEqual(status, 400)
            self.assertIn("<p>Use a password of 12–512 characters</p>", text)
            device = dict(name="客厅", site_id="x", switch_id="x", port=1, interval_seconds=1, failure_seconds=1,
                          recovery_seconds=1, check=[])
            status, text, _ = call("POST", "/api/settings", dict(revision=0, config=dict(cfg, device=[device])), cookie=admin)
            self.assertEqual(status, 400)
            self.assertIn("客厅", text)
            self.assertEqual(call("POST", "/api/users", {}, cookie=admin)[0], 400)
            self.assertEqual(call("POST", "/api/network", dict(ipv4="127.0.0.1", ipv6="::1%x", http=1, https=2),
                                  cookie=admin)[0], 400)
            # Guessing from one address does not lock the administrator out from another.
            for _ in range(10):
                self.assertEqual(login("root", "wrong-password", source="203.0.113.9")[0], 401)
            self.assertEqual(login("root", "a-long-password", source="203.0.113.9")[0], 401)
            self.assertEqual(login("root", "a-long-password", source="198.51.100.7")[0], 204)
            # Signing out revokes the session.
            self.assertEqual(call("POST", "/api/logout", {}, cookie=viewer)[0], 204)
            self.assertEqual(call("GET", "/api/status", cookie=viewer)[0], 401)
