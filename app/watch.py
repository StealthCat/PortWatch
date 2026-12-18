"""PortWatch service and bounded probe worker."""
import concurrent.futures
import hashlib
import http.client
import ipaddress
import json
import logging
import os
import re
from functools import lru_cache
from pathlib import Path
import socket
import ssl
import struct
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
import uuid
from contextlib import closing, nullcontext
from urllib.parse import urlsplit
import database_checks

LOG = logging.getLogger("portwatch")
LIMIT = 1024 * 1024
RESUME_WINDOW = 60  # Seconds a settings reload may take and still continue its countdowns.
STARTUP_GRACE = 10  # Seconds allowed for a probe worker to start, beyond the probe's own timeout.


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


@lru_cache(maxsize=2)
def trusted_context(pem):
    context = ssl.create_default_context()
    context.load_verify_locations(cadata=pem)
    return context


def client(ca_pem="", *, context=None):
    handlers = [urllib.request.ProxyHandler({}), NoRedirect()]
    if ca_pem or context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context or trusted_context(ca_pem)))
    return urllib.request.build_opener(*handlers)


def url(value, schemes):
    parts = urlsplit(value)
    if parts.scheme not in schemes or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError("invalid URL")
    _ = parts.port


def controller_address(value):
    value = value.strip().rstrip("/")
    if "://" not in value:
        try:
            if ipaddress.ip_address(value).version == 6:
                value = f"[{value}]"
        except ValueError:
            pass
        value = "https://" + value
    url(value, {"https"})
    parts = urlsplit(value)
    if parts.query or "@" in parts.netloc or any(ch.isspace() or ch == "\\" for ch in value):
        raise ValueError("Invalid controller address")
    return value


def controller_routes(base):
    """An explicit API path is authoritative. Otherwise discover on the selected host."""
    if not base:
        return []
    origin = controller_address(base)
    parts = urlsplit(origin)
    if parts.path:
        return [origin]
    routes = [origin + "/proxy/network/integration/v1", origin + "/integration/v1"]
    if parts.port is None:
        routes.append(origin + ":8443/integration/v1")
    return routes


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
        return validate(tomllib.load(file))


def validate(cfg):
    if not isinstance(cfg, dict):
        raise ValueError('Expected monitoring settings')
    fields(cfg, "dry_run api_base device")
    need(cfg, "dry_run", bool, "configuration")
    if need(cfg, "api_base", str, "configuration") or not cfg["dry_run"]:
        cfg["api_base"] = controller_address(cfg["api_base"])
    if urlsplit(cfg["api_base"]).query:
        raise ValueError("api_base cannot contain a query")
    names, ports = set(), set()
    devices = [] if cfg.get("device") == [] else tables(cfg, "device", "configuration", "device")
    for number, d in enumerate(devices, 1):
        where = f"device {number}"
        fields(d, "name icon enabled host site_id switch_id port interval_seconds failure_seconds recovery_seconds check")
        if not need(d, "name", str, where).strip():
            raise ValueError(f"{where}: name cannot be blank")
        where = f"device {d['name']!r}"
        if "icon" in d and need(d, "icon", str, where) not in (
                "disk", "container", "home", "radio", "wifi", "server", "dns", "clock", "cube",
                "network", "camera", "media", "door", "tool"):
            raise ValueError(f"{where}: unknown endpoint icon")
        if "enabled" in d:
            need(d, "enabled", bool, where)
        if "host" in d:
            d["host"] = endpoint_host(need(d, "host", str, where), where)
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
            validate_check(c, at, d.get("host"))
    return cfg


def endpoint_host(value, where="endpoint"):
    """The one address an endpoint's checks share: a hostname or IP literal, nothing else."""
    host = value.strip() if isinstance(value, str) else ""
    if not host or any(ch.isspace() or ch in "/@?#\\" for ch in host):
        raise ValueError(f"{where}: enter a hostname or IP address for the host")
    return host


def check_url(c, host):
    literal = f"[{host}]" if ":" in host and not host.startswith("[") else host
    port = f":{c['port']}" if "port" in c else ""
    return f"{c['scheme']}://{literal}{port}{c.get('path', '/')}"


def resolve_check(c, host=None):
    """Return the check a probe runs, with the endpoint host filled in where the check has none."""
    c = dict(c)
    if c.get("type") == "tcp":
        c.setdefault("host", host)
    elif c.get("type") == "dns":
        c.setdefault("host", host)
        c.setdefault("port", 53)
        c.setdefault("record", "A")
    elif c.get("type") == "ntp":
        c.setdefault("host", host)
        c.setdefault("port", 123)
    elif c.get("type") == "http" and "url" not in c:
        c["url"] = check_url(c, host)
        for key in ("scheme", "port", "path"):
            c.pop(key, None)
    return c


def fingerprint(d):
    """Cosmetic icon edits must not reset monitoring history or countdowns."""
    d = {k: v for k, v in d.items() if k != "icon"}
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()


def save_resume(path, snapshot):
    from tls_settings import atomic_write
    atomic_write(path, json.dumps(snapshot), mode=0o600)


def load_resume(path):
    """Read, once, the countdowns a settings reload left behind. Stale or damaged files are ignored."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        path.unlink()
        gap = time.time() - data["saved_at"]
        if not 0 <= gap <= RESUME_WINDOW:
            return {}
        for entry in data["devices"].values():
            for key in ("failed", "healthy"):
                if entry[key] is not None:
                    entry[key] += gap
        return data["devices"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def validate_check(c, at="check", host=None):
    if not isinstance(c, dict):
        raise ValueError("Expected check object")
    positive(need(c, "timeout_seconds", int, at), "timeout_seconds", 300)
    kind = need(c, "type", str, at)
    if kind == "http":
        fields(c, "type timeout_seconds url scheme port path status contains match method tls_trust include_headers")
        if "url" in c:
            if {"scheme", "port", "path"} & c.keys():
                raise ValueError(f"{at}: use either url or scheme, port and path")
            url(need(c, "url", str, at), {"http", "https"})
        else:
            if not host:
                raise ValueError(f"{at}: set the endpoint host or give the check a url")
            if need(c, "scheme", str, at) not in ("http", "https"):
                raise ValueError(f"{at}: scheme must be http or https")
            if "port" in c:
                positive(need(c, "port", int, at), "HTTP port", 65535)
            path = c.get("path", "/")
            if not isinstance(path, str) or not path.startswith("/") or "#" in path or any(ch.isspace() for ch in path):
                raise ValueError(f"{at}: path must start with / and contain no spaces")
            url(check_url(c, host), {"http", "https"})
        if c.get("method", "GET") not in ("GET", "HEAD"):
            raise ValueError(f"{at}: choose GET or HEAD")
        if "include_headers" in c:
            need(c, "include_headers", bool, at)
        if "tls_trust" in c:
            scheme = urlsplit(c["url"]).scheme if "url" in c else c["scheme"]
            if scheme != "https" or c["tls_trust"] not in ("system", "unifi", "acme", "unverified"):
                raise ValueError(f"{at}: choose a valid certificate policy for an HTTPS check")
        if not 100 <= need(c, "status", int, at) <= 599:
            raise ValueError("invalid HTTP status")
    elif kind == "tcp":
        fields(c, "type timeout_seconds host port send wire contains match")
        positive(need(c, "port", int, at), "TCP port", 65535)
        if "host" in c:
            if not need(c, "host", str, at).strip():
                raise ValueError("missing TCP host")
        elif not host:
            raise ValueError("missing TCP host")
    elif kind == "dns":
        fields(c, "type timeout_seconds host port name record contains match")
        if "port" in c:
            positive(need(c, "port", int, at), "DNS port", 65535)
        if "host" in c:
            if not need(c, "host", str, at).strip():
                raise ValueError("missing DNS server host")
        elif not host:
            raise ValueError("missing DNS server host")
        dns_name(need(c, "name", str, at), at)
        if "record" in c and need(c, "record", str, at) not in DNS_RECORDS:
            raise ValueError(f"{at}: record must be one of {', '.join(DNS_RECORDS)}")
    elif kind == "ntp":
        fields(c, "type timeout_seconds host port max_offset_seconds contains match")
        if "port" in c:
            positive(need(c, "port", int, at), "NTP port", 65535)
        if "host" in c:
            if not need(c, "host", str, at).strip():
                raise ValueError("missing NTP server host")
        elif not host:
            raise ValueError("missing NTP server host")
        if "max_offset_seconds" in c:
            limit = c["max_offset_seconds"]
            if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not 0 < limit <= 86400:
                raise ValueError(f"{at}: max_offset_seconds must be a number from above 0 to 86400")
    else:
        raise ValueError("unknown check type")
    if "wire" in c and (c["wire"] not in ("rdp-negotiate", *database_checks.NAMES) or "send" in c):
        raise ValueError("Invalid binary preset or conflicting text request")
    for key in ("send", "contains"):
        if key in c and (not isinstance(c[key], str) or not c[key]):
            raise ValueError(f"{key} must be nonempty text")
    if "match" in c:
        rule = c["match"]
        if "contains" in c or not isinstance(rule, dict) or set(rule) != {"mode", "patterns"}:
            raise ValueError("Choose one response matching rule")
        patterns = rule["patterns"]
        if rule["mode"] not in ("some", "all", "regex") or not isinstance(patterns, list) or not 1 <= len(patterns) <= 64:
            raise ValueError("Choose some, all or regex and enter 1–64 patterns")
        if any(not isinstance(s, str) or not 1 <= len(s) <= 1024 for s in patterns):
            raise ValueError("Patterns must contain 1–1024 characters")
        if rule["mode"] == "regex":
            if len(patterns) != 1:
                raise ValueError("Enter one regex; use | for alternatives")
            try:
                re.compile(patterns[0])
            except (re.error, OverflowError, RecursionError) as exc:
                raise ValueError("Invalid regular expression") from exc


def matches(check, text):
    if "match" not in check:
        return check.get("contains", "") in text
    rule = check["match"]
    if rule["mode"] == "regex":
        return re.search(rule["patterns"][0], text) is not None
    hits = (s in text for s in rule["patterns"])
    return all(hits) if rule["mode"] == "all" else any(hits)


DNS_RECORDS = dict(A=1, NS=2, CNAME=5, SOA=6, PTR=12, MX=15, TXT=16, AAAA=28, SRV=33)
DNS_RCODES = {1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 4: "NOTIMP", 5: "REFUSED"}


def dns_name(value, where="check"):
    """Encode a query name as DNS labels, rejecting anything a server would not accept."""
    labels = value.strip().rstrip(".").split(".") if isinstance(value, str) else []
    ok = labels and len(".".join(labels)) <= 253 and all(
        1 <= len(label) <= 63 and label.isascii() and label.replace("-", "").replace("_", "").isalnum()
        for label in labels)
    if not ok:
        raise ValueError(f"{where}: enter the name to query, for example example.com")
    return b"".join(bytes([len(label)]) + label.encode() for label in labels) + b"\0"


def dns_read_name(data, at):
    """Return (name, offset after it), following compression pointers a bounded number of times."""
    labels, after, hops = [], None, 0
    while True:
        size = data[at]
        if size & 0xC0 == 0xC0:
            if after is None:
                after = at + 2
            at = (size & 0x3F) << 8 | data[at + 1]
            hops += 1
            if hops > 64:
                raise ValueError("DNS name loops")
        elif size & 0xC0:
            raise ValueError("bad DNS label")
        elif size == 0:
            return ".".join(labels) or ".", at + 1 if after is None else after
        else:
            labels.append(data[at + 1:at + 1 + size].decode("ascii", errors="replace"))
            at += 1 + size


def dns_answers(data, question):
    """Check a reply against the question and render its answer records as text lines."""
    try:
        flags, asked, count = struct.unpack("!HHH", data[2:8])
        if not flags & 0x8000 or asked != 1 or data[12:12 + len(question)].lower() != question.lower():
            raise ValueError("not a reply to this DNS query")
        code = flags & 0xF
        if code:
            return "DNS " + DNS_RCODES.get(code, f"error {code}"), ""
        names = {number: label for label, number in DNS_RECORDS.items()}
        at, lines = 12 + len(question), []
        for _ in range(count):
            owner, at = dns_read_name(data, at)
            kind, _, _, size = struct.unpack("!HHIH", data[at:at + 10])
            at, end = at + 10, at + 10 + size
            if end > len(data):
                raise ValueError("truncated DNS record")
            body = data[at:end]
            if kind in (1, 28) and size == (4 if kind == 1 else 16):
                value = socket.inet_ntop(socket.AF_INET if kind == 1 else socket.AF_INET6, body)
            elif kind in (2, 5, 12):
                value = dns_read_name(data, at)[0]
            elif kind == 15:
                value = f"{struct.unpack('!H', body[:2])[0]} {dns_read_name(data, at + 2)[0]}"
            elif kind == 33:
                value = "%d %d %d " % struct.unpack("!HHH", body[:6]) + dns_read_name(data, at + 6)[0]
            elif kind == 6:
                primary, after = dns_read_name(data, at)
                mailbox, after = dns_read_name(data, after)
                value = f"{primary} {mailbox} {struct.unpack('!I', data[after:after + 4])[0]}"
            elif kind == 16:
                parts, i = [], 0
                while i < size:
                    parts.append(body[i + 1:i + 1 + body[i]].decode("utf-8", errors="replace"))
                    i += 1 + body[i]
                value = " ".join(f'"{part}"' for part in parts)
            else:
                value = body.hex()
            lines.append(f"{owner} {names.get(kind, f'TYPE{kind}')} {value}")
            at = end
    except (IndexError, struct.error) as exc:
        raise ValueError("malformed DNS reply") from exc
    return ("ok" if lines else "no DNS answer"), "\n".join(lines)


NTP_EPOCH = 2208988800  # seconds from 1900-01-01 (NTP era 0) to 1970-01-01
NTP_LEAP = ("none", "insert second", "delete second", "unsynchronised")


def ntp_time(data):
    """Read a 64-bit NTP timestamp as Unix seconds, placing era 0 values before 1968 in era 1."""
    seconds, fraction = struct.unpack("!II", data)
    if not seconds & 0x80000000:
        seconds += 1 << 32
    return seconds - NTP_EPOCH + fraction / 2**32


def ntp_reply(data, sent, received, limit=None):
    """Judge one server reply; return (result, text describing the time it served)."""
    if len(data) < 48:
        raise ValueError("malformed NTP reply")
    leap, version, mode, stratum = data[0] >> 6, data[0] >> 3 & 7, data[0] & 7, data[1]
    if mode != 4:
        raise ValueError("not an NTP server reply")
    if stratum == 0:
        code = data[12:16].rstrip(b"\0").decode("ascii", "replace")
        return f"NTP kiss-of-death {code}".rstrip(), f"kiss-of-death: {code}"
    if stratum > 15 or leap == 3 or data[40:48] == bytes(8):
        return "NTP server not synchronised", f"stratum: {stratum}\nleap: {NTP_LEAP[leap]}"
    reference = data[12:16]
    reference = reference.rstrip(b"\0").decode("ascii", "replace") if stratum == 1 else ".".join(map(str, reference))
    arrived, left = ntp_time(data[32:40]), ntp_time(data[40:48])
    offset = ((arrived - sent) + (left - received)) / 2
    served = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(left))
    text = (f"stratum: {stratum}\nreference: {reference}\ntime: {served}\n"
            f"offset_seconds: {offset:+.3f}\nleap: {NTP_LEAP[leap]}\nversion: {version}")
    if limit is not None and abs(offset) > limit:
        return f"NTP offset {offset:+.3f}s over {limit:g}s", text
    return "ok", text


def ntp_query(c):
    """Ask the endpoint's NTP server for the time; return (result, text).

    One SNTP client request over UDP, resent each second until the timeout so one lost
    datagram is not an outage. Replies must echo this request's transmit timestamp.
    """
    timeout, started = c["timeout_seconds"], time.monotonic()
    family, _, _, _, address = socket.getaddrinfo(c["host"], c["port"], type=socket.SOCK_DGRAM)[0]
    with socket.socket(family, socket.SOCK_DGRAM) as conn:
        conn.connect(address)
        while True:
            left = timeout - (time.monotonic() - started)
            if left <= 0:
                raise TimeoutError("no NTP reply")
            # The transmit timestamp is a random nonce, as RFC 8915 data minimisation suggests.
            nonce, sent = os.urandom(8), time.time()
            conn.send(b"\x23" + bytes(39) + nonce)
            conn.settimeout(min(1, left))
            try:
                while True:
                    data = conn.recv(1024)
                    if data[24:32] == nonce:
                        return ntp_reply(data, sent, time.time(), c.get("max_offset_seconds"))
            except socket.timeout:
                pass


def dns_query(c):
    """Ask the endpoint's DNS server one question; return (result, answer text).

    UDP first, resent each second until the timeout so one lost datagram is not an outage,
    then TCP when the server marks the reply truncated.
    """
    question = dns_name(c["name"]) + struct.pack("!HH", DNS_RECORDS[c["record"]], 1)
    ident = os.urandom(2)
    packet = ident + struct.pack("!HHHHH", 0x0100, 1, 0, 0, 0) + question
    timeout, started = c["timeout_seconds"], time.monotonic()
    family, _, _, _, address = socket.getaddrinfo(c["host"], c["port"], type=socket.SOCK_DGRAM)[0]
    reply = None
    with socket.socket(family, socket.SOCK_DGRAM) as conn:
        conn.connect(address)
        while reply is None:
            left = timeout - (time.monotonic() - started)
            if left <= 0:
                raise TimeoutError("no DNS reply")
            conn.send(packet)
            conn.settimeout(min(1, left))
            try:
                while reply is None:
                    data = conn.recv(4096)
                    if data[:2] == ident:
                        reply = data
            except socket.timeout:
                pass
    if len(reply) > 3 and reply[2] & 0x02:
        left = max(0.1, timeout - (time.monotonic() - started))
        with socket.create_connection((c["host"], c["port"]), left) as conn:
            conn.sendall(struct.pack("!H", len(packet)) + packet)
            reader = conn.makefile("rb")
            size = reader.read(2)
            reply = reader.read(struct.unpack("!H", size)[0]) if len(size) == 2 else b""
        if reply[:2] != ident:
            raise ValueError("not a reply to this DNS query")
    return dns_answers(reply, question)


def send_request(conn,c):
    if c.get("wire") == "rdp-negotiate":
        conn.sendall(bytes.fromhex("030000130ee000000000000100080003000000"))
    elif "send" in c:
        conn.sendall(c["send"].encode())


class CheckCAError(ValueError):
    pass


def with_check_ca(check, sources):
    source = check.get("tls_trust")
    if source not in ("acme", "unifi"):
        return check
    try:
        pem = sources[source]()
    except (KeyError, OSError, ValueError):
        pem = ""
    return dict(check, _ca_pem=pem)


def open_http(c):
    policy = c.get("tls_trust", "system")
    if policy == "unverified":
        # Isolated to this request. The opener still refuses redirects.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        opener = client(context=context)
    else:
        pem = c.get("_ca_pem", "")
        if policy in ("acme", "unifi") and not pem:
            raise CheckCAError(f"No saved {policy.upper()} CA is available for this check.")
        opener = client(pem)
    request = urllib.request.Request(c["url"], method=c.get("method", "GET"))
    try:
        return opener.open(request, timeout=c["timeout_seconds"])
    except urllib.error.HTTPError as response:
        return response


def capture(c, early=False):
    """Collect a bounded response; a short idle gap ends a TCP banner.

    With early set (monitoring), stop at a wrong HTTP status or as soon as the rule is satisfied,
    so a response that keeps streaming cannot turn a match into a timeout.
    """
    status = None
    raw = bytearray()
    wanted = "match" in c or "contains" in c

    def satisfied():
        return early and wanted and matches(c, raw.decode("utf-8", errors="replace"))

    if c.get("wire") in database_checks.NAMES:
        with socket.create_connection((c["host"], c["port"]), c["timeout_seconds"]) as conn:
            try:
                text = database_checks.greeting(conn, c["wire"])
            except ValueError as exc:
                return dict(status=None, text="", truncated=False, result=str(exc))
        return dict(status=None, text=text, truncated=False, result="ok" if matches(c, text) else "response pattern missing")
    if c["type"] == "dns":
        result, text = dns_query(c)
        if result == "ok" and not matches(c, text):
            result = "response pattern missing"
        return dict(status=None, text=text[:16384], truncated=len(text) > 16384, result=result)
    if c["type"] == "ntp":
        result, text = ntp_query(c)
        if result == "ok" and not matches(c, text):
            result = "response pattern missing"
        return dict(status=None, text=text, truncated=False, result=result)
    if c["type"] == "http":
        with open_http(c) as response:
            status = response.code
            if early and status != c["status"]:
                return dict(status=status, text="", truncated=False, result=f"HTTP {status}")
            head = c.get("method") == "HEAD"
            if head or c.get("include_headers"):
                version = getattr(response, "version", None) or getattr(getattr(response, "fp", None), "version", 11)
                protocol = "HTTP/1.0" if version == 10 else "HTTP/1.1"
                raw.extend(f"{protocol} {status} {response.reason}\r\n".encode("utf-8"))
                for key, value in response.headers.items():
                    raw.extend(f"{key}: {value}\r\n".encode("utf-8")[:LIMIT-len(raw)])
                    if len(raw) == LIMIT:
                        break
                raw.extend(b"\r\n"[:LIMIT-len(raw)])
            # read1 returns what has arrived instead of waiting to fill the buffer.
            read = getattr(response, "read1", None) or response.read
            while not head and len(raw) < LIMIT and not satisfied():
                chunk = read(min(8192, LIMIT - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
    else:
        with socket.create_connection((c["host"], c["port"]), c["timeout_seconds"]) as conn:
            send_request(conn, c)
            if not wanted:
                conn.settimeout(min(0.25, c["timeout_seconds"]))
            while len(raw) < LIMIT and not satisfied():
                try:
                    chunk = conn.recv(min(8192, LIMIT - len(raw)))
                except socket.timeout:
                    if raw or not wanted:
                        break
                    raise
                if not chunk:
                    break
                raw.extend(chunk)
                conn.settimeout(0.25)
    text = raw.decode("utf-8", errors="replace")
    ok = matches(c, text)
    result = "ok" if ok else "response pattern missing"
    if status is not None and status != c["status"]:
        result = f"HTTP {status}"
    return dict(status=status, text=text[:16384], truncated=len(text)>16384 or len(raw)==LIMIT, result=result)



def probe(c):
    if c.get("wire") in database_checks.NAMES or "match" in c or c["type"] in ("dns", "ntp") or (c.get("contains") and (c.get("method") == "HEAD" or c.get("include_headers"))):
        return capture(c, early=True)["result"]
    needle = c.get("contains", "").encode()
    timeout = c["timeout_seconds"]
    if c["type"] == "http":
        with open_http(c) as response:
            if response.code != c["status"]:
                return f"HTTP {response.code}"
            if not needle:
                return "ok"
            data = response.read(LIMIT)
    else:
        with socket.create_connection((c["host"], c["port"]), timeout) as conn:
            send_request(conn, c)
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


def sample(c, grab=False):
    try:
        run = subprocess.run([sys.executable, __file__, "grab" if grab else "probe"], input=json.dumps(c),
                             capture_output=True, text=True, timeout=c["timeout_seconds"] + STARTUP_GRACE)
    except subprocess.TimeoutExpired:
        return "timeout"
    # A worker that fails for any reason is a failed check, never a reason to stop monitoring.
    return run.stdout.strip() if run.returncode == 0 and run.stdout.strip() else "probe error"


def connection_problem(exc):
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLCertVerificationError):
        return {
            10: "The TLS certificate has expired.",
            18: "The self-signed TLS certificate is not trusted by PortWatch.",
            19: "The server certificate chain contains an untrusted CA.",
            20: "TLS verification failed: PortWatch could not find the issuing CA.",
            21: "TLS verification failed: the issuing certificate chain could not be verified.",
            62: "The TLS certificate does not match the requested hostname.",
            64: "The TLS certificate does not match the requested IP address.",
        }.get(getattr(reason, "verify_code", None), "TLS certificate verification failed. Check the hostname and trusted CA.")
    if isinstance(reason, ssl.SSLError):
        return "TLS negotiation failed."
    if isinstance(reason, socket.gaierror):
        return "Hostname lookup failed."
    if isinstance(reason, TimeoutError):
        return "Connection timed out."
    if isinstance(reason, ConnectionRefusedError):
        return "Connection refused. Check the address and port."
    return "Could not complete the connection. Check the address, port and service."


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
        result = json.dumps(capture(c)) if sys.argv[1:] == ["grab"] else probe(c)
    except (OSError, http.client.HTTPException, ValueError) as error:
        message = str(error) if isinstance(error, CheckCAError) else connection_problem(error)
        tls_failure = isinstance(getattr(error, "reason", error), ssl.SSLError)
        result = message if tls_failure or isinstance(error, CheckCAError) else type(error).__name__
        if sys.argv[1:] == ["grab"]:
            result = json.dumps(dict(error=message, result=result, text="", status=None))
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


def cycle(target, token, opener=None):
    request = urllib.request.Request(target, data=b'{"action":"POWER_CYCLE"}',
                                     headers={"X-API-Key": token, "Content-Type": "application/json"})
    with (opener or client)().open(request, timeout=10) as response:
        return response.status


def monitor(cfg, d, dbpath, token, dashboard=None, resume=None):
    with closing(sqlite3.connect(dbpath, timeout=30)) as db:
        run_device(cfg, d, db, token, dashboard, resume)


def run_device(cfg, d, db, token, dashboard=None, resume=None):
    name = d["name"]
    resets_enabled = d.get("enabled", True)
    checks = [resolve_check(c, d.get("host")) for c in d["check"]]
    routes = controller_routes(cfg["api_base"])
    suffix = (f"/sites/{d['site_id']}/devices/"
              f"{d['switch_id']}/interfaces/ports/{d['port']}/actions")
    target = (routes[0] if routes else "") + suffix
    mode = "dry" if cfg["dry_run"] else "live"
    failed = healthy = previous = None
    waiting = False
    if resume:
        # A settings reload that left this endpoint untouched continues its countdowns.
        failed, healthy = (None if resume.get(key) is None else time.monotonic() - resume[key]
                           for key in ("failed", "healthy"))
    reserved = bool(db.execute("SELECT 1 FROM incidents WHERE target=? AND mode=?", (target, mode)).fetchone())
    while True:
        action = None
        results = [sample(with_check_ca(c, getattr(dashboard, "check_cas", {}))) for c in checks]
        with dashboard.actions if dashboard else nullcontext():
            if dashboard and dashboard.retired:
                dashboard.shutdown.wait()
                return
            resolved = routes[0] if routes else ""
            if dashboard and len(routes) > 1:
                resolved = dashboard.integrations.resolved
            if resolved and target != resolved + suffix:
                target = resolved + suffix
                reserved = bool(db.execute("SELECT 1 FROM incidents WHERE target=? AND mode=?", (target, mode)).fetchone())
            now = time.monotonic()
            if results != previous:
                LOG.info("%s checks (configuration order): %s", name, results)
                previous = results
            if all(result == "ok" for result in results):
                failed = None
                waiting = False
                healthy = now if healthy is None else healthy
                if now - healthy >= d["recovery_seconds"]:
                    if release(db, target, mode):
                        reserved = False
                        action = "Recovered and rearmed"
                        LOG.info("%s recovered and rearmed", name)
            else:
                healthy = None
                failed = now if failed is None else failed
            if resets_enabled and failed is not None and now - failed >= d["failure_seconds"]:
                if not (resolved or cfg["dry_run"]):
                    # No request can be sent until the heartbeat finds the controller's API route.
                    if not waiting:
                        waiting = True
                        action = "PoE cycle waiting for controller discovery"
                        LOG.warning("%s cycle is waiting: the controller API route has not been discovered", name)
                elif reserve(db, target, mode):
                    reserved = True
                    if cfg["dry_run"]:
                        action = "Dry run recorded a proposed PoE cycle"
                        LOG.warning("%s DRY RUN would cycle %s", name, target)
                    else:
                        try:
                            status = cycle(target, token, dashboard.integrations.controller_client if dashboard else None)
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
                dashboard.timers[name] = (failed, healthy)
                try:
                    labels = [check["name"] for check in dashboard.devices[name]["checks"]]
                    failing = [(label, result) for label, result in zip(labels, results) if result != "ok"]
                    dashboard.integrations.observe(target, name, all(r == "ok" for r in results),
                                                   bool(action and action.startswith("Controller accepted PoE cycle")),
                                                   failing)
                except Exception:
                    # Alert bookkeeping must never stop the watchdog.
                    LOG.exception("%s alert state update failed", name)
        time.sleep(d["interval_seconds"])


def main():
    from dashboard import Dashboard, VERSION
    if sys.argv[1:] == ["--version"]:
        print(VERSION)
        return
    from management import Preferences
    prefs = Preferences(Path(os.getenv("STATE_DB", "/state/watch.sqlite")).with_name("preferences.json"))
    try:
        cfg = validate(prefs.data["config"]) if "config" in prefs.data else config(os.getenv("CONFIG", "/config/watch.toml"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Invalid configuration: {exc}") from None
    if sys.argv[1:] == ["validate"]:
        print(f"Valid configuration: {len(cfg['device'])} device(s)")
        return
    token = None
    if not cfg["dry_run"]:
        token = prefs.secret("key", "UNIFI_API_KEY").strip()
        if not token:
            raise SystemExit("live mode requires UNIFI_API_KEY")
    dbpath = os.getenv("STATE_DB", "/state/watch.sqlite")
    with closing(sqlite3.connect(dbpath)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS incidents(target TEXT, mode TEXT, PRIMARY KEY(target, mode))")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    devices = cfg["device"]
    LOG.info("Monitoring %d device(s), dry_run=%s", len(devices), cfg["dry_run"])
    resume = load_resume(Path(dbpath).with_name("resume.json"))
    dashboard = Dashboard(cfg, resume)
    dashboard.serve(prefs, cfg)
    if not devices:
        threading.Event().wait()
        return
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(devices))
    jobs = [pool.submit(monitor, cfg, d, dbpath, token, dashboard, resume.get(fingerprint(d))) for d in devices]
    done, _ = concurrent.futures.wait(jobs, return_when=concurrent.futures.FIRST_COMPLETED)
    try:
        next(iter(done)).result()
    except Exception:
        LOG.exception("Monitor stopped")
    os._exit(1)


if __name__ == "__main__":
    if sys.argv[1:] in (["probe"], ["grab"]):
        worker()
    else:
        main()
