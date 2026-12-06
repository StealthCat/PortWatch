"""PortWatch service and bounded probe worker."""
import concurrent.futures
import http.client
import json
import logging
import os
import socket
import sqlite3
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from urllib.parse import urlsplit

LOG = logging.getLogger("portwatch")
LIMIT = 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def client():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def url(value, schemes):
    parts = urlsplit(value)
    if parts.scheme not in schemes or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError("invalid URL")
    _ = parts.port


def positive(value, label, maximum=None):
    if type(value) is not int or value < 1 or (maximum and value > maximum):
        raise ValueError(f"invalid {label}")


def fields(mapping, allowed):
    unknown = set(mapping) - set(allowed.split())
    if unknown:
        raise ValueError(f"unknown settings: {sorted(unknown)}")


def config(path):
    with open(path, "rb") as file:
        cfg = tomllib.load(file)
    fields(cfg, "dry_run api_base device")
    if type(cfg["dry_run"]) is not bool:
        raise ValueError("dry_run must be true or false")
    url(cfg["api_base"], {"https"})
    if urlsplit(cfg["api_base"]).query:
        raise ValueError("api_base cannot contain a query")
    names, ports = set(), set()
    if not cfg["device"]:
        raise ValueError("configure at least one device")
    for d in cfg["device"]:
        fields(d, "name site_id switch_id port interval_seconds failure_seconds recovery_seconds check")
        for key in ("site_id", "switch_id"):
            d[key] = str(uuid.UUID(d[key]))
        positive(d["port"], "port", 65535)
        for key in ("interval_seconds", "failure_seconds", "recovery_seconds"):
            positive(d[key], key)
        target = (d["site_id"], d["switch_id"], d["port"])
        if not d["name"].strip() or d["name"] in names or target in ports or not d["check"]:
            raise ValueError("each device needs a unique name and port mapping and at least one check")
        names.add(d["name"])
        ports.add(target)
        for c in d["check"]:
            positive(c["timeout_seconds"], "timeout_seconds", 300)
            if c["type"] == "http":
                fields(c, "type timeout_seconds url status contains")
                url(c["url"], {"http", "https"})
                if type(c["status"]) is not int or not 100 <= c["status"] <= 599:
                    raise ValueError("invalid HTTP status")
            elif c["type"] == "tcp":
                fields(c, "type timeout_seconds host port send contains")
                positive(c["port"], "TCP port", 65535)
                if not c["host"].strip():
                    raise ValueError("missing TCP host")
            else:
                raise ValueError("unknown check type")
            for key in ("send", "contains"):
                if key in c and (not isinstance(c[key], str) or not c[key]):
                    raise ValueError(f"{key} must be nonempty text")
    return cfg


def probe(c):
    needle = c.get("contains", "").encode()
    timeout = c["timeout_seconds"]
    if c["type"] == "http":
        try:
            response = client().open(c["url"], timeout=timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            if response.code != c["status"]:
                return f"HTTP {response.code}"
            if not needle:
                return "ok"
            data = response.read(LIMIT)
    else:
        with socket.create_connection((c["host"], c["port"]), timeout) as conn:
            if "send" in c:
                conn.sendall(c["send"].encode())
            data = bytearray()
            while needle and len(data) < LIMIT:
                chunk = conn.recv(min(8192, LIMIT - len(data)))
                if not chunk:
                    break
                start = max(0, len(data) - len(needle) + 1)
                data.extend(chunk)
                if data.find(needle, start) >= 0:
                    return "ok"
    return "ok" if needle in data else "response text missing"


def sample(c):
    try:
        run = subprocess.run([sys.executable, __file__, "probe"], input=json.dumps(c),
                             capture_output=True, text=True, timeout=c["timeout_seconds"] + 0.5)
    except subprocess.TimeoutExpired:
        return "timeout"
    if run.returncode:
        raise RuntimeError("probe worker exited unexpectedly")
    return run.stdout.strip()


def reserve(db, target, mode):
    with db:
        row = db.execute("INSERT OR IGNORE INTO incidents VALUES (?, ?)", (target, mode))
    return row.rowcount == 1


def cycle(target, token):
    request = urllib.request.Request(target, data=b'{"action":"POWER_CYCLE"}',
                                     headers={"X-API-Key": token, "Content-Type": "application/json"})
    with client().open(request, timeout=10) as response:
        return response.status


def monitor(cfg, d, dbpath, token, dashboard=None):
    with closing(sqlite3.connect(dbpath, timeout=30)) as db:
        run_device(cfg, d, db, token, dashboard)


def run_device(cfg, d, db, token, dashboard=None):
    name = d["name"]
    target = (f"{cfg['api_base'].rstrip('/')}/sites/{d['site_id']}/devices/"
              f"{d['switch_id']}/interfaces/ports/{d['port']}/actions")
    mode = "dry" if cfg["dry_run"] else "live"
    failed = healthy = previous = None
    reserved = bool(db.execute("SELECT 1 FROM incidents WHERE target=? AND mode=?", (target, mode)).fetchone())
    while True:
        action = None
        results = [sample(c) for c in d["check"]]
        now = time.monotonic()
        if results != previous:
            LOG.info("%s checks (configuration order): %s", name, results)
            previous = results
        if all(result == "ok" for result in results):
            failed = None
            healthy = now if healthy is None else healthy
            if now - healthy >= d["recovery_seconds"]:
                with db:
                    row = db.execute("DELETE FROM incidents WHERE target=? AND mode=?", (target, mode))
                if row.rowcount:
                    reserved = False
                    action = "Recovered and rearmed"
                    LOG.info("%s recovered and rearmed", name)
        else:
            healthy = None
            failed = now if failed is None else failed
            if now - failed >= d["failure_seconds"] and reserve(db, target, mode):
                reserved = True
                if cfg["dry_run"]:
                    action = "Dry run recorded a proposed PoE cycle"
                    LOG.warning("%s DRY RUN would cycle %s", name, target)
                else:
                    try:
                        status = cycle(target, token)
                        action = f"Controller accepted PoE cycle (HTTP {status})"
                        LOG.warning("%s cycle accepted HTTP %s for %s", name, status, target)
                    except (OSError, http.client.HTTPException) as exc:
                        action = "PoE cycle unconfirmed; inspect controller"
                        LOG.error("%s cycle unconfirmed (%s) for %s; inspect controller", name, exc, target)
        if dashboard:
            since = None if failed is None else time.time() - (time.monotonic() - failed)
            dashboard.update(name, results, since, reserved, action)
        time.sleep(d["interval_seconds"])


def main():
    from dashboard import Dashboard, VERSION
    if sys.argv[1:] == ["--version"]:
        print(VERSION)
        return
    cfg = config(os.getenv("CONFIG", "/config/watch.toml"))
    if sys.argv[1:] == ["validate"]:
        print(f"Valid configuration: {len(cfg['device'])} device(s)")
        return
    token = None
    if not cfg["dry_run"]:
        token = os.environ["UNIFI_API_KEY"].strip()
        if not token:
            raise ValueError("live mode requires UNIFI_API_KEY")
    dbpath = os.getenv("STATE_DB", "/state/watch.sqlite")
    with closing(sqlite3.connect(dbpath)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    LOG.info("Starting %d device(s), dry_run=%s", len(cfg["device"]), cfg["dry_run"])
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(cfg["device"]))
    dashboard = Dashboard(cfg)
    dashboard.serve()
    jobs = [pool.submit(monitor, cfg, d, dbpath, token, dashboard) for d in cfg["device"]]
    done, _ = concurrent.futures.wait(jobs, return_when=concurrent.futures.FIRST_COMPLETED)
    try:
        next(iter(done)).result()
    except Exception:
        LOG.exception("Monitor stopped")
    os._exit(1)


if __name__ == "__main__":
    if sys.argv[1:] == ["probe"]:
        try:
            print(probe(json.load(sys.stdin)))
        except (OSError, http.client.HTTPException) as error:
            print(type(error).__name__)
    else:
        main()
