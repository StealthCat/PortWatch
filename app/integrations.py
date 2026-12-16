"""Controller heartbeat and durable Pushover event delivery."""
import http.client
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request
from inventory import Inventory, api_problem
from watch import client, controller_routes

QUEUE_LIMIT = 200  # Pending alerts kept while delivery is failing.
CHECKS_LISTED = 5  # Checks named in one alert before the rest are counted.
MAX_TRIES = 30     # About a day of retries at the hourly ceiling.


def send_push(token, user, message):
    body = urlencode(dict(token=token, user=user, title="PortWatch", message=message[:1024])).encode()
    with client().open(Request("https://api.pushover.net/1/messages.json", data=body), timeout=8) as res:
        result = json.loads(res.read(65536))
        if not isinstance(result, dict) or result.get("status") != 1:
            raise ValueError("Delivery rejected")


class Integrations:
    def __init__(self, path, base, key, read_ca=None):
        self.path,self.base,self.key = path,base,key
        self.health = dict(state="Checking" if key and base else "Unconfigured", checked=None)
        self.test_lock = threading.Lock()
        self.check_requested = threading.Event()
        self.routes = controller_routes(base)
        self.resolved = self.routes[0] if len(self.routes)==1 else ""
        self.read_ca = read_ca
        self.inventory = Inventory(self.resolved, key, self.controller_client)
        self.push_error = ""
        with closing(self.db()) as db, db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS push_settings(id INTEGER PRIMARY KEY, enabled INTEGER, token TEXT, recipient TEXT, grace INTEGER);
              INSERT OR IGNORE INTO push_settings VALUES(1,0,'','',180);
              CREATE TABLE IF NOT EXISTS alert_state(endpoint TEXT PRIMARY KEY, failed INTEGER, deadline REAL);
              CREATE TABLE IF NOT EXISTS push_queue(id INTEGER PRIMARY KEY, message TEXT, next REAL DEFAULT 0, tries INTEGER DEFAULT 0);
            """)
            # Whether this outage included an accepted PoE restart, so the recovery alert can say so.
            columns = [row[1] for row in db.execute("PRAGMA table_info(alert_state)")]
            if "restarted" not in columns:
                db.execute("ALTER TABLE alert_state ADD COLUMN restarted INTEGER DEFAULT 0")
            # The checks that failed during this outage (a JSON list), named again when it ends.
            if "checks" not in columns:
                db.execute("ALTER TABLE alert_state ADD COLUMN checks TEXT DEFAULT '[]'")

    def controller_client(self):
        return client(self.read_ca() if self.read_ca else "")

    def db(self):
        return sqlite3.connect(self.path,timeout=10)

    def settings(self):
        with closing(self.db()) as db:
            enabled,token,user,grace=db.execute("SELECT enabled,token,recipient,grace FROM push_settings").fetchone()
        return dict(enabled=bool(enabled),has_token=bool(token),has_user=bool(user),grace=grace,error=self.push_error)

    def save(self,p):
        if type(p.get("enabled")) is not bool or type(p.get("grace")) is not int or not 1<=p["grace"]<=86400:
            raise ValueError("Enter a recovery deadline between 1 and 86400 seconds")
        with closing(self.db()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            token,user=db.execute("SELECT token,recipient FROM push_settings").fetchone()
            token,user=p.get("token") or token,p.get("user") or user
            if any(not isinstance(x,str) or len(x)>128 for x in (token,user)) or (p["enabled"] and not (token and user)):
                raise ValueError("Pushover requires an application token and a user or group key")
            db.execute("UPDATE push_settings SET enabled=?,token=?,recipient=?,grace=?",(p["enabled"],token,user,p["grace"]))
            self.push_error = ""
            if not p["enabled"]:
                db.execute("DELETE FROM push_queue")

    def observe(self,endpoint,name,healthy,restarted,failing=()):
        """Record one round. failing: (check name, result) for each check that did not pass."""
        def listed(items):
            items=list(items)
            return ", ".join(items[:CHECKS_LISTED])+(f" and {len(items)-CHECKS_LISTED} more" if len(items)>CHECKS_LISTED else "")
        now=time.time()
        with closing(self.db()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            enabled,grace=db.execute("SELECT enabled,grace FROM push_settings").fetchone()
            old=db.execute("SELECT failed,deadline,restarted,checks FROM alert_state WHERE endpoint=?",(endpoint,)).fetchone()
            failed,deadline,cycled,stored=old or (0,None,0,"[]")
            try:
                seen=[str(item) for item in json.loads(stored or "[]")]
            except (ValueError, TypeError):
                seen=[]
            messages=[]
            if not healthy and not failed:
                detail=listed(f"{check} ({result})" for check,result in failing)
                messages.append("Endpoint check failed"+(": "+detail if detail else ""))
            if not healthy:
                # A different check can fail on a later round of the same outage.
                seen+=[check for check,_ in failing if check not in seen]
            if restarted:
                messages.append("UniFi accepted the PoE restart")
                deadline=now+grace
                cycled=1
            if healthy:
                if failed:
                    messages.append(("Endpoint restored after PoE restart" if cycled else "Endpoint restored")
                                    +(": "+listed(seen) if seen else ""))
                deadline=None
                cycled=0
                seen=[]
            elif deadline is not None and now>=deadline:
                messages.append(f"Endpoint still down after PoE restart ({grace}s recovery window)")
                deadline=None
            if enabled:
                db.executemany("INSERT INTO push_queue(message) VALUES(?)", [(f"{name}: {msg}",) for msg in messages])
                # Keep the newest alerts if delivery has been failing for a long time.
                db.execute("DELETE FROM push_queue WHERE id<=(SELECT max(id) FROM push_queue)-?",(QUEUE_LIMIT,))
            db.execute("INSERT OR REPLACE INTO alert_state(endpoint,failed,deadline,restarted,checks) VALUES(?,?,?,?,?)",
                       (endpoint,not healthy,deadline,cycled,json.dumps(seen[:64])))

    def request_check(self):
        if self.key and self.base:
            self.check_requested.set()

    def heartbeat(self):
        if self.key and self.base:
            state="Down"
            reasons = []
            attempts = []
            candidates = dict.fromkeys([self.resolved, *self.routes])
            for route in filter(None, candidates):
                try:
                    req=Request(route+"/sites?limit=1",headers={"X-API-Key":self.key})
                    with self.controller_client().open(req,timeout=4) as response:
                        payload=json.loads(response.read(1048576))
                    if isinstance(payload,dict) and isinstance(payload.get("data"),list):
                        self.resolved = self.inventory.base = route
                        state="Up"
                        break
                    reason = "Unexpected response from the UniFi API."
                except (OSError, ValueError, http.client.HTTPException) as exc:
                    reason = api_problem(exc)
                parts = urlsplit(route)
                api_path = parts.path if parts.path in ("/integration/v1", "/proxy/network/integration/v1") else " (configured API path)"
                attempts.append(f"{parts.netloc}{api_path}: {reason}")
                reasons.append(reason)
            if state == "Down":
                logging.warning("UniFi API discovery failed. %s", " | ".join(attempts))
            elif self.health["state"] != "Up":
                logging.info("UniFi API discovery succeeded for %s.", urlsplit(self.resolved).netloc)
            self.health=dict(state=state, checked=time.time(),
                             detail="" if state=="Up" else " ".join(dict.fromkeys(reasons)))
        else:
            self.health=dict(state="Unconfigured", checked=None, detail="Save a controller address and API key.")

    def test_push(self, payload):
        """Send once without saving credentials or touching the incident queue."""
        if not self.test_lock.acquire(blocking=False):
            raise ValueError("A Pushover test is already running.")
        try:
            with closing(self.db()) as db:
                saved_token, saved_user = db.execute("SELECT token,recipient FROM push_settings").fetchone()
            token = payload.get("token") or saved_token
            user = payload.get("user") or saved_user
            if any(not isinstance(x, str) or not x.strip() or len(x) > 128 for x in (token, user)):
                raise ValueError("Enter both an application token and a user or group key, or use saved values.")
            try:
                send_push(token, user, "Test notification from PortWatch. No action is required.")
            except HTTPError as exc:
                exc.close()
                if exc.code == 429:
                    raise ValueError("Pushover rate limit reached. Try again later.") from None
                if 400 <= exc.code < 500:
                    raise ValueError("Pushover rejected the test. Check the application token and user or group key.") from None
                raise ValueError("Pushover is unavailable. Try again later.") from None
            except (OSError, ValueError, http.client.HTTPException):
                raise ValueError("Pushover did not confirm the test. Check connectivity and credentials.") from None
        finally:
            self.test_lock.release()

    def deliver(self):
        with closing(self.db()) as db,db:
            row=db.execute("SELECT q.id,message,token,recipient,tries FROM push_queue q,push_settings s WHERE enabled=1 AND next<=? ORDER BY q.id LIMIT 1",(time.time(),)).fetchone()
            if not row:
                return
            ident,message,token,user,tries=row
            try:
                send_push(token, user, message)
            except Exception as exc:
                # Pushover answers 4xx (other than 429) for input it will never accept, such as an
                # invalid token or user key. Retrying those can get the client blocked.
                refused = isinstance(exc,HTTPError) and 400<=exc.code<500 and exc.code!=429
                if refused or tries+1>=MAX_TRIES:
                    self.push_error = ("Pushover rejected the last alert; check the application token and user key"
                                       if refused else "Pushover could not be reached; an alert was dropped")
                    logging.error("Pushover alert dropped: %s", self.push_error)
                    db.execute("DELETE FROM push_queue WHERE id=?",(ident,))
                else:
                    logging.warning("Pushover delivery failed; queued for retry")
                    db.execute("UPDATE push_queue SET tries=tries+1,next=? WHERE id=?",(time.time()+min(3600,30*2**min(tries,7)),ident))
            else:
                self.push_error = ""
                db.execute("DELETE FROM push_queue WHERE id=?",(ident,))

    def start(self):
        def loop(fn,interval):
            while True:
                try:
                    fn()
                except Exception:
                    logging.exception("Integration task failed")
                time.sleep(interval)
        def refresh_controller():
            self.heartbeat()
            if self.health["state"] == "Up":
                self.inventory.poll()
            elif self.key and self.base:
                self.inventory.snapshot=dict(self.inventory.snapshot,status="Controller discovery failed. "+self.health["detail"])

        def controller_loop():
            while True:
                self.check_requested.clear()
                try:
                    refresh_controller()
                except Exception:
                    logging.exception("Controller check failed")
                self.check_requested.wait(60)

        threading.Thread(target=controller_loop,daemon=True).start()
        threading.Thread(target=loop,args=(self.deliver,2),daemon=True).start()
