import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError

from integrations import Integrations
from management import Preferences
from tls_settings import DEFAULT, Settings
from watch import client, cycle, sample, validate_check, with_check_ca


class ControllerCATests(unittest.TestCase):
    def test_invalid_upload_and_missing_acme_leave_saved_settings_intact(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefs = Preferences(Path(tmp)/"prefs")
            cfg = dict(dry_run=True, api_base="", device=[])
            payload = dict(section="controller", revision=0, config=dict(dry_run=True, api_base=""))
            for trust in [{"source":"upload"}, {"source":"upload","pem":"invalid"},
                          {"source":"upload","pem":"-----BEGIN PRIVATE KEY-----"},
                          {"source":"acme"}, {"source":"system","pem":"unexpected"}]:
                with self.subTest(trust=trust), self.assertRaises(ValueError):
                    prefs.save(dict(payload, controller_ca=trust), cfg)
                self.assertFalse(prefs.path.exists())

    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL CLI required")
    def test_private_controller_tls(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            def openssl(*args):
                subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)
            openssl("req","-x509","-newkey","rsa:2048","-nodes","-days","2","-subj","/CN=Test CA",
                    "-addext","basicConstraints=critical,CA:TRUE","-addext","keyUsage=critical,keyCertSign,cRLSign",
                    "-keyout","ca.key","-out","ca.pem")
            openssl("req","-new","-newkey","rsa:2048","-nodes","-subj","/CN=localhost",
                    "-keyout","server.key","-out","server.csr")
            (folder/"ext").write_text("subjectAltName=DNS:localhost\nbasicConstraints=critical,CA:FALSE\n"
                                      "keyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
                                      "authorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n")
            openssl("x509","-req","-in","server.csr","-CA","ca.pem","-CAkey","ca.key","-CAcreateserial",
                    "-days","2","-extfile","ext","-out","server.pem")
            visits = []
            class Controller(BaseHTTPRequestHandler):
                def do_GET(self):
                    visits.append((self.command, self.path))
                    self.send_response(200)
                    self.end_headers()
                    rows = [{"id":"home","internalReference":"default"}] if "/sites?" in self.path else []
                    self.wfile.write(json.dumps({"data": rows}).encode())
                def do_HEAD(self):
                    visits.append((self.command, self.path))
                    self.send_response(200)
                    self.send_header("X-Probe", "ready")
                    self.end_headers()
                def do_POST(self):
                    visits.append((self.command, self.path))
                    self.send_response(204)
                    self.end_headers()
                def log_message(self, *args):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1",0), Controller)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(folder/"server.pem", folder/"server.key")
            server.socket = context.wrap_socket(server.socket, server_side=True)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            origin = f"https://localhost:{server.server_port}"
            cfg = dict(dry_run=True, api_base=origin, device=[])
            ca = (folder/"ca.pem").read_text()
            tls = Settings(folder)
            tls.save(dict(DEFAULT, root=ca))
            prefs = Preferences(folder/"prefs")
            # Exercise the same bounded subprocess used by both scheduled and draft checks.
            web = dict(type="http", url=origin+"/health", status=200, timeout_seconds=3)
            sources = {"acme": lambda: tls.read()["root"], "unifi": lambda: ca}
            for source in ("acme", "unifi", "unverified"):
                for method, pattern in [("GET", "data"), ("HEAD", "X-Probe: ready")]:
                    check = dict(web, method=method, tls_trust=source, include_headers=True,
                                 match={"mode":"all", "patterns":[pattern, "200 OK"]})
                    validate_check(check)
                    prepared = with_check_ca(check, sources)
                    self.assertEqual(sample(prepared), "ok")
                    grabbed = json.loads(sample(prepared, grab=True))
                    self.assertEqual(grabbed["result"], "ok")
                    self.assertIn(pattern, grabbed["text"])
                    self.assertIn((method,"/health"), visits)
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                validate_check(dict(web, url="http://localhost/", tls_trust="unverified"))
            unknown = json.loads(sample(web, grab=True))
            self.assertIn("error", unknown)
            self.assertNotEqual(sample(web), "ok")
            wrong_name = dict(web,url=web["url"].replace("localhost","127.0.0.1"),tls_trust="unifi")
            self.assertIn("IP address", sample(with_check_ca(wrong_name, sources)))
            self.assertEqual(sample(dict(wrong_name, tls_trust="unverified")), "ok")
            self.assertNotEqual(sample(web), "ok")
            self.assertIn("No saved",sample(with_check_ca(dict(web, tls_trust="acme"), {})))
            for source in ("acme", "upload"):
                trust = {"source":source}
                if source == "upload":
                    trust["pem"] = ca
                payload = dict(section="controller", config=dict(dry_run=True, api_base=origin),
                               revision=prefs.public(cfg)["revision"], controller_ca=trust)
                prefs.save(payload, cfg, acme_root=tls.read()["root"])
                prefs = Preferences(folder/"prefs")
                service = Integrations(folder/"db", origin, "fixture-key", prefs.controller_ca_reader(tls.read))
                visits.clear()
                service.heartbeat()
                self.assertEqual(service.health["state"], "Up")
                service.inventory.poll()
                self.assertEqual(service.inventory.snapshot["status"], "Updated")
                self.assertTrue(any("/stat/sta" in path for _, path in visits))
                self.assertTrue(any("/stat/device" in path for _, path in visits))
                self.assertEqual(cycle(origin+"/mock-action", "fixture-key", service.controller_client), 204)
                self.assertIn(("POST","/mock-action"), visits)
                with self.assertRaises(URLError):
                    service.controller_client().open(origin.replace("localhost","127.0.0.1"), timeout=2)
                with self.assertRaises(URLError):
                    client().open(origin, timeout=2)
                if source == "acme":
                    tls.save(DEFAULT)
                    service.heartbeat()
                    self.assertEqual(service.health["state"], "Down")
