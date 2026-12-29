import tempfile
import unittest
from pathlib import Path

from tls_settings import DEFAULT, Settings


class TlsSettingsTests(unittest.TestCase):
    def test_malformed_chains_leave_saved_settings_intact(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(folder)
            original = settings.read()
            config = dict(DEFAULT, enabled=True, hostname="watch.example.net")
            header = "-----BEGIN CERTIFICATE-----"
            footer = "-----END CERTIFICATE-----"
            for chain in (header + "\t" * 65536 + footer,
                          header + "\nA" + " " * 65536,
                          header + "\nAA==\n" + footer + "\n" + header + "\n!\n" + footer,
                          header + "\nAA==\n" + footer + "\n-----BEGIN PRIVATE KEY-----"):
                with self.assertRaisesRegex(ValueError, "Expected PEM certificates only"):
                    settings.save(dict(config, root=chain))
                with self.assertRaisesRegex(ValueError, "Select a PEM certificate chain"):
                    settings.save(dict(config, mode="uploaded", certificate=chain, private_key="invalid"))
                self.assertEqual(settings.read(), original)

    def test_update_restart_and_disable(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings(folder, 8443)
            config = dict(DEFAULT, enabled=True, hostname="watch.example.net",
                          directory="https://ca.example.net:9443/acme/directory")
            settings.save(config)
            rendered = Path(folder, "Caddyfile").read_text()
            self.assertIn("dir " + config["directory"], rendered)
            self.assertNotIn("redir https://", rendered)
            settings.render(config,True)
            self.assertIn("https://watch.example.net:8443{uri}",settings.file.read_text())
            self.assertEqual(Settings(folder).read(), config)
            for field, value in [("hostname", "x.example\n:1234"), ("root", "bad pem"),
                                 ("directory", "https://ca.example/{env.SECRET}")]:
                with self.assertRaises(ValueError):
                    settings.save(dict(config, **{field: value}))
                self.assertEqual(settings.read(), config)
            settings.save(DEFAULT)
            self.assertFalse(settings.read()["enabled"])
