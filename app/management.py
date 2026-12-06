"""Authenticated monitoring preferences, persisted outside the source checkout."""
import hashlib
import ipaddress
import json
import os
import threading

from tls_settings import atomic_write, validate_ca_pem


class Conflict(ValueError):
    pass


class Preferences:
    def __init__(self, path):
        self.path = path
        self.data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        # Upgrade only the exact, unedited sample shipped before 1.3.
        modified = self.data.pop("admin", None) is not None
        cfg = self.data.get("config", {})
        devices = cfg.get("device", [])
        sample_hash = "ee6fdd572b085bd8f2344f9f5e1a76444c1f3f9754f2d85abc24a95ebef441d6"
        kept = [d for d in devices if hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest() != sample_hash]
        if len(kept) != len(devices):
            cfg["device"] = kept
            modified = True
        if modified:
            atomic_write(path, json.dumps(self.data), mode=0o600)
        self.lock = threading.Lock()
        self.grabs = threading.BoundedSemaphore(2)

    def secret(self, name, env):
        return self.data.get(name, os.getenv(env, ""))

    def controller_ca_reader(self, read_tls):
        trust = self.data.get("controller_ca", {})
        if trust.get("source") == "acme":
            return lambda: read_tls()["root"]
        return lambda: trust.get("pem", "")

    def public(self, cfg):
        return dict(config=cfg, revision=self.data.get("revision", 0),
                    controller_ca_source=self.data.get("controller_ca", {}).get("source", "system"),
                    has_key=bool(self.secret("key", "UNIFI_API_KEY")),
                    network=dict(ipv4=os.getenv("PORTWATCH_BIND_IPV4", "127.0.0.1"),
                                 ipv6=os.getenv("PORTWATCH_BIND_IPV6", "::1"),
                                 http=int(os.getenv("PORTWATCH_PORT", "8080")),
                                 https=int(os.getenv("PORTWATCH_HTTPS_PORT", "443"))))

    def save(self, payload, current, acme_root=""):
        from watch import validate
        with self.lock:
            if payload.get("revision") != self.data.get("revision", 0):
                raise Conflict("Settings changed. Reload settings before saving.")
            section = payload.get("section")
            if section is None:
                cfg = validate(payload.get("config"))
            else:
                allowed = {"controller": {"api_base", "dry_run"}, "endpoints": {"device"},
                           "endpoint": {"original_name", "device"}}
                changes = payload.get("config")
                if section not in allowed or not isinstance(changes, dict) or changes.keys() != allowed[section]:
                    raise ValueError("Invalid settings section")
                if section != "controller" and "key" in payload:
                    raise ValueError("Only controller settings can change the API key")
                latest = self.data.get("config", current)
                if section == "endpoint":
                    original, device = changes["original_name"], changes["device"]
                    devices = list(latest["device"])
                    if device is not None and not isinstance(device, dict):
                        raise ValueError("Expected an endpoint")
                    if original is None:
                        if device is None:
                            raise ValueError("Choose an endpoint to save")
                        devices.append(device)
                    else:
                        index = next((i for i, d in enumerate(devices) if d["name"] == original), None)
                        if index is None:
                            raise Conflict("The saved endpoint has changed. Reload settings.")
                        if device is None:
                            devices.pop(index)
                        else:
                            devices[index] = device
                    changes = {"device": devices}
                cfg = validate({**latest, **changes})
            updated = dict(self.data, config=cfg, revision=self.data.get("revision", 0) + 1)
            updated.pop("admin", None)
            if "controller_ca" in payload:
                trust = payload["controller_ca"]
                if section != "controller" or not isinstance(trust, dict):
                    raise ValueError("Change the CA in controller settings")
                source = trust.get("source")
                if source not in ("system", "acme", "upload") or set(trust) - {"source", "pem"}:
                    raise ValueError("Unknown controller CA setting")
                if source != "upload" and "pem" in trust:
                    raise ValueError("Choose Upload PEM to provide a certificate")
                if source == "acme" and not acme_root:
                    raise ValueError("Save an ACME root CA under Certificates first")
                stored = {"source": source}
                if source == "upload":
                    pem = trust.get("pem", self.data.get("controller_ca", {}).get("pem", ""))
                    if not isinstance(pem, str) or not pem.strip() or len(pem) > 250000:
                        raise ValueError("Choose a CA certificate PEM up to 250 KB")
                    stored["pem"] = validate_ca_pem(pem)
                updated["controller_ca"] = stored
            for field in ("key",):
                if field in payload:
                    value = payload[field]
                    if not isinstance(value, str) or any(not 33 <= ord(ch) <= 126 for ch in value):
                        raise ValueError("Credentials must use printable characters without spaces")
                    updated[field] = value
            key = updated.get("key", os.getenv("UNIFI_API_KEY", ""))
            if not cfg["dry_run"] and not key:
                raise ValueError("Live monitoring requires a UniFi API key")
            atomic_write(self.path, json.dumps(updated), mode=0o600)
            self.data = updated


def compose_override(values):
    if not isinstance(values["ipv4"], str) or not isinstance(values["ipv6"], str) or "%" in values["ipv6"]:
        raise ValueError("Enter plain IPv4 and IPv6 addresses without a zone")
    address4 = str(ipaddress.IPv4Address(values["ipv4"]))
    address6 = str(ipaddress.IPv6Address(values["ipv6"])) if values["ipv6"] else ""
    addresses = [address4]
    if address6:
        addresses.append(f"[{address6}]")
    ports = [values["http"], values["https"]]
    if any(type(p) is not int or not 1 <= p <= 65535 for p in ports) or ports[0] == ports[1]:
        raise ValueError("Choose two different ports from 1 to 65535")
    lines = ["services:", "  caddy:", "    ports: !override"]
    for address in addresses:
        for external, internal in zip(ports, (80, 443)):
            lines.append(f'      - "{address}:{external}:{internal}"')
    lines += ["  portwatch:", "    environment:"]
    for key, value in zip(("BIND_IPV4", "BIND_IPV6", "PORT", "HTTPS_PORT"),
                          (address4, address6, *ports)):
        lines.append(f'      PORTWATCH_{key}: "{value}"')
    return "\n".join(lines) + "\n"
