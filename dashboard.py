"""Read-only snapshots for the local dashboard."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / "VERSION").read_text().strip()


class Dashboard:
    def __init__(self, cfg):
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

    def serve(self):
        dashboard = self
        page = (ROOT / "dashboard.html").read_bytes()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/":
                    data, content_type = page, "text/html; charset=utf-8"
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

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
