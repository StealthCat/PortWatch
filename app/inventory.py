"""Read-only network inventory. Publish complete snapshots for concurrent readers."""
import http.client
import json
import logging
import time
from urllib.parse import quote
from urllib.error import HTTPError
from urllib.request import Request

from watch import client, connection_problem


def api_problem(exc):
    if isinstance(exc, HTTPError):
        code = exc.code
        exc.close()
        guidance = {401: "check the API key", 403: "check the key permissions", 404: "API route not found"}
        return f"HTTP {code} ({guidance.get(code, 'controller rejected the request')})."
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return "Unexpected response from the UniFi API."
    return connection_problem(exc)


def pages(get, path):
    offset = 0
    while True:
        page = get(f"{path}?offset={offset}&limit=100")
        rows = page["data"]
        yield from rows
        offset += len(rows)
        if not rows or offset >= page.get("totalCount", offset if len(rows)<100 else offset+1):
            return


class Inventory:
    def __init__(self, base, key, opener=None):
        self.base = base.rstrip("/")
        self.key = key
        self.opener = opener or client
        self.locations = {}
        self.mapping = {}
        self.port_names = {}
        self.snapshot = dict(sites=[], checked=None, status="Loading" if base and key else "Configure UniFi first")

    def get(self,path):
        req = Request(self.base+path,headers={"X-API-Key":self.key})
        with self.opener().open(req,timeout=8) as response:
            return json.load(response)

    def attachments(self,site):
        # Network's site statistics expose the switch MAC and port for wired clients.
        # Only derive this local path for the standard integration API origin.
        if not self.base.endswith("/integration/v1") or not site.get("internalReference"):
            return {}
        path = self.base.removesuffix("/integration/v1")+"/api/s/"+quote(site["internalReference"],safe="")+"/stat/sta"
        req = Request(path,headers={"X-API-Key":self.key})
        with self.opener().open(req,timeout=8) as response:
            rows=json.load(response)["data"]
        attached={}
        for row in rows:
            if row.get("is_wired") and row.get("sw_mac") and row.get("sw_port"):
                key=(row["sw_mac"].lower(),str(row["sw_port"]))
                attached.setdefault(key,[]).append(row.get("name") or row.get("hostname") or row.get("ip") or row["mac"])
        devices_url=path.removesuffix("/stat/sta")+"/stat/device"
        try:
            with self.opener().open(Request(devices_url,headers={"X-API-Key":self.key}),timeout=8) as response:
                devices=json.load(response)["data"]
        except (OSError, http.client.HTTPException, KeyError, ValueError) as exc:
            logging.warning("UniFi device attachment lookup failed: %s", api_problem(exc))
            return attached
        for device in devices:
            uplink=device.get("uplink") or {}
            if uplink.get("uplink_mac") and uplink.get("uplink_remote_port") and uplink.get("type")=="wire":
                key=(uplink["uplink_mac"].lower(),str(uplink["uplink_remote_port"]))
                attached.setdefault(key,[]).append(device.get("name") or device.get("mac","Adopted device"))
            for port in device.get("port_table",[]):
                # The name set for the port in UniFi; the integration API does not report it.
                if device.get("mac") and port.get("port_idx") and port.get("name"):
                    self.port_names[device["mac"].lower(),str(port["port_idx"])]=port["name"]
                for peer in port.get("lldp_table") or []:
                    label=peer.get("system_name") or peer.get("chassis_id")
                    if label and device.get("mac") and port.get("port_idx"):
                        key=(device["mac"].lower(),str(port["port_idx"]))
                        attached.setdefault(key,[]).append(label)
        return {key:sorted(set(names)) for key,names in attached.items()}

    def poll(self):
        if not self.base or not self.key:
            return
        sites=[]
        partial=False
        try:
            for site in pages(self.get,"/sites"):
                switches=[]
                sites.append(dict(id=site["id"],name=site.get("name") or site["id"],switches=switches))
                prefix="/sites/"+quote(site["id"],safe="")+"/devices"
                self.port_names={}
                try:
                    attached=self.attachments(site)
                except (OSError, http.client.HTTPException, ValueError, KeyError) as exc:
                    logging.warning("UniFi client attachment lookup failed: %s", api_problem(exc))
                    attached={}
                    partial=True
                for device in pages(self.get,prefix):
                    interfaces=device.get("interfaces",[])
                    if interfaces and "ports" not in [str(k).lower() for k in interfaces]:
                        continue
                    detail=self.get(prefix+"/"+quote(device["id"],safe=""))
                    mac=(detail.get("macAddress") or device.get("macAddress") or "").lower()
                    ports=[]
                    for p in detail.get("interfaces",{}).get("ports",[]):
                        idx=p["idx"]
                        ports.append(dict(idx=idx,name=p.get("name") or self.port_names.get((mac,str(idx))) or f"Port {idx}",state=p.get("state","Unknown"),
                                          poe=isinstance(p.get("poe"),dict),clients=attached.get((mac,str(idx)),[])))
                    if any(p["poe"] for p in ports):
                        switches.append(dict(id=device["id"],name=detail.get("name") or device.get("name") or mac,ports=ports))
            locations={}
            mapping={}
            for s in sites:
                for sw in s["switches"]:
                    for p in sw["ports"]:
                        # With nothing reported on the port, fall back to the name configured for it.
                        named=p["name"] if p["name"]!=f'Port {p["idx"]}' else ""
                        attachment=", ".join(p["clients"]) or named or "Attachment unreported"
                        mapping[s["id"],sw["id"],p["idx"]]=dict(site=s["name"],switch=sw["name"],attachment=attachment)
                        locations[s["id"],sw["id"],p["idx"]]=f'{s["name"]} / {sw["name"]} / Port {p["idx"]} · {attachment}'
            self.mapping=mapping
            self.locations=locations
            self.snapshot=dict(sites=sites,checked=time.time(),status="Client mapping limited" if partial else "Updated")
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
            reason = api_problem(exc)
            logging.warning("UniFi inventory refresh failed: %s", reason)
            self.snapshot=dict(self.snapshot, status="Inventory refresh failed. "+reason)
