import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
import management
import watch


class SettingsTests(unittest.TestCase):
    def test_saves_empty_and_rejects_stale_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            prefs = management.Preferences(path)
            cfg = {"dry_run": True, "api_base": "https://example.test/api", "device": []}
            prefs.save(dict(config=cfg, revision=0, key="secret"), cfg)
            self.assertEqual(management.Preferences(path).data["config"], cfg)
            self.assertNotIn("secret", str(prefs.public(cfg)))
            with self.assertRaises(management.Conflict):
                prefs.save(dict(config=cfg, revision=0), cfg)
            with self.assertRaisesRegex(ValueError, "Re-enter"):
                prefs.save(dict(config=dict(cfg, api_base="https://other.test/api"), revision=1), cfg)

    def test_match_and_capture(self):
        c = dict(type="http", url="http://device.test/", status=200, timeout_seconds=1)
        response = MagicMock()
        response.__enter__.return_value = response
        response.code = 200
        response.read.return_value = b"Ready on port 7010"
        with patch.object(watch, "client") as client:
            client.return_value.open.return_value = response
            for mode, patterns, passed in [("some", ["bad", "Ready"], True),
                                           ("all", ["Ready", "DOWN"], False),
                                           ("all", ["port", "Ready"], True),
                                           ("regex", [r"(?i)ready on port \d+"], True)]:
                check = dict(c, match=dict(mode=mode, patterns=patterns))
                watch.validate_check(check)
                grab = watch.capture(check)
                self.assertEqual(grab["result"] == "ok", passed)
                self.assertEqual(watch.probe(check), grab["result"])
                self.assertEqual(grab["text"], "Ready on port 7010")
            response.code = 503
            self.assertEqual(watch.capture(check)["result"], "HTTP 503")
        with self.assertRaisesRegex(ValueError, "regular expression"):
            watch.validate_check(dict(c, match=dict(mode="regex", patterns=["("])))

    def test_bindings(self):
        out = management.compose_override(dict(ipv4="127.0.0.1", ipv6="::1", http=8080, https=4443))
        self.assertIn("[::1]:4443:443", out)
