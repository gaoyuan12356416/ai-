"""Offline-by-default Tencent EIP fulfillment boundary.

No client, credentials, route or background worker is provided by this module.
A future operator must supply an authorized region client (transport retries for
writes disabled), pre-verified *auxiliary* ENI addresses on dedicated egress
nodes, and network/cost policy. Never pass slot configuration from a browser.
The adapter verifies the cloud mapping only. A bound EIP still requires proxy
configuration, authenticated egress and actual Chrome country/IP verification.

Provider contracts: https://cloud.tencent.com/document/api/215/16699 (allocate),
16700 (bind), 16701 (quota), 16702 (inventory), 36271 (task result).
"""
from __future__ import annotations

import ipaddress
import json
import sqlite3
from dataclasses import dataclass

from .store import DomainError, ip, now, require, uid


@dataclass(frozen=True)
class EgressSlot:
    """Trusted inventory for one registered node endpoint, validated outside this adapter."""
    country: str
    region: str
    eni: str
    private_ip: str


_TAG = "browser-ip-order"
# Validate inventory against the server's known region catalogue rather than
# trusting the effective country field twice. Add new regions after verification.
# https://cloud.tencent.com/document/product/213/6091
_REGIONS = {
    "ap-tokyo": "JP", "ap-osaka": "JP", "ap-seoul": "KR",
    "na-siliconvalley": "US", "na-ashburn": "US", "na-queretaro": "MX",
    "sa-saopaulo": "BR", "eu-frankfurt": "DE", "ap-singapore": "SG",
    "ap-johorbahru": "MY", "ap-jakarta": "ID", "ap-bangkok": "TH",
    "me-saudi-arabia": "SA", "ap-hongkong": "HK",
}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS eip_jobs(
  request_id TEXT PRIMARY KEY REFERENCES ip_requests(id),
  node_id TEXT NOT NULL UNIQUE REFERENCES nodes(id),
  region TEXT NOT NULL, eni TEXT NOT NULL, private_ip TEXT NOT NULL,
  token TEXT UNIQUE NOT NULL, stage TEXT NOT NULL,
  eip_id TEXT, public_ip TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(region,eni,private_ip)
);
CREATE TABLE IF NOT EXISTS eip_attempts(
  request_id TEXT NOT NULL REFERENCES eip_jobs(request_id), action TEXT NOT NULL,
  started_at TEXT NOT NULL, provider_request_id TEXT, task_id TEXT, outcome TEXT NOT NULL,
  PRIMARY KEY(request_id,action)
);
"""


class EipProvisioner:
    """Service-only adapter; advance performs at most one cloud mutation per call.

    A write intent is durable BEFORE crossing the network. Any ambiguous reply,
    including a crash between commit and dispatch, becomes reconciliation-only.
    Waiting or restarting does not grant permission to resend an order.
    """

    def __init__(self, store, client_for_region, slots, *, models=None, regions=None):
        self.store = store
        self.client_for_region = client_for_region
        self.slots = dict(slots)  # node ID -> EgressSlot
        self.regions = dict(_REGIONS if regions is None else regions)
        self.models = models     # optional injected Tencent VPC v20170312 models
        with self.store._db(init=True) as db:
            db.executescript(_SCHEMA)

    def _call(self, client, action, params):
        """Accept a fake dictionary transport or Tencent typed request/response models."""
        request = params
        if self.models is not None:
            request = getattr(self.models, action + "Request")()
            request.from_json_string(json.dumps(params))
        response = getattr(client, action)(request)
        if hasattr(response, "to_json_string"):
            response = json.loads(response.to_json_string())
        response = response.get("Response", response)
        if not isinstance(response, dict) or response.get("Error"):
            raise ValueError("provider response not confirmed")
        return response

    def status(self, request_id):
        with self.store._db() as db:
            row = db.execute("SELECT * FROM eip_jobs WHERE request_id=?", (request_id,)).fetchone()
            if not row:
                return None
            attempts = db.execute("SELECT * FROM eip_attempts WHERE request_id=? ORDER BY started_at",
                                  (request_id,))
            return dict(row, attempts={a["action"]: dict(a) for a in attempts})

    def _eligible(self, db, request_id):
        req = db.execute(
            """SELECT r.*,n.enabled,n.country node_country,f.country current_country,f.proxy_id,
                      f.request_id current_request
               FROM ip_requests r JOIN nodes n ON r.node_id=n.id AND r.tenant=n.tenant
               JOIN profiles f ON r.profile_id=f.id AND r.tenant=f.tenant
               WHERE r.id=?""", (request_id,)).fetchone()
        require(req and req["status"] == "approved" and req["current_request"] == request_id,
                "仅可办理当前已批准的申请", 409)
        slot = self.slots.get(req["node_id"])
        require(slot and req["enabled"] and self.regions.get(slot.region) == slot.country == req["country"] ==
                req["node_country"] == req["current_country"], "同国出口节点不可用", 409)
        require(slot.region and slot.eni.startswith("eni-") and ip(slot.private_ip) == slot.private_ip
                and ipaddress.ip_address(slot.private_ip).version == 4
                and ipaddress.ip_address(slot.private_ip).is_private, "未配置专用辅助内网地址", 409)
        require(not req["proxy_id"] and not db.execute("SELECT 1 FROM proxies WHERE node_id=?",
                (req["node_id"],)).fetchone(), "该出口已占用", 409)
        return req["node_id"], slot

    def _preflight(self, client, slot):
        quotas = self._call(client, "DescribeAddressQuota", {})["QuotaSet"]
        rows = {q["QuotaId"]: q for q in quotas if q.get("QuotaGroup") == slot.region}
        for key in ("TOTAL_EIP_QUOTA", "DAILY_EIP_APPLY"):
            q = rows.get(key)
            require(q and 0 <= int(q["QuotaCurrent"]) < int(q["QuotaLimit"]),
                    "本地域 EIP 配额不足或未核实", 409)
        check = self._call(client, "DescribeAddresses", {
            "Filters": [{"Name": "network-interface-id", "Values": [slot.eni]},
                        {"Name": "private-ip-address", "Values": [slot.private_ip]}],
            "Limit": 1,
        })
        require(check["TotalCount"] == 0 and not check["AddressSet"], "辅助内网地址已占用", 409)

    def _write(self, client, job, action, params):
        request_id = job["request_id"]
        try:
            result = self._call(client, action, params)
            task = str(result.get("TaskId") or "")
            trace = str(result.get("RequestId") or "")
            ids = result.get("AddressSet") or []
            eip_id = ids[0] if len(ids) == 1 and isinstance(ids[0], str) and ids[0].startswith("eip-") else None
            outcome = "accepted" if task or eip_id else "unknown"
        except Exception:
            # Do not persist raw SDK errors; they can contain request secrets.
            outcome, eip_id, trace, task = "unknown", None, "", ""
        with self.store._db(write=True) as db:
            db.execute("""UPDATE eip_attempts SET provider_request_id=?,task_id=?,outcome=?
                          WHERE request_id=? AND action=? AND outcome='sent'""",
                       (trace, task, outcome, request_id, action))
            if eip_id and action == "AllocateAddresses":
                db.execute("UPDATE eip_jobs SET eip_id=COALESCE(eip_id,?),updated_at=? WHERE request_id=?",
                           (eip_id, now(), request_id))
        return self.status(request_id)

    def _allocate(self, request_id):
        with self.store._db() as db:
            node_id, slot = self._eligible(db, request_id)
        client = self.client_for_region(slot.region)
        self._preflight(client, slot)
        token = uid()
        try:
            with self.store._db(write=True) as db:
                require(self._eligible(db, request_id) == (node_id, slot), "申请内容已变化", 409)
                db.execute("""INSERT INTO eip_jobs(request_id,node_id,region,eni,private_ip,
                            token,stage,created_at,updated_at) VALUES(?,?,?,?,?,?,'allocating',?,?)""",
                           (request_id, node_id, slot.region, slot.eni, slot.private_ip, token, now(), now()))
                db.execute("INSERT INTO eip_attempts(request_id,action,started_at,outcome) "
                           "VALUES(?,'AllocateAddresses',?,'sent')", (request_id, now()))
        except sqlite3.IntegrityError:
            prior = self.status(request_id)
            require(prior, "同一出口已有在途或已完成的申请", 409)
            return prior
        return self._write(client, {"request_id": request_id}, "AllocateAddresses", {
            "AddressCount": 1, "ClientToken": token, "Tags": [{"Key": _TAG, "Value": token}],
        })

    def _inventory(self, client, job):
        if job["eip_id"]:
            query = {"AddressIds": [job["eip_id"]]}
        else:
            query = {"Filters": [{"Name": "tag:" + _TAG, "Values": [job["token"]]}]}
        result = self._call(client, "DescribeAddresses", {**query, "Limit": 2})
        # Additional matching resources require review. Never pick the first one.
        if result["TotalCount"] != 1 or len(result["AddressSet"]) != 1:
            return None
        info = result["AddressSet"][0]
        if not info["AddressId"].startswith("eip-"):
            return None
        if job["eip_id"]:
            return info if info["AddressId"] == job["eip_id"] else None
        tags = {t["Key"]: t["Value"] for t in info.get("TagSet") or []}
        return info if tags.get(_TAG) == job["token"] else None

    def _reconcile(self, job):
        request_id = job["request_id"]
        client = self.client_for_region(job["region"])
        attempt = job["attempts"].get("AssociateAddress") or job["attempts"]["AllocateAddresses"]
        if attempt["task_id"]:
            task = self._call(client, "DescribeTaskResult", {"TaskId": int(attempt["task_id"])})
            outcome = task.get("Result")
            if outcome in ("SUCCESS", "FAILED", "RUNNING"):
                with self.store._db(write=True) as db:
                    db.execute("UPDATE eip_attempts SET outcome=? WHERE request_id=? AND action=?",
                               (outcome, request_id, attempt["action"]))
        else:
            outcome = attempt["outcome"]
        info = self._inventory(client, job)
        if not info:
            return self.status(request_id)
        current = info["AddressStatus"]
        eip_id = info["AddressId"]
        bind = False
        with self.store._db(write=True) as db:
            if current in ("BIND", "BIND_ENI"):
                target_ok = (info.get("NetworkInterfaceId") == job["eni"] and
                             info.get("PrivateAddressIp") == job["private_ip"] and ip(info.get("AddressIp")))
                db.execute("UPDATE eip_jobs SET stage=?,public_ip=?,eip_id=?,updated_at=? WHERE request_id=?",
                           ("bound" if target_ok else "conflict", ip(info.get("AddressIp")), eip_id,
                            now(), request_id))
            elif current == "UNBIND" and job["stage"] == "allocating" and outcome in (
                    "SUCCESS", "unknown", "accepted"):
                node_id, slot = self._eligible(db, request_id)
                require((node_id, slot.region, slot.eni, slot.private_ip) ==
                        (job["node_id"], job["region"], job["eni"], job["private_ip"]),
                        "出口节点配置已变更，需核实", 409)
                bind = db.execute("UPDATE eip_jobs SET stage='binding',eip_id=?,updated_at=? "
                                  "WHERE request_id=? AND stage='allocating'",
                                  (eip_id, now(), request_id)).rowcount
                if bind:
                    db.execute("INSERT INTO eip_attempts(request_id,action,started_at,outcome) "
                               "VALUES(?,'AssociateAddress',?,'sent')", (request_id, now()))
        if bind:
            return self._write(client, job, "AssociateAddress", {
                "AddressId": eip_id, "NetworkInterfaceId": slot.eni, "PrivateIpAddress": slot.private_ip,
            })
        return self.status(request_id)

    def advance(self, request_id):
        """Run one bounded reconciliation step. No automatic retry loop."""
        job = self.status(request_id)
        try:
            if not job:
                return self._allocate(request_id)
            if job["stage"] in ("bound", "conflict"):
                return job
            return self._reconcile(job)
        except (DomainError, sqlite3.Error):
            raise
        except Exception:
            raise DomainError(503, "云端结果待核实，请查询原申请") from None
