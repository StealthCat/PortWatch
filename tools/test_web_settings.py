"""Round-trip the authenticated API through Caddy in the running CI stack."""
import json
import os
import time
from urllib.request import Request, urlopen


from http.cookiejar import CookieJar
from urllib.request import build_opener, HTTPCookieProcessor
opener=build_opener(HTTPCookieProcessor(CookieJar()))


def api(path, payload=None):
    request = Request("http://127.0.0.1:8080" + path,
                      data=json.dumps(payload).encode() if payload is not None else None,
                      headers={
                               "Content-Type": "application/json"})
    with opener.open(request, timeout=10) as response:
        body = response.read()
        return json.loads(body) if body else None


def wait_devices(statuses):
    for _ in range(50):
        try:
            devices = api("/api/status")["devices"]
            if {d["name"]: d["status"] for d in devices} == statuses:
                return
        except OSError:
            pass
        time.sleep(0.3)
    raise AssertionError("Dashboard did not load the saved endpoint list")


api("/api/login",dict(name="ci-admin",password=os.environ["CI_PASS"]))
snapshot = api("/api/settings")
config = snapshot["config"]
check = dict(type="http", url="http://portwatch:8080/login", status=200,
             timeout_seconds=3, match=dict(mode="all", patterns=["PortWatch", "Sign in"]))
grab = api("/api/grab", check)
assert grab["result"] == "ok" and "PortWatch" in grab["text"]
assert config["device"] == []
original = [dict(name="CI",site_id="00000000-0000-4000-8000-000000000001",switch_id="00000000-0000-4000-8000-000000000002",port=7,interval_seconds=5,failure_seconds=30,recovery_seconds=10,check=[])]
original[0]["check"].append(check)
api("/api/settings", dict(config=dict(config, device=original), revision=snapshot["revision"]))
wait_devices({"CI": "Healthy"})
spare = dict(original[0], name="Spare", port=8, enabled=False)
for first, second, statuses in (
        (True, False, {"CI": "Healthy", "Spare": "Disabled"}),
        (False, False, {"CI": "Disabled", "Spare": "Disabled"}),
        (False, True, {"CI": "Disabled", "Spare": "Healthy"})):
    snapshot = api("/api/settings")
    devices = [dict(original[0], enabled=first), dict(spare, enabled=second)]
    api("/api/settings", dict(section="endpoints", config=dict(device=devices), revision=snapshot["revision"]))
    wait_devices(statuses)
    assert api("/api/settings")["config"]["device"] == devices
snapshot = api("/api/settings")
api("/api/settings", dict(config=dict(config, device=[]), revision=snapshot["revision"]))
wait_devices({})
