"""Read-only snapshots for the local dashboard."""
import html
import database_checks
import json
import logging
import os
from tls_settings import Settings
import sys
from management import Conflict, compose_override
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
# The image copies VERSION beside the modules; in a checkout it sits one level up.
VERSION = next(p for p in (ROOT / "VERSION", ROOT.parent / "VERSION") if p.is_file()).read_text().strip()


class Dashboard:
    def __init__(self, cfg, resume=None):
        from watch import fingerprint, resolve_check
        self.timers = {}        # name -> (failed, healthy) monotonic marks, written by each monitor
        self.fingerprints = {}
        self.actions = threading.Lock()
        self.retired = False
        self.shutdown = threading.Event()
        self.lock = threading.Lock()
        self.dry_run = cfg["dry_run"]
        self.devices = {}
        for device in cfg["device"]:
            checks = []
            for c in device["check"]:
                c = resolve_check(c, device.get("host"))
                if c["type"] == "http":
                    url = urlsplit(c["url"])
                    protocol = url.scheme.upper()
                    name = f"{protocol} {url.path or '/'}"
                    label = f"{protocol} {url.port or (443 if url.scheme == 'https' else 80)}"
                    expected = str(c["status"])
                    if c.get("method") == "HEAD":
                        name += " (HEAD)"
                    if c.get("tls_trust") == "unverified":
                        expected += " · TLS verification off"
                elif c["type"] == "dns":
                    name = f"DNS {c['record']} {c['name']}"
                    label = f"DNS {c['record']}"
                    expected = "Answered"
                elif c["type"] == "ntp":
                    name = f"NTP :{c['port']}"
                    label = "NTP" if c["port"] == 123 else f"NTP {c['port']}"
                    expected = "Time served"
                    if "max_offset_seconds" in c:
                        expected += f" · within {c['max_offset_seconds']:g} s"
                else:
                    service = database_checks.NAMES.get(c.get("wire"), "TCP")
                    name = f"{service} :{c['port']}"
                    label = f"{service} {c['port']}"
                    expected = "Connected" if service == "TCP" else "Protocol handshake"
                if "contains" in c:
                    expected += " + " + c["contains"]
                if "match" in c:
                    rule = c["match"]
                    expected += " + " + rule["mode"] + ": " + " | ".join(rule["patterns"])
                checks.append(dict(type=c["type"], name=name, label=label, expected=expected, result="Pending"))
            self.devices[device["name"]] = dict(name=device["name"], icon=device.get("icon"), site=device["site_id"], switch=device["switch_id"],
                port=device["port"], threshold=device["failure_seconds"], since=None, reserved=False,
                status="Pending", resets_enabled=device.get("enabled", True), checks=checks, events=[])
            mark = self.fingerprints[device["name"]] = fingerprint(device)
            view = (resume or {}).get(mark, {}).get("view")
            if view and view["status"] != "Disabled":
                # Unchanged by the reload: keep its status, countdown and history on screen.
                self.devices[device["name"]].update(status=view["status"], since=view["since"],
                                                    reserved=view["reserved"], events=[tuple(e) for e in view["events"]])
                for check, result in zip(checks, view["results"]):
                    check["result"] = result

    def snapshot(self):
        """Countdowns and history per endpoint definition, for the process a settings reload starts."""
        now, devices = time.monotonic(), {}
        with self.lock:
            for name, mark in self.fingerprints.items():
                failed, healthy = self.timers.get(name, (None, None))
                device = self.devices[name]
                devices[mark] = dict(failed=None if failed is None else now - failed,
                                     healthy=None if healthy is None else now - healthy,
                                     view=dict(status=device["status"], since=device["since"], reserved=device["reserved"],
                                               events=device["events"], results=[c["result"] for c in device["checks"]]))
        return dict(saved_at=time.time(), devices=devices)

    def update(self, name, results, since, reserved, action):
        with self.lock:
            device = self.devices[name]
            messages = []
            for check, result in zip(device["checks"], results):
                if result != check["result"]:
                    messages.append(f"{check['name']} · {result}")
                check["result"] = result
            if action:
                messages.append(action)
            now = time.time()
            events = [(now, msg) for msg in reversed(messages)] + device["events"]
            device.update(checked=now, events=events[:40], since=since, reserved=reserved,
                          status="Healthy" if all(r == "ok" for r in results) else "Failing")

    # Caddy and published Docker ports reach the dashboard over the container network.
    def serve(self, prefs, cfg, address=("0.0.0.0", 8080)):  # nosec B104
        from watch import endpoint_host, resolve_check, save_resume, validate_check, sample, with_check_ca
        dashboard = self
        page = (STATIC / "dashboard.html").read_bytes()

        settings_page = (STATIC / "tls.html").read_bytes()
        settings = Settings(os.getenv("PORTWATCH_PROXY_DIR", "/managed"),
                            os.getenv("PORTWATCH_HTTPS_PORT", "443"))

        settings.watch()
        from accounts import Accounts
        from integrations import Integrations
        dbpath = os.getenv("STATE_DB","/state/watch.sqlite")
        users = Accounts(dbpath)
        dashboard.integrations = Integrations(dbpath, cfg["api_base"], prefs.secret("key", "UNIFI_API_KEY"),
                                              prefs.controller_ca_reader(settings.read))
        dashboard.check_cas = {"unifi": dashboard.integrations.read_ca,
                               "acme": lambda: settings.read()["root"]}
        dashboard.integrations.start()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/console.css":
                    css = (STATIC / "console.css").read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type","text/css")
                    self.send_header("Content-Length",str(len(css)))
                    self.end_headers()
                    self.wfile.write(css)
                    return
                role = users.session(self.headers.get("Cookie",""))
                if self.path != "/login" and not role:
                    if self.path.startswith("/api/"):
                        self.send_error(401)
                    else:
                        self.send_response(303)
                        self.send_header("Location","/login")
                        self.end_headers()
                    return
                if self.path not in ("/login","/","/api/status","/icons.js") and role != ("admin",):
                    self.send_error(403)
                    return
                if self.path == "/login":
                    data, content_type = (STATIC / "login.html").read_bytes(), "text/html; charset=utf-8"
                elif self.path == "/icons.js":
                    data, content_type = (STATIC / "icons.js").read_bytes(), "application/javascript"
                elif self.path == "/settings.js":
                    data, content_type = (STATIC / "settings.js").read_bytes(), "application/javascript"
                elif self.path == "/api/settings/summary":
                    network = prefs.public(cfg)["network"]
                    tls = settings.public()
                    self.reply(dict(
                        users=len(users.users()), pushover=dashboard.integrations.settings()["enabled"],
                        families=[name for key, name in (("ipv4", "IPv4"), ("ipv6", "IPv6")) if network[key]],
                        https=tls["enabled"], ready=tls["ready"], expires=settings.expires))
                    return
                elif self.path == "/settings/accounts":
                    data, content_type = (STATIC / "accounts.html").read_bytes(), "text/html; charset=utf-8"
                elif self.path == "/api/users":
                    self.reply(users.users())
                    return
                elif self.path == "/api/pushover":
                    self.reply(dashboard.integrations.settings())
                    return
                elif self.path == "/":
                    data, content_type = page, "text/html; charset=utf-8"
                elif self.path == "/settings":
                    data, content_type = (STATIC / "settings.html").read_bytes(), "text/html; charset=utf-8"
                elif self.path == "/api/inventory":
                    if not self.authorize():
                        return
                    self.reply(dict(dashboard.integrations.inventory.snapshot, health=dashboard.integrations.health))
                    return
                elif self.path == "/api/settings":
                    if not self.authorize():
                        return
                    data, content_type = json.dumps(dict(prefs.public(cfg), has_acme_root=bool(settings.read()["root"]))).encode(), "application/json"
                elif self.path == "/settings/tls":
                    data, content_type = settings_page, "text/html; charset=utf-8"
                elif self.path == "/api/tls":
                    if not self.authorize():
                        return
                    data, content_type = json.dumps(settings.public()).encode(), "application/json"
                elif self.path == "/api/status":
                    with dashboard.lock:
                        data = json.dumps(dict(admin=role==("admin",), unifi=dashboard.integrations.health, version=VERSION, dry_run=dashboard.dry_run,
                            now=time.time(), devices=[dict(d,mapping=dashboard.integrations.inventory.mapping.get((d["site"],d["switch"],d["port"])),location=dashboard.integrations.inventory.locations.get((d["site"],d["switch"],d["port"]))) for d in dashboard.devices.values()])).encode()
                    content_type = "application/json"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authorize(self):
                if users.session(self.headers.get("Cookie","")) != ("admin",):
                    self.refuse(403, "Administrator login required")
                    return False
                return True

            def do_POST(self):
                if self.path not in ("/api/tls", "/api/settings", "/api/grab", "/api/network", "/api/login", "/api/logout", "/api/users", "/api/pushover", "/api/pushover/test", "/api/controller/test"):
                    self.send_error(404)
                    return
                if self.path not in ("/api/login","/api/logout") and not self.authorize():
                    return
                if self.headers.get_content_type() != "application/json":
                    self.send_error(415)
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 1048576:
                        raise ValueError("Invalid request size")
                    payload = json.loads(self.rfile.read(size))
                    if not isinstance(payload, dict):
                        raise ValueError("Expected settings object")
                    if self.path in ("/api/login","/api/logout"):
                        cookie = ""
                        ttl = 0
                        if self.path == "/api/login":
                            cookie = users.login(payload.get("name"),payload.get("password"),self.source())
                            if not cookie:
                                self.refuse(401, "Incorrect login or temporarily rate limited")
                                return
                            ttl = 43200
                        else:
                            users.session(self.headers.get("Cookie",""),logout=True)
                        self.send_response(204)
                        secure = "; Secure" if self.headers.get("X-Forwarded-Proto")=="https" else ""
                        self.send_header("Set-Cookie",f"pw_session={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={ttl}{secure}")
                        self.end_headers()
                        return
                    if self.path == "/api/users":
                        users.change(payload)
                        self.reply(users.users())
                        return
                    if self.path == "/api/pushover/test":
                        dashboard.integrations.test_push(payload)
                        self.reply(dict(accepted=True))
                        return
                    if self.path == "/api/pushover":
                        dashboard.integrations.save(payload)
                        self.reply(dashboard.integrations.settings())
                        return
                    if self.path == "/api/controller/test":
                        if dashboard.retired:
                            raise Conflict("Saved settings are restarting. Try again in a moment.")
                        previous = dashboard.integrations.health
                        dashboard.integrations.request_check()
                        self.reply(previous)
                        return
                    if self.path == "/api/grab":
                        host = payload.pop("endpoint_host", None)
                        if host is not None:
                            host = endpoint_host(host)
                        validate_check(payload, host=host)
                        if not prefs.grabs.acquire(blocking=False):
                            self.refuse(429, "Another test grab is running")
                            return
                        try:
                            result = sample(with_check_ca(resolve_check(payload, host), dashboard.check_cas), grab=True)
                            try:
                                response = json.loads(result)
                            except ValueError:
                                response = dict(error="Check timed out." if result == "timeout" else "The probe could not complete.", result=result, text="", status=None)
                        finally:
                            prefs.grabs.release()
                        self.reply(response)
                        return
                    if self.path == "/api/network":
                        self.reply(dict(override=compose_override(payload)))
                        return
                    if self.path == "/api/settings":
                        with dashboard.actions:
                            if dashboard.retired:
                                raise Conflict("Settings are reloading")
                            prefs.save(payload, cfg, acme_root=settings.read()["root"])
                            dashboard.retired = True
                            try:
                                save_resume(Path(dbpath).with_name("resume.json"), dashboard.snapshot())
                            except OSError:
                                logging.exception("Could not keep countdowns across the settings reload")
                        # Replace the process after replying. Existing incident reservations survive.
                        threading.Timer(0.4, lambda: os.execv(sys.executable, [sys.executable, *sys.argv])).start()
                        if payload.get("section"):
                            self.reply(dict(revision=prefs.data["revision"]))
                            return
                    else:
                        settings.save(payload)
                except Conflict as exc:
                    self.refuse(409, str(exc))
                    return
                except (ValueError, TypeError, KeyError, UnicodeError) as exc:
                    self.refuse(400, str(exc))
                    return
                self.send_response(204)
                self.end_headers()

            def source(self):
                # Caddy replaces X-Forwarded-For with the address it saw; fall back to the direct peer.
                forwarded = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
                return forwarded or self.client_address[0]

            def refuse(self, code, message):
                # The reason phrase must be Latin-1, so the message travels in the UTF-8 body only.
                body = f"<!doctype html><meta charset=\"utf-8\"><title>Error</title><p>{html.escape(message)}</p>".encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def reply(self, value):
                body = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(address, Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server
