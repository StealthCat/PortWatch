import tempfile
import unittest
from pathlib import Path

from tls_settings import DEFAULT, Settings


class TlsSettingsTests(unittest.TestCase):
    def test_update_restart_and_disable(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(folder, "secret", 8443)
            self.assertFalse(settings.authorized(""))
            self.assertTrue(settings.authorized("Bearer secret"))
            config = dict(DEFAULT, enabled=True, hostname="watch.example.net",
                          directory="https://ca.example.net:9443/acme/directory")
            settings.save(config)
            rendered = Path(folder, "Caddyfile").read_text()
            self.assertIn("dir " + config["directory"], rendered)
            self.assertIn("https://watch.example.net:8443{uri}", rendered)
            self.assertEqual(Settings(folder, "secret").read(), config)
            for field, value in [("hostname", "x.example\n:1234"), ("root", "bad pem"),
                                 ("directory", "https://ca.example/{env.SECRET}")]:
                with self.assertRaises(ValueError):
                    settings.save(dict(config, **{field: value}))
                self.assertEqual(settings.read(), config)
            settings.save(DEFAULT)
            self.assertFalse(settings.read()["enabled"])
            self.assertFalse(Settings(folder, "").authorized("Bearer "))
