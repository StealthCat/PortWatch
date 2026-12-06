"""Local accounts and revocable, fixed-lifetime browser sessions."""
import getpass
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import sys
import time
from contextlib import closing
from http.cookies import SimpleCookie, CookieError


class Accounts:
    def __init__(self, path):
        self.path = path
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts(name TEXT PRIMARY KEY, role TEXT, salt BLOB, digest BLOB);
                CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, name TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS attempts(name TEXT PRIMARY KEY, failures INTEGER, until INTEGER);
            """)

    def db(self):
        return sqlite3.connect(self.path, timeout=15)

    def users(self):
        with closing(self.db()) as db:
            return [dict(name=n, role=r) for n,r in db.execute("SELECT name,role FROM accounts ORDER BY name")]

    def change(self, data, bootstrap=False):
        name, role, password = data["name"], data.get("role"), data.get("password","")
        action = data.get("action","create")
        if not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}",name):
            raise ValueError("Invalid username")
        if action not in ("create","update","delete") or (action != "delete" and role not in ("admin","viewer")):
            raise ValueError("Invalid account operation")
        if action=="create" or password:
            if not isinstance(password,str) or not 12 <= len(password) <= 512:
                raise ValueError("Use a password of 12–512 characters")
            salt = secrets.token_bytes(16)
            digest = hashlib.pbkdf2_hmac("sha256",password.encode(),salt,600000)
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT role FROM accounts WHERE name=?", (name,)).fetchone()
            admins = db.execute("SELECT count(*) FROM accounts WHERE role='admin'").fetchone()[0]
            if bootstrap and admins:
                raise ValueError("An administrator already exists")
            if action=="create":
                if old:
                    raise ValueError("Username already exists")
                db.execute("INSERT INTO accounts VALUES(?,?,?,?)",(name,role,salt,digest))
            else:
                if not old:
                    raise ValueError("Unknown user")
                if old[0]=="admin" and admins==1 and (action=="delete" or role!="admin"):
                    raise ValueError("Keep at least one administrator")
                if action=="delete":
                    db.execute("DELETE FROM accounts WHERE name=?",(name,))
                else:
                    db.execute("UPDATE accounts SET role=? WHERE name=?",(role,name))
                    if password:
                        db.execute("UPDATE accounts SET salt=?,digest=? WHERE name=?",(salt,digest,name))
            db.execute("DELETE FROM sessions WHERE name=?",(name,))

    def login(self, name, password, source=""):
        """Return a session token, or None. Failed attempts are limited per client address and
        username, so guesses from one address cannot lock the account for everyone else."""
        if not isinstance(name,str) or not isinstance(password,str) or len(password)>512 or len(name)>64:
            return None
        now = int(time.time())
        with closing(self.db()) as db:
            row = db.execute("SELECT salt,digest FROM accounts WHERE name=?",(name,)).fetchone()
            key = f"{str(source)[:64]} {name if row else '!unknown'}"
            attempt = db.execute("SELECT failures FROM attempts WHERE name=? AND until>?",(key,now)).fetchone()
        if attempt and attempt[0]>=10:
            return None
        # Hash without holding the database: monitoring shares this file.
        digest = hashlib.pbkdf2_hmac("sha256",password.encode(),row[0] if row else bytes(16),600000)
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM attempts WHERE until<=?",(now,))
            db.execute("DELETE FROM sessions WHERE expires<=?",(now,))
            # The password may have changed while hashing; compare with what is stored now.
            current = db.execute("SELECT digest FROM accounts WHERE name=?",(name,)).fetchone()
            if not row or not current or not hmac.compare_digest(digest,current[0]):
                db.execute("INSERT INTO attempts VALUES(?,1,?) ON CONFLICT(name) DO UPDATE SET failures=failures+1",(key,now+300))
                return None
            db.execute("DELETE FROM attempts WHERE name=?",(key,))
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO sessions VALUES(?,?,?)",(self.session_id(token),name,now+43200))
            return token

    @staticmethod
    def session_id(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def session(self, header, logout=False):
        cookie = SimpleCookie()
        try:
            cookie.load(header)
        except CookieError:
            return None
        if "pw_session" not in cookie:
            return None
        sid = self.session_id(cookie["pw_session"].value)
        with closing(self.db()) as db, db:
            if logout:
                db.execute("DELETE FROM sessions WHERE id=?",(sid,))
                return
            return db.execute("SELECT role FROM sessions JOIN accounts USING(name) WHERE id=? AND expires>?",(sid,time.time())).fetchone()


if __name__=="__main__":
    if len(sys.argv)!=2:
        sys.exit("Usage: python accounts.py USERNAME")
    password = getpass.getpass("First administrator password: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
    Accounts(os.getenv("STATE_DB","/state/watch.sqlite")).change(dict(name=sys.argv[1],role="admin",password=password),bootstrap=True)
