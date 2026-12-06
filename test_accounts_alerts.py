import json
import tempfile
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
