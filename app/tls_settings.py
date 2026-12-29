"""Persist PortWatch TLS settings and atomically publish a Caddy configuration."""
import socket
import subprocess
import time
import hashlib
import json
import logging
import os
import re
from functools import lru_cache
import ssl
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CA = "https://acme-v02.api.letsencrypt.org/directory"
DEFAULT = dict(enabled=False, hostname="", directory=DEFAULT_CA, root="")
HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
CERT_BEGIN = "-----BEGIN CERTIFICATE-----"
CERT_END = "-----END CERTIFICATE-----"


def validate(data):
    if not isinstance(data, dict) or set(data) != set(DEFAULT) or type(data["enabled"]) is not bool:
        raise ValueError("Invalid TLS settings")
    if any(not isinstance(data[k], str) for k in ("hostname", "directory", "root")):
        raise ValueError("Expected text fields")
    host = data["hostname"].strip().lower()
    if (host or data["enabled"]) and not HOST.fullmatch(host):
        raise ValueError("Enter a fully qualified DNS hostname")
    ca = data["directory"].strip() or DEFAULT_CA
    # Only emit a single literal token into the Caddyfile.
    if not re.fullmatch(r"https://[A-Za-z0-9.:/_%?=&+~\[\]-]+", ca):
        raise ValueError("Enter an HTTPS ACME directory URL")
    parts = urlsplit(ca)
    if not parts.hostname or parts.port == 0:
        raise ValueError("Invalid ACME server address")
    pem = validate_ca_pem(data["root"])
    return dict(enabled=data["enabled"], hostname=host, directory=ca, root=pem)


def certificate_blocks(pem):
    """Split a certificate-only bundle in one pass. OpenSSL validates the contents."""
    parts = pem.split(CERT_END)
    if parts.pop().strip():
        return []
    blocks = []
    for part in parts:
        block = part.strip()
        if not block.startswith(CERT_BEGIN):
            return []
        body = block[len(CERT_BEGIN):]
        if not body[:1].isspace() or not re.fullmatch(r"[A-Za-z0-9+/][A-Za-z0-9+/=\s]*", body.strip(), re.ASCII):
            return []
        blocks.append(block + "\n" + CERT_END)
    return blocks


def validate_ca_pem(value):
    if not isinstance(value, str):
        raise ValueError("Expected a PEM certificate")
    pem = value.strip()
    if pem:
        blocks = certificate_blocks(pem)
        if not blocks:
            raise ValueError("Expected PEM certificates only")
        for block in blocks:
            try:
                ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=block)
            except (ssl.SSLError, ValueError) as exc:
                raise ValueError("Invalid CA certificate") from exc
    return pem


def atomic_write(path, text, mode=0o644):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        staged = Path(tmp.name)
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        staged.chmod(mode)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


class Settings:
    def __init__(self, folder, https_port=443):
        self.folder = Path(folder)
        self.file = self.folder / "Caddyfile"
        self.lock = threading.Lock()
        self.https_port = int(https_port)
        if not 1 <= self.https_port <= 65535:
            raise ValueError("Invalid HTTPS port")
        self.ready = False
        self.expires = None
        if self.file.exists():
            self.render(self.read(),False)
        else:
            self.save(DEFAULT)

    def read(self):
        with self.file.open(encoding="utf-8") as file:
            return json.loads(file.readline().removeprefix("# "))

    def public(self):
        settings = self.read()
        return dict(settings, ready=self.ready, mode=settings.get("mode","acme"))

    def save(self, data):
        data = dict(data)
        mode = data.pop("mode", "acme")
        chain = data.pop("certificate", "")
        key = data.pop("private_key", "")
        if mode not in ("acme","uploaded"):
            raise ValueError("Unknown certificate source")
        settings = validate(data)
        with self.lock:
            old = self.read() if self.file.exists() else {}
            if mode == "uploaded":
                if not settings["enabled"]:
                    raise ValueError("Enable HTTPS to use a certificate")
                if chain or key:
                    if not isinstance(chain,str) or not isinstance(key,str) or not certificate_blocks(chain):
                        raise ValueError("Select a PEM certificate chain and its private key")
                    with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
                        pem, secret = Path(tmp)/"chain.pem", Path(tmp)/"key.pem"
                        pem.write_text(chain, encoding="ascii")
                        secret.write_text(key, encoding="ascii")
                        try:
                            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(pem,secret,password=lambda: "")
                        except (ssl.SSLError, OSError) as exc:
                            raise ValueError("The unencrypted private key must match the certificate") from exc
                        if not valid_leaf(chain,settings["hostname"],self.folder):
                            raise ValueError("Certificate must be valid now and cover the dashboard hostname")
                        ident = hashlib.sha256(chain.encode()).hexdigest()
                        atomic_write(self.folder / (ident+".key"), key, mode=0o600)
                        atomic_write(self.folder / (ident+".pem"), chain)
                else:
                    ident = old.get("uploaded")
                    if not ident or not valid_leaf((self.folder/(ident+".pem")).read_text(),settings["hostname"],self.folder):
                        raise ValueError("Select a valid certificate and matching key")
                settings.update(mode=mode,uploaded=ident)
            self.render(settings,False)
            self.ready = False
            self.expires = None
            self.prune(settings)

    def prune(self, settings):
        """Delete uploaded keys, chains and CA roots the saved settings no longer use."""
        keep = set()
        if settings.get("mode") == "uploaded":
            keep |= {settings["uploaded"]+".key", settings["uploaded"]+".pem"}
        if settings["root"]:
            keep.add("ca-"+hashlib.sha256(settings["root"].encode()).hexdigest()+".pem")
        for path in self.folder.iterdir():
            if re.fullmatch(r"(?:[0-9a-f]{64}\.(?:key|pem)|ca-[0-9a-f]{64}\.pem)", path.name) and path.name not in keep:
                path.unlink(missing_ok=True)

    def render(self, settings, ready):
        config = "# " + json.dumps(settings) + "\n{\n  auto_https disable_redirects\n}\n"
        upstream = "reverse_proxy portwatch:8080"
        if ready:
            host = settings["hostname"]
            dest = host if self.https_port == 443 else f"{host}:{self.https_port}"
            config += f"http://localhost, http://127.0.0.1, http://[::1] {{\n  {upstream}\n}}\n"
            config += f":80 {{\n  redir https://{dest}{{uri}} 307\n}}\n"
        else:
            config += f":80 {{\n  {upstream}\n}}\n"
        if settings["enabled"]:
            host = settings["hostname"]
            config += f"https://{host} {{\n"
            if settings.get("mode") == "uploaded":
                ident = settings["uploaded"]
                config += f"  tls /managed/{ident}.pem /managed/{ident}.key\n"
            else:
                config += f"  tls {{\n    issuer acme {{\n      dir {settings['directory']}\n"
                if settings["root"]:
                    digest = hashlib.sha256(settings["root"].encode()).hexdigest()
                    cert = self.folder / f"ca-{digest}.pem"
                    atomic_write(cert, settings["root"] + "\n")
                    config += f"      trusted_roots /managed/{cert.name}\n"
                config += "    }\n  }\n"
            config += f"  {upstream}\n}}\n"
        atomic_write(self.file, config)

    def check(self):
        settings = self.read()
        if not settings["enabled"]:
            return
        host = settings["hostname"]
        try:
            # Probe the local Caddy container. Private issuers need not be in the OS trust store.
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            with socket.create_connection(("caddy",443),timeout=3) as conn:
                with context.wrap_socket(conn,server_hostname=host) as tls:
                    leaf = ssl.DER_cert_to_PEM_cert(tls.getpeercert(binary_form=True))
            ready = valid_leaf(leaf,host,self.folder)
            if ready and settings.get("uploaded"):
                chain = (self.folder/(settings["uploaded"]+".pem")).read_text()
                ready = cert_der(leaf) == cert_der(chain)
        except (OSError, ValueError, subprocess.SubprocessError):
            ready = False
        with self.lock:
            if settings != self.read():
                return
            self.expires = certificate_expiry(leaf) if ready else None
            if self.ready != ready:
                self.render(settings,ready)
                self.ready = ready

    def watch(self):
        def monitor():
            while True:
                try:
                    self.check()
                except Exception:
                    # Keep watching: a later pass can still switch the redirect.
                    logging.exception("HTTPS readiness check failed")
                time.sleep(5)
        threading.Thread(target=monitor,daemon=True).start()


@lru_cache(maxsize=2)
def certificate_expiry(leaf):
    # Only inspect the served public leaf. Display metadata never gates HTTPS.
    try:
        result = subprocess.run(["openssl", "x509", "-noout", "-enddate"],
                                input=leaf, text=True, capture_output=True, timeout=3, check=True)
        return ssl.cert_time_to_seconds(result.stdout.strip().removeprefix("notAfter="))
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


def cert_der(chain):
    first = chain.split(CERT_END, 1)[0].strip() + "\n" + CERT_END
    return ssl.PEM_cert_to_DER_cert(first)


def valid_leaf(chain,host,folder):
    # A temporary trust anchor checks dates and DNS identity independently of the issuer.
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        pem = Path(tmp)/"leaf.pem"
        pem.write_text(ssl.DER_cert_to_PEM_cert(cert_der(chain)))
        result = subprocess.run(["openssl","verify","-partial_chain","-trusted",str(pem),
                                 "-verify_hostname",host,str(pem)],capture_output=True,timeout=5)
        return result.returncode == 0
