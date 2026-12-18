import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock
import management
import watch


class SettingsTests(unittest.TestCase):
    def test_protocol_icon_survives_reload_without_resetting_monitoring(self):
        cfg = watch.config(Path(__file__).with_name("fixtures") / "monitor.toml")
        original = cfg["device"][0]
        for icon in ("clock", "dns"):
            with self.subTest(icon=icon), tempfile.TemporaryDirectory() as tmp:
                prefs = management.Preferences(Path(tmp) / "preferences.json")
                edit = dict(original_name=original["name"], device=dict(original, icon=icon))
                prefs.save(dict(section="endpoint", config=edit, revision=0), cfg)
                saved = management.Preferences(prefs.path).data["config"]["device"][0]
                self.assertEqual(saved["icon"], icon)
                self.assertEqual(watch.fingerprint(saved), watch.fingerprint(original))

    def test_save_and_remove_one_endpoint(self):
        cfg = watch.config(Path(__file__).with_name("fixtures") / "monitor.toml")
        first = cfg["device"][0]
        second = dict(first, name="Second", port=8)
        with tempfile.TemporaryDirectory() as tmp:
            prefs = management.Preferences(Path(tmp) / "preferences.json")
            def edit(original, device, revision):
                prefs.save(dict(section="endpoint", config=dict(original_name=original, device=device),
                                revision=revision), cfg)
            edit(None, second, 0)
            renamed = dict(first, name="Renamed")
            edit(first["name"], renamed, 1)
            self.assertEqual(prefs.data["config"]["device"], [renamed, second])
            with self.assertRaises(management.Conflict):
                edit("Second", None, 1)
            with self.assertRaises(ValueError):
                edit("Renamed", dict(renamed, port=8), 2)
            edit("Renamed", None, 2)
            self.assertEqual(management.Preferences(prefs.path).data["config"]["device"], [second])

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

    @patch.dict("os.environ", {"UNIFI_API_KEY": "environment-key"})
    def test_keep_existing_key_when_changing_controller(self):
        current = dict(dry_run=False, api_base="https://old.test/api", device=[])
        changed = dict(current, api_base="https://new.test/api")
        for stored in (None, "stored-key"):
            with self.subTest(stored=stored), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "preferences.json"
                prefs = management.Preferences(path)
                initial = dict(config=current, revision=0)
                if stored is not None:
                    initial["key"] = stored
                prefs.save(initial, current)
                # The browser omits the key field when Keep existing is selected.
                prefs.save(dict(config=changed, revision=1), current)
                loaded = management.Preferences(path)
                self.assertEqual(loaded.data["config"], changed)
                self.assertEqual(loaded.secret("key", "UNIFI_API_KEY"), stored or "environment-key")
                self.assertEqual("key" in loaded.data, stored is not None)


    def test_scoped_saves_merge_persisted_config_and_reject_invalid_endpoint(self):
        current = dict(api_base="", dry_run=True, device=[])
        with tempfile.TemporaryDirectory() as tmp:
            prefs = management.Preferences(Path(tmp)/"prefs")
            controller = dict(api_base="controller.test", dry_run=True)
            prefs.save(dict(section="controller", config=controller, key="first", revision=0), current)
            with self.assertRaises(ValueError):
                prefs.save(dict(section="endpoints", config={"device":[{"name":"unfinished"}]}, revision=1), current)
            prefs.save(dict(section="endpoints", config={"device":[]}, revision=1), current)
            self.assertEqual(prefs.data["config"]["api_base"], "https://controller.test")
            self.assertEqual(prefs.data["key"], "first")
            with self.assertRaises(management.Conflict):
                prefs.save(dict(section="controller", config=controller, revision=0), current)
            with self.assertRaises(ValueError):
                prefs.save(dict(section="endpoints", config={"device":[]}, key="", revision=2), current)

    def test_match_and_capture(self):
        c = dict(type="http", url="http://device.test/", status=200, timeout_seconds=1)
        response = MagicMock()
        response.__enter__.return_value = response
        response.code = 200
        body = b"Ready on port 7010"

        def serve(stream=False):
            response.read1.reset_mock()
            response.read1.side_effect = iter(lambda: body, None) if stream else [body, b""]
        with patch.object(watch, "client") as client:
            client.return_value.open.return_value = response
            for mode, patterns, passed in [("some", ["bad", "Ready"], True),
                                           ("all", ["Ready", "DOWN"], False),
                                           ("all", ["port", "Ready"], True),
                                           ("regex", [r"(?i)ready on port \d+"], True)]:
                check = dict(c, match=dict(mode=mode, patterns=patterns))
                watch.validate_check(check)
                serve()
                grab = watch.capture(check)
                self.assertEqual(grab["result"] == "ok", passed)
                serve()
                self.assertEqual(watch.probe(check), grab["result"])
                self.assertEqual(grab["text"], "Ready on port 7010")
                if passed:
                    # Monitoring stops at the first match even when the response never ends.
                    serve(stream=True)
                    self.assertEqual(watch.probe(check), "ok")
                    self.assertEqual(response.read1.call_count, 1)
            response.code = 503
            serve()
            self.assertEqual(watch.capture(check)["result"], "HTTP 503")
            serve(stream=True)
            self.assertEqual(watch.probe(check), "HTTP 503")
            self.assertEqual(response.read1.call_count, 0)
        with self.assertRaisesRegex(ValueError, "regular expression"):
            watch.validate_check(dict(c, match=dict(mode="regex", patterns=["("])))

    def test_bindings(self):
        out = management.compose_override(dict(ipv4="127.0.0.1", ipv6="::1", http=8080, https=4443))
        self.assertIn("[::1]:4443:443", out)
        self.assertIn('PORTWATCH_BIND_IPV6: "::1"', out)
        for bad in (dict(ipv6='::1%x"\n    privileged: true #'), dict(ipv6="fe80::1%eth0"), dict(ipv4=5), dict(ipv6=5)):
            with self.assertRaises(ValueError):
                management.compose_override(dict(dict(ipv4="127.0.0.1", ipv6="::1", http=8080, https=4443), **bad))
        self.assertNotIn("[", management.compose_override(dict(ipv4="127.0.0.1", ipv6="", http=8080, https=4443)))
