"""Persist PortWatch TLS settings and atomically publish a Caddy configuration."""
import hashlib
import hmac
import json
import os
import re
import ssl
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CA = "https://acme-v02.api.letsencrypt.org/directory"
DEFAULT = dict(enabled=False, hostname="", directory=DEFAULT_CA, root="")
HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
CERT = re.compile(r"(?:-----BEGIN CERTIFICATE-----\s+[a-zA-Z0-9+/=\s]+-----END CERTIFICATE-----\s*)+")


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
    pem = data["root"].strip()
    if pem:
        if not CERT.fullmatch(pem):
            raise ValueError("Expected PEM certificates only")
        try:
            ssl.create_default_context(cadata=pem)
        except ssl.SSLError as exc:
            raise ValueError("Invalid CA certificate") from exc
    return dict(enabled=data["enabled"], hostname=host, directory=ca, root=pem)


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
    def __init__(self, folder, token, https_port=443):
        self.folder = Path(folder)
        self.file = self.folder / "Caddyfile"
        self.token = token.encode()
        self.lock = threading.Lock()
        self.https_port = int(https_port)
        if not 1 <= self.https_port <= 65535:
            raise ValueError("Invalid HTTPS port")
        if self.file.exists():
            self.save(self.read())  # Regenerate redirects after a port change.
        else:
            self.save(DEFAULT)

    def authorized(self, header):
        return bool(self.token) and hmac.compare_digest(header.encode(), b"Bearer " + self.token)

    def read(self):
        with self.file.open(encoding="utf-8") as file:
            return json.loads(file.readline().removeprefix("# "))

    def save(self, data):
        settings = validate(data)
        with self.lock:
            config = "# " + json.dumps(settings) + "\n"
            upstream = "reverse_proxy portwatch:8080"
            if not settings["enabled"]:
                config += ":80 {\n  " + upstream + "\n}\n"
            else:
                host = settings["hostname"]
                dest = host if self.https_port == 443 else f"{host}:{self.https_port}"
                config += f"http://{host} {{\n  redir https://{dest}{{uri}} permanent\n}}\n"
                config += f"http://localhost, http://127.0.0.1, http://[::1] {{\n  {upstream}\n}}\n"
                config += f"https://{host} {{\n  tls {{\n    issuer acme {{\n      dir {settings['directory']}\n"
                if settings["root"]:
                    digest = hashlib.sha256(settings["root"].encode()).hexdigest()
                    cert = self.folder / f"ca-{digest}.pem"
                    atomic_write(cert, settings["root"] + "\n")
                    config += f"      trusted_roots /managed/{cert.name}\n"
                config += f"    }}\n  }}\n  {upstream}\n}}\n"
            atomic_write(self.file, config)
