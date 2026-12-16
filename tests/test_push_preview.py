"""Test messages must never depend on live Pushover credentials or delivery."""
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from integrations import Integrations
from watch import fingerprint


class NotificationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = Integrations(Path(temp.name) / "test.sqlite", "", "")
        client = patch("integrations.client")
        self.open = client.start().return_value.open
        self.addCleanup(client.stop)
        self.read = self.open.return_value.__enter__.return_value.read
        self.read.return_value = b'{"status":1}'

    def test_draft_and_saved_credentials(self):
        with self.assertRaises(ValueError):
            self.service.test_push({})
        self.open.assert_not_called()
        self.service.save(dict(enabled=False, token="original", user="recipient", grace=30))
        self.service.test_push(dict(token="temporary", user=""))
        body = parse_qs(self.open.call_args.args[0].data.decode())
        self.assertEqual(body["token"], ["temporary"])
        self.assertEqual(body["user"], ["recipient"])
        self.service.test_push({})
        self.assertEqual(parse_qs(self.open.call_args.args[0].data.decode())["token"], ["original"])
        self.assertFalse(self.service.settings()["enabled"])

    def test_rejections_do_not_affect_alerts(self):
        self.service.save(dict(enabled=True, token="original", user="recipient", grace=30))
        self.service.observe("test", "Example", False, False)
        with closing(self.service.db()) as db:
            before = db.execute("SELECT * FROM push_queue").fetchall()
            self.assertTrue(before)
            for error in [HTTPError("https://example.test", 400, "private", {}, None),
                          HTTPError("https://example.test", 429, "private", {}, None),
                          TimeoutError("private")]:
                self.open.side_effect = error
                with self.assertRaises(ValueError) as caught:
                    self.service.test_push({})
                self.assertNotIn("private", str(caught.exception))
            self.open.side_effect = None
            self.read.return_value = b'{"status":0}'
            with self.assertRaises(ValueError):
                self.service.test_push({})
            self.assertEqual(self.open.call_count, 4)
            self.assertEqual(before, db.execute("SELECT * FROM push_queue").fetchall())
            self.assertEqual(self.service.push_error, "")

    def test_icon_is_cosmetic(self):
        self.assertEqual(fingerprint({"name": "Lab"}), fingerprint({"name": "Lab", "icon": "radio"}))
