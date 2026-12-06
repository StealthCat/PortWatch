"""Read-only snapshots for the local dashboard."""
import json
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
VERSION = (ROOT / "VERSION").read_text().strip()


class Dashboard:
    def __init__(self, cfg):
        self.actions = threading.Lock()
        self.retired = False
        self.shutdown = threading.Event()
        self.lock = threading.Lock()
        self.dry_run = cfg["dry_run"]
        self.devices = {}
        for device in cfg["device"]:
            checks = []
            for c in device["check"]:
                if c["type"] == "http":
                    name = "HTTP " + (urlsplit(c["url"]).path or "/")
                    expected = str(c["status"])
                else:
                    name = f"TCP :{c['port']}"
                    expected = "Connected"
                if "contains" in c:
                    expected += " + " + c["contains"]
                if "match" in c:
                    rule = c["match"]
                    expected += " + " + rule["mode"] + ": " + " | ".join(rule["patterns"])
                checks.append(dict(name=name, expected=expected, result="Pending"))
            self.devices[device["name"]] = dict(name=device["name"], switch=device["switch_id"],
                port=device["port"], threshold=device["failure_seconds"], since=None, reserved=False,
                status="Pending", checks=checks, events=[])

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
            device.update(events=events[:40], since=since, reserved=reserved,
                          status="Healthy" if all(r == "ok" for r in results) else "Failing")

    def serve(self, prefs, cfg):
        from watch import validate_check, sample
        dashboard = self
        page = (ROOT / "dashboard.html").read_bytes()

        settings_page = (ROOT / "tls.html").read_bytes()
        settings = Settings(os.getenv("PORTWATCH_PROXY_DIR", "/managed"),
                            prefs.secret("admin", "PORTWATCH_ADMIN_TOKEN"), os.getenv("PORTWATCH_HTTPS_PORT", "443"))

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/":
                    data, content_type = page, "text/html; charset=utf-8"
                elif self.path == "/settings":
                    data, content_type = (ROOT / "settings.html").read_bytes(), "text/html; charset=utf-8"
                elif self.path == "/api/settings":
                    if not self.authorize():
                        return
                    data, content_type = json.dumps(prefs.public(cfg)).encode(), "application/json"
                elif self.path == "/settings/tls":
                    data, content_type = settings_page, "text/html; charset=utf-8"
                elif self.path == "/api/tls":
                    if not self.authorize():
                        return
                    data, content_type = json.dumps(settings.read()).encode(), "application/json"
                elif self.path == "/api/status":
                    with dashboard.lock:
                        data = json.dumps(dict(version=VERSION, dry_run=dashboard.dry_run,
                            now=time.time(), devices=list(dashboard.devices.values()))).encode()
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
                if not settings.authorized(self.headers.get("Authorization", "")):
                    self.send_error(403, "Set PORTWATCH_ADMIN_TOKEN and enter its value to manage TLS")
                    return False
                return True

            def do_POST(self):
                if self.path not in ("/api/tls", "/api/settings", "/api/grab", "/api/network"):
                    self.send_error(404)
                    return
                if not self.authorize():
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
                    if self.path == "/api/grab":
                        validate_check(payload)
                        if not prefs.grabs.acquire(blocking=False):
                            self.send_error(429, "Another test grab is running")
                            return
                        try:
                            result = sample(payload, grab=True)
                            try:
                                response = json.loads(result)
                            except ValueError:
                                response = dict(result=result, text="", status=None)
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
                            prefs.save(payload, cfg)
                            dashboard.retired = True
                        # Replace the process after replying. Existing incident reservations survive.
                        threading.Timer(0.4, lambda: os.execv(sys.executable, [sys.executable, *sys.argv])).start()
                    else:
                        settings.save(payload)
                except Conflict as exc:
                    self.send_error(409, str(exc))
                    return
                except (ValueError, TypeError, KeyError, UnicodeError) as exc:
                    self.send_error(400, str(exc))
                    return
                self.send_response(204)
                self.end_headers()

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

        server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
