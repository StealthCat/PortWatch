import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import dashboard
import watch

SITE, SWITCH = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"


def device(**changes):
    return dict(dict(name="camera", host="camera.lan", site_id=SITE, switch_id=SWITCH, port=7, interval_seconds=1,
                     failure_seconds=10, recovery_seconds=10,
                     check=[dict(type="tcp", port=22, timeout_seconds=2),
                            dict(type="http", scheme="https", port=8443, path="/health?full=1", status=200, timeout_seconds=2),
                            dict(type="http", scheme="http", status=200, timeout_seconds=2)]), **changes)


def config(*devices):
    return dict(dry_run=True, api_base="https://controller.lan/api", device=list(devices))


class EndpointHostTests(unittest.TestCase):
    def test_checks_share_the_endpoint_host(self):
        d = watch.validate(config(device(host="  camera.lan ")))["device"][0]
        self.assertEqual(d["host"], "camera.lan")
        resolved = [watch.resolve_check(c, d["host"]) for c in d["check"]]
        self.assertEqual(resolved[0], dict(type="tcp", host="camera.lan", port=22, timeout_seconds=2))
        self.assertEqual(resolved[1], dict(type="http", url="https://camera.lan:8443/health?full=1", status=200, timeout_seconds=2))
        self.assertEqual(resolved[2]["url"], "http://camera.lan/")
        # The stored checks stay host-free; an IPv6 literal is bracketed in URLs only.
        self.assertNotIn("host", d["check"][0])
        self.assertEqual(watch.resolve_check(d["check"][1], "2001:db8::7")["url"], "https://[2001:db8::7]:8443/health?full=1")
        self.assertEqual(watch.resolve_check(d["check"][0], "2001:db8::7")["host"], "2001:db8::7")
        # A check may still name its own address, as configurations before this release do.
        own = [dict(type="tcp", host="other.lan", port=22, timeout_seconds=2),
               dict(type="http", url="http://other.lan/x", status=200, timeout_seconds=2)]
        legacy = device(check=own)
        del legacy["host"]
        for d in (watch.validate(config(legacy))["device"][0], watch.validate(config(device(check=own)))["device"][0]):
            self.assertEqual([watch.resolve_check(c, d.get("host")) for c in d["check"]], own)

    def test_rejections(self):
        tcp, web = device()["check"][0], device()["check"][1]
        no_host = device()
        del no_host["host"]
        cases = [(no_host, "missing TCP host"),
                 (dict(no_host, check=[web]), "set the endpoint host"),
                 (device(host=" "), "hostname or IP address"),
                 (device(host="http://camera.lan"), "hostname or IP address"),
                 (device(host="a b"), "hostname or IP address"),
                 (device(host=5), "host must be text"),
                 (device(check=[dict(web, scheme="ftp")]), "scheme must be http or https"),
                 (device(check=[dict(web, path="health")]), "path must start with /"),
                 (device(check=[dict(web, port=0)]), "invalid HTTP port"),
                 (device(check=[dict(web, url="http://camera.lan/")]), "use either url or scheme"),
                 (device(check=[dict(tcp, host=" ")]), "missing TCP host")]
        for bad, message in cases:
            with self.assertRaises(ValueError) as caught:
                watch.validate(config(bad))
            self.assertIn(message, str(caught.exception))

    def test_probes_and_dashboard_use_the_resolved_address(self):
        d = watch.validate(config(device()))["device"][0]
        board = dashboard.Dashboard(config(d))
        self.assertEqual([c["name"] for c in board.devices["camera"]["checks"]], ["TCP :22", "HTTPS /health", "HTTP /"])
        seen = []
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "db")
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")
            with patch.object(watch, "sample", side_effect=lambda c: seen.append(c) or (_ for _ in ()).throw(StopIteration)):
                with self.assertRaises(StopIteration):
                    watch.monitor(config(d), d, path, None)
        self.assertEqual(seen, [dict(type="tcp", host="camera.lan", port=22, timeout_seconds=2)])


class ReloadTests(unittest.TestCase):
    """A settings reload replaces the process; untouched endpoints keep their countdowns."""

    def database(self, tmp):
        path = str(Path(tmp) / "watch.sqlite")
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")
        return path

    def test_untouched_endpoint_keeps_its_countdown_and_history(self):
        kept, edited = device(name="kept"), device(name="edited", port=8)
        cfg = watch.validate(config(kept, edited))
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "resume.json"
            before = dashboard.Dashboard(cfg)
            now = time.monotonic()
            for name in ("kept", "edited"):
                before.update(name, ["ok", "timeout", "ok"], time.time() - 6, False, None)
                before.timers[name] = (now - 6, None)
            watch.save_resume(file, before.snapshot())
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            # The controller changes and one endpoint is edited; the other is saved as it was.
            changed = watch.validate(dict(config(device(name="kept"), device(name="edited", port=9)),
                                          api_base="https://other.lan/api"))
            resume = watch.load_resume(file)
            self.assertFalse(file.exists())
            after = dashboard.Dashboard(changed, resume)
            view = after.devices["kept"]
            self.assertEqual((view["status"], view["reserved"]), ("Failing", False))
            self.assertAlmostEqual(view["since"], before.devices["kept"]["since"])
            self.assertEqual([c["result"] for c in view["checks"]], ["ok", "timeout", "ok"])
            self.assertEqual([msg for _, msg in view["events"]], [msg for _, msg in before.devices["kept"]["events"]])
            self.assertEqual((after.devices["edited"]["status"], after.devices["edited"]["events"]), ("Pending", []))
            kept_state, edited_state = (resume.get(watch.fingerprint(d)) for d in changed["device"])
            self.assertIsNone(edited_state)
            self.assertAlmostEqual(kept_state["failed"], 6, delta=1)
            self.assertIsNone(kept_state["healthy"])

    def run_rounds(self, tmp, d, resume, rounds):
        """Fail each round one second apart; return the dry-run decision times."""
        clock = iter(float(n // 2) for n in range(4 * rounds))
        with patch.object(watch, "sample", side_effect=["bad"] * rounds), patch.object(watch.time, "sleep"), \
             patch.object(watch.time, "monotonic", side_effect=lambda: next(clock)), \
             self.assertLogs("portwatch", "INFO") as logs, self.assertRaises(StopIteration):
            board = dashboard.Dashboard(config(d))
            board.integrations = unittest.mock.MagicMock(resolved="")
            watch.monitor(config(d), d, self.database(tmp), None, board, resume)
        return sum("DRY RUN would cycle" in line for line in logs.output), board

    def test_resumed_countdown_reaches_the_threshold_sooner(self):
        d = watch.validate(config(device(check=[dict(type="tcp", port=22, timeout_seconds=2)])))["device"][0]
        with tempfile.TemporaryDirectory() as tmp:
            fresh, _ = self.run_rounds(tmp, d, None, 4)
            self.assertEqual(fresh, 0)   # Four seconds into a ten-second window.
        with tempfile.TemporaryDirectory() as tmp:
            resumed, board = self.run_rounds(tmp, d, dict(failed=8.0, healthy=None), 4)
            self.assertEqual(resumed, 1)  # Eight seconds were already on the clock.
            self.assertIsNotNone(board.timers["camera"][0])

    def test_stale_or_damaged_snapshots_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "resume.json"
            self.assertEqual(watch.load_resume(file), {})
            entry = dict(failed=3.0, healthy=None, view={})
            for text in ("not json", json.dumps(dict(saved_at=time.time() - watch.RESUME_WINDOW - 5, devices=dict(a=entry))),
                         json.dumps(dict(saved_at=time.time() + 600, devices=dict(a=entry))), json.dumps([1])):
                file.write_text(text)
                self.assertEqual(watch.load_resume(file), {})
            file.write_text(json.dumps(dict(saved_at=time.time() - 5, devices=dict(a=entry))))
            self.assertAlmostEqual(watch.load_resume(file)["a"]["failed"], 8, delta=1)


if __name__ == "__main__":
    unittest.main()
