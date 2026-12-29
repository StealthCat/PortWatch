import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tls_settings import DEFAULT, Settings, validate_ca_pem


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL CLI required")
class CertificateTests(unittest.TestCase):
    def test_upload_rotation_and_pending_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cert = folder/"source.crt"
            key = folder/"source.key"
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","2",
                            "-subj","/CN=watch.example.test","-addext","subjectAltName=DNS:watch.example.test",
                            "-keyout",str(key),"-out",str(cert)],check=True,capture_output=True)
            s = Settings(folder)
            bundle = cert.read_text() + "\n" + cert.read_text()
            self.assertEqual(validate_ca_pem(bundle), bundle.strip())
            data = dict(DEFAULT,enabled=True,hostname="watch.example.test",mode="uploaded",
                        certificate=cert.read_text(),private_key=key.read_text())
            s.save(data)
            original = s.file.read_text()
            self.assertIn("tls /managed/", original)
            self.assertNotIn("PRIVATE KEY",original)
            self.assertNotIn("redir https://",original)
            if os.name=="posix":
                self.assertEqual((folder/(s.read()["uploaded"]+".key")).stat().st_mode & 0o777,0o600)
            for edits in [dict(hostname="other.example.test"),dict(private_key="not a key")]:
                with self.assertRaises(ValueError):
                    s.save(dict(data,**edits))
                self.assertEqual(s.file.read_text(),original)
            self.assertEqual(Settings(folder).read(),s.read())
            first = s.read()["uploaded"]
            # Rotating the certificate removes the superseded key and chain.
            subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","2",
                            "-subj","/CN=watch.example.test","-addext","subjectAltName=DNS:watch.example.test",
                            "-keyout",str(key),"-out",str(cert)],check=True,capture_output=True)
            s.save(dict(data,certificate=cert.read_text(),private_key=key.read_text()))
            second = s.read()["uploaded"]
            self.assertNotEqual(first, second)
            self.assertEqual(sorted(p.name for p in folder.glob("*.key")), sorted([second+".key", "source.key"]))
            self.assertFalse((folder/(first+".pem")).exists())
            s.save(dict(DEFAULT,enabled=True,hostname="watch.example.test"))
            # Leaving uploaded mode removes the stored key as well.
            self.assertEqual([p.name for p in folder.glob("*.key")], ["source.key"])
            self.assertTrue(cert.exists())
            with patch("tls_settings.socket.create_connection",side_effect=OSError):
                s.check()
            self.assertFalse(s.public()["ready"])
