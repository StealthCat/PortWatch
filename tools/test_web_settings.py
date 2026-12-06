"""Round-trip the authenticated API through Caddy in the running CI stack."""
import json
import os
import time
from urllib.request import Request, urlopen


def api(path, payload=None):
    request = Request("http://127.0.0.1:8080" + path,
                      data=json.dumps(payload).encode() if payload is not None else None,
                      headers={"Authorization": "Bearer " + os.environ["PORTWATCH_ADMIN_TOKEN"],
                               "Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        body = response.read()
        return json.loads(body) if body else None


def wait_devices(count):
    for _ in range(50):
        try:
            if len(api("/api/status")["devices"]) == count:
                return
        except OSError:
            pass
        time.sleep(0.3)
    raise AssertionError("Dashboard did not load the saved endpoint list")


snapshot = api("/api/settings")
config = snapshot["config"]
check = dict(type="http", url="http://portwatch:8080/api/status", status=200,
             timeout_seconds=3, match=dict(mode="all", patterns=["dry_run", "devices"]))
grab = api("/api/grab", check)
assert grab["result"] == "ok" and "devices" in grab["text"]
original = config["device"]
api("/api/settings", dict(config=dict(config, device=[]), revision=snapshot["revision"]))
wait_devices(0)
snapshot = api("/api/settings")
original[0]["check"].append(check)
api("/api/settings", dict(config=dict(config, device=original), revision=snapshot["revision"]))
wait_devices(len(original))
