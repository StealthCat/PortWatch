"""Controller heartbeat and durable Pushover event delivery."""
import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from urllib.parse import urlencode
from urllib.request import Request
from watch import client


class Integrations:
    def __init__(self,path,base,key):
        self.path,self.base,self.key = path,base,key
        self.health = dict(state="Checking" if key and base else "Unconfigured", checked=None)
        with closing(self.db()) as db, db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS push_settings(id INTEGER PRIMARY KEY, enabled INTEGER, token TEXT, recipient TEXT, grace INTEGER);
              INSERT OR IGNORE INTO push_settings VALUES(1,0,'','',180);
              CREATE TABLE IF NOT EXISTS alert_state(endpoint TEXT PRIMARY KEY, failed INTEGER, deadline REAL);
              CREATE TABLE IF NOT EXISTS push_queue(id INTEGER PRIMARY KEY, message TEXT, next REAL DEFAULT 0, tries INTEGER DEFAULT 0);
            """)

    def db(self):
        return sqlite3.connect(self.path,timeout=10)

    def settings(self):
        with closing(self.db()) as db:
            enabled,token,user,grace=db.execute("SELECT enabled,token,recipient,grace FROM push_settings").fetchone()
        return dict(enabled=bool(enabled),has_token=bool(token),has_user=bool(user),grace=grace)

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
            if not p["enabled"]:
                db.execute("DELETE FROM push_queue")

    def observe(self,endpoint,name,healthy,restarted):
        now=time.time()
        with closing(self.db()) as db,db:
            db.execute("BEGIN IMMEDIATE")
            enabled,grace=db.execute("SELECT enabled,grace FROM push_settings").fetchone()
            old=db.execute("SELECT failed,deadline FROM alert_state WHERE endpoint=?",(endpoint,)).fetchone()
            failed,deadline=old or (0,None)
            messages=[]
            if not healthy and not failed:
                messages.append("Endpoint check failed")
            if restarted:
                messages.append("UniFi accepted the PoE restart")
                deadline=now+grace
            if healthy:
                deadline=None
            elif deadline is not None and now>=deadline:
                messages.append(f"Endpoint still down after PoE restart ({grace}s recovery window)")
                deadline=None
            if enabled:
                db.executemany("INSERT INTO push_queue(message) VALUES(?)", [(f"{name}: {msg}",) for msg in messages])
            db.execute("INSERT OR REPLACE INTO alert_state VALUES(?,?,?)",(endpoint,not healthy,deadline))

    def heartbeat(self):
        if self.key and self.base:
            state="Down"
            try:
                req=Request(self.base.rstrip("/")+"/sites?limit=1",headers={"X-API-Key":self.key})
                with client().open(req,timeout=8) as response:
                    if isinstance(json.loads(response.read(1048576)).get("data"),list):
                        state="Up"
            except Exception:
                pass
            self.health=dict(state=state,checked=time.time())

    def deliver(self):
        with closing(self.db()) as db,db:
            row=db.execute("SELECT q.id,message,token,recipient,tries FROM push_queue q,push_settings s WHERE enabled=1 AND next<=? ORDER BY q.id LIMIT 1",(time.time(),)).fetchone()
            if not row:
                return
            ident,message,token,user,tries=row
            try:
                body=urlencode(dict(token=token,user=user,title="PortWatch",message=message[:1024])).encode()
                with client().open(Request("https://api.pushover.net/1/messages.json",data=body),timeout=8) as res:
                    if json.loads(res.read(65536)).get("status")!=1:
                        raise ValueError("Delivery rejected")
            except Exception:
                logging.warning("Pushover delivery failed; queued for retry")
                db.execute("UPDATE push_queue SET tries=tries+1,next=? WHERE id=?",(time.time()+min(3600,30*2**min(tries,7)),ident))
            else:
                db.execute("DELETE FROM push_queue WHERE id=?",(ident,))

    def start(self):
        def loop(fn,interval):
            while True:
                try:
                    fn()
                except Exception:
                    logging.exception("Integration task failed")
                time.sleep(interval)
        for fn,interval in [(self.heartbeat,60),(self.deliver,2)]:
            threading.Thread(target=loop,args=(fn,interval),daemon=True).start()
