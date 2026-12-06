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
import threading
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from contextlib import closing
from urllib.parse import urlsplit

LOG = logging.getLogger("portwatch")
LIMIT = 1024 * 1024
STARTUP_GRACE = 10  # Seconds allowed for a probe worker to start, beyond the probe's own timeout.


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


def need(mapping, key, kind, where):
    if key not in mapping:
        raise ValueError(f"{where}: missing {key}")
    if type(mapping[key]) is not kind:
        raise ValueError(f"{where}: {key} must be {LABELS[kind]}")
    return mapping[key]


LABELS = {str: "text", int: "a whole number", bool: "true or false"}


def tables(mapping, key, where, header):
    value = mapping.get(key)
    if not isinstance(value, list) or not value or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{where}: add at least one [[{header}]] table")
    return value


def config(path):
    with open(path, "rb") as file:
        cfg = tomllib.load(file)
    fields(cfg, "dry_run api_base device")
    need(cfg, "dry_run", bool, "configuration")
    url(need(cfg, "api_base", str, "configuration"), {"https"})
    if urlsplit(cfg["api_base"]).query:
        raise ValueError("api_base cannot contain a query")
    names, ports = set(), set()
    for number, d in enumerate(tables(cfg, "device", "configuration", "device"), 1):
        where = f"device {number}"
        fields(d, "name site_id switch_id port interval_seconds failure_seconds recovery_seconds check")
        if not need(d, "name", str, where).strip():
            raise ValueError(f"{where}: name cannot be blank")
        where = f"device {d['name']!r}"
        for key in ("site_id", "switch_id"):
            value = need(d, key, str, where)
            try:
                d[key] = str(uuid.UUID(value))
            except ValueError:
                raise ValueError(f"{where}: {key} must be a UUID") from None
        positive(need(d, "port", int, where), "port", 65535)
        for key in ("interval_seconds", "failure_seconds", "recovery_seconds"):
            positive(need(d, key, int, where), key)
        target = (d["site_id"], d["switch_id"], d["port"])
        if d["name"] in names or target in ports:
            raise ValueError(f"{where}: each device needs a unique name and port mapping")
        names.add(d["name"])
        ports.add(target)
        for index, c in enumerate(tables(d, "check", where, "device.check"), 1):
            at = f"{where} check {index}"
            positive(need(c, "timeout_seconds", int, at), "timeout_seconds", 300)
            kind = need(c, "type", str, at)
            if kind == "http":
                fields(c, "type timeout_seconds url status contains")
                url(need(c, "url", str, at), {"http", "https"})
                if not 100 <= need(c, "status", int, at) <= 599:
                    raise ValueError("invalid HTTP status")
            elif kind == "tcp":
                fields(c, "type timeout_seconds host port send contains")
                positive(need(c, "port", int, at), "TCP port", 65535)
                if not need(c, "host", str, at).strip():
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
                             capture_output=True, text=True, timeout=c["timeout_seconds"] + STARTUP_GRACE)
    except subprocess.TimeoutExpired:
        return "timeout"
    # A worker that fails for any reason is a failed check, never a reason to stop monitoring.
    return run.stdout.strip() if run.returncode == 0 and run.stdout.strip() else "probe error"


def worker():
    """Run one probe from stdin under a deadline that starts once this process is ready."""
    c = json.load(sys.stdin)
    finished = threading.Lock()

    def expire():
        if finished.acquire(blocking=False):
            print("timeout", flush=True)
            os._exit(0)

    deadline = threading.Timer(c["timeout_seconds"], expire)
    deadline.daemon = True
    deadline.start()
    try:
        result = probe(c)
    except (OSError, http.client.HTTPException, ValueError) as error:
        result = type(error).__name__
    if finished.acquire(blocking=False):
        print(result)
    else:
        deadline.join()


def reserve(db, target, mode):
    with db:
        row = db.execute("INSERT OR IGNORE INTO incidents VALUES (?, ?)", (target, mode))
    return row.rowcount == 1


def release(db, target, mode):
    with db:
        return db.execute("DELETE FROM incidents WHERE target=? AND mode=?", (target, mode)).rowcount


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
                if release(db, target, mode):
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
                    except urllib.error.HTTPError as exc:
                        if 400 <= exc.code < 500:
                            # The controller refused the request, so no cycle happened. Rearm and
                            # wait a full failure window before the next attempt.
                            release(db, target, mode)
                            reserved = False
                            failed = now
                            action = f"Controller rejected PoE cycle (HTTP {exc.code}); will retry"
                            LOG.error("%s cycle rejected HTTP %s for %s; check the API key and port mapping",
                                      name, exc.code, target)
                        else:
                            action = "PoE cycle unconfirmed; inspect controller"
                            LOG.error("%s cycle unconfirmed (HTTP %s) for %s; inspect controller",
                                      name, exc.code, target)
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
    try:
        cfg = config(os.getenv("CONFIG", "/config/watch.toml"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Invalid configuration: {exc}") from None
    if sys.argv[1:] == ["validate"]:
        print(f"Valid configuration: {len(cfg['device'])} device(s)")
        return
    token = None
    if not cfg["dry_run"]:
        token = os.getenv("UNIFI_API_KEY", "").strip()
        if not token:
            raise SystemExit("live mode requires UNIFI_API_KEY")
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
        worker()
    else:
        main()
