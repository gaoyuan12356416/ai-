"""Offline management tests. No requests to a proxy, site or cloud API."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from features.browser_identities.store import DomainError, Store


ADMIN = dict(id="corp:admin", name="管理员", tenant="corp", admin=True)
LI = dict(id="corp:li", name="小李", tenant="corp", admin=False)
YU = dict(id="corp:yu", name="小余", tenant="corp", admin=False)
OTHER = dict(id="other:admin", name="其他管理员", tenant="other", admin=True)
SECRET = "Test-Only-Proxy-Password-123"
TRUSTED = "192.0.2.0/24"


class StoreTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"BROWSER_TRUSTED_PROXY_CIDRS": TRUSTED})
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.s = Store(self.root)

    def call(self, actor, method, path, **data):
        return self.s.dispatch(actor, method, path, data)

    def items(self, actor, path):
        return self.call(actor, "GET", path)["items"]

    def fails(self, code, *args, **kwargs):
        with self.assertRaises(DomainError) as raised:
            self.call(*args, **kwargs)
        self.assertEqual(raised.exception.status, code)

    def endpoint(self, i):
        return dict(name=f"东京 {i}", country="JP", host=f"192.0.2.{i}", port=8080)

    def node(self, i=1):
        return self.call(ADMIN, "POST", "/nodes", **self.endpoint(i))["node"]

    def proxy(self, i=1, actor=ADMIN):
        self.node(i)
        r = self.call(actor, "POST", "/proxies/import", scope="public" if actor == ADMIN else "private",
                      rows=[dict(self.endpoint(i), username="usr", password=SECRET)])
        proxy = r["items"][0]["id"]
        return self.s.set_proxy_health(proxy, f"203.0.113.{i}", "JP")["id"]

    def profile(self, proxy_id, actor=LI, **extra):
        return self.call(actor, "POST", "/profiles", name="身份", country="JP", ip_mode="existing",
                         proxy_id=proxy_id, **extra)["profile"]

    def test_import_is_per_row_authorized_and_encrypted(self):
        for i in range(1, 4):
            self.node(i)
        csv = "name,country,host,port,username,password\n" + "\n".join(
            f"东京{i},JP,192.0.2.{i},8080,alice,{SECRET}" for i in [1, 2, 3, 3, 33])
        self.fails(403, LI, "POST", "/proxies/import", scope="public", text=csv)
        prev = self.call(LI, "POST", "/proxies/preview", scope="private", text=csv)
        self.assertEqual(prev["counts"], dict(valid=3, duplicate=1, error=1, imported=0))
        self.assertFalse(self.items(LI, "/proxies"))
        saved = self.call(LI, "POST", "/proxies/import", scope="private", text=csv)
        self.assertEqual(saved["counts"], dict(valid=0, duplicate=1, error=1, imported=3))
        self.assertEqual(self.call(ADMIN, "POST", "/proxies/import", scope="public", text=csv)["counts"]["imported"], 0)
        self.assertEqual(len(self.items(ADMIN, "/proxies")), 3)
        self.assertEqual(self.items(YU, "/proxies"), [])
        self.assertEqual(self.items(OTHER, "/proxies"), [])
        self.assertNotIn(SECRET, json.dumps([prev, saved, self.items(LI, "/proxies"), self.items(ADMIN, "/audit")]))
        self.assertNotIn(SECRET.encode(), self.s.file.read_bytes())
        proxy = saved["items"][0]["id"]
        self.assertEqual(Store(self.root).proxy_config(LI, proxy)["password"], SECRET)
        self.fails(404, YU, "GET", f"/proxies/{proxy}")
        self.fails(403, LI, "PATCH", f"/proxies/{proxy}", max_bindings=5)
        self.fails(404, YU, "POST", "/profiles", name="X", country="JP", proxy_id=proxy)
        self.fails(403, LI, "GET", "/audit")

    def test_restrict_proxy_targets_and_owner(self):
        self.fails(403, LI, "POST", "/nodes", **self.endpoint(1))
        for host in ("169.254.169.254", "10.0.0.1", "::1", "127.0.0.1", "localhost",
                     "::ffff:127.0.0.1", "0.0.0.0", "ff00::1"):
            self.fails(400, ADMIN, "POST", "/nodes", **dict(self.endpoint(1), host=host))
        p1, p2 = self.proxy(1), self.proxy(2, YU)
        person = self.profile(p1, owner_id=YU["id"])
        path = "/profiles/" + person["id"]
        self.assertEqual(person["owner_id"], LI["id"])
        self.assertEqual(self.items(YU, "/profiles"), [])
        self.assertEqual(self.items(OTHER, "/profiles"), [])
        for who in (OTHER, YU):
            self.fails(404, who, "GET", path)
            self.fails(404, who, "POST", path + "/start")
            self.fails(404, who, "PATCH", path, name="xx")
        self.fails(404, ADMIN, "PATCH", path, proxy_id=p2)
        self.assertEqual(self.call(ADMIN, "GET", path)["profile"]["owner_id"], LI["id"])
        self.assertNotIn("secret", self.items(YU, "/proxies")[0])

    def test_public_auth_requires_https_and_respects_registered_protocol(self):
        # Synthetic addresses for validation only. No sockets are opened.
        for protocol, port in (("http", 8080), ("https", 8443)):
            node = dict(name="测试", country="JP", host="1.1.1.1", port=port, protocol=protocol)
            self.call(ADMIN, "POST", "/nodes", **node)
            row = dict(node, username="user", password=SECRET)
            imported = self.call(LI, "POST", "/proxies/import", rows=[row])["items"][0]
            if protocol == "http":
                self.assertEqual(imported["status"], "error")
                self.assertNotIn(SECRET, str(imported))
            else:
                self.assertEqual(imported["status"], "imported")
                self.assertEqual(self.s.proxy_config(LI, imported["id"])["protocol"], "https")

    def test_health_recheck_and_country(self):
        proxy = self.proxy()
        for ip, cc, err, state in (("", "", SECRET, "error"), ("203.0.113.2", "", "", "unknown"),
                                   ("203.0.113.2", "DE", "", "mismatch"), ("203.0.113.2", "JP", "", "changed")):
            r = self.s.set_proxy_health(proxy, ip, cc, err)
            self.assertEqual(r["health"], state)
            self.assertFalse(r["available"])
            self.fails(409, LI, "POST", "/profiles", name="A", country="JP", proxy_id=proxy)
        self.fails(409, ADMIN, "PATCH", "/proxies/" + proxy, accept_ip="203.0.113.99")
        self.call(ADMIN, "PATCH", "/proxies/" + proxy, accept_ip="203.0.113.2")
        self.fails(409, LI, "POST", "/profiles", name="A", country="US", proxy_id=proxy)
        self.assertEqual(self.profile(proxy)["exit_ip"], "203.0.113.2")
        self.assertTrue(self.s.set_proxy_health(self.proxy(3), "203.0.113.2", "JP")["duplicate_ip"])

    def test_confirmed_exit_drift_targets_only_affected_profiles(self):
        for i, cc, health in [(1, "DE", "mismatch"), (2, "JP", "changed")]:
            with self.subTest(health=health):
                proxy = self.proxy(i)
                self.call(ADMIN, "PATCH", "/proxies/" + proxy, max_bindings=4)
                active, starting, lost, stopped = [self.profile(proxy)["id"] for _ in range(4)]
                other = self.profile(self.proxy(i + 10))["id"]
                for pid in (active, starting, lost, other):
                    self.call(LI, "POST", f"/profiles/{pid}/start")
                self.s.set_runtime(active, "running")
                self.s.set_runtime(other, "running")
                self.s.set_runtime(lost, "unknown", "节点待核实")
                before = {p["id"]: p for p in self.s.profiles_for_runtime()}
                for country, error in [("", ""), ("DE", "timeout")]:
                    self.s.set_proxy_health(proxy, "203.0.113.99", country, error)
                    self.assertEqual({p["id"]: p["desired"] for p in self.s.profiles_for_runtime()},
                                     {pid: p["desired"] for pid, p in before.items()})
                for _ in range(2):  # repeat observations must not create more stop requests
                    observed = self.s.set_proxy_health(proxy, "203.0.113.99", cc)
                    self.assertEqual(observed["health"], health)
                    self.assertEqual(observed["bound_count"], 4)
                after = {p["id"]: p for p in self.s.profiles_for_runtime()}
                for pid in (active, starting, lost):
                    self.assertEqual(after[pid]["desired"], "stopped")
                    self.assertEqual(after[pid]["state"], "unknown" if pid == lost else "stopping")
                    self.assertEqual(after[pid]["version"], before[pid]["version"] + 1)
                    self.assertEqual(after[pid]["proxy_id"], proxy)
                self.assertEqual(after[lost]["detail"], "节点待核实")
                self.assertEqual(after[stopped]["version"], before[stopped]["version"])
                self.assertEqual(after[other], before[other])
                audit = [r["target"] for r in self.items(ADMIN, "/audit")
                         if r["action"] == "profile.proxy_stop" and r["detail"] == f"{health}:{proxy}"]
                self.assertCountEqual(audit, [active, starting, lost])

    def test_last_slot_is_atomic_and_stopped_still_bound(self):
        proxy = self.proxy()
        def enter(actor):
            try:
                return self.profile(proxy, actor)
            except DomainError as exc:
                return exc.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(enter, [LI, YU]))
        self.assertEqual(result.count(409), 1)
        self.call(ADMIN, "PATCH", "/proxies/" + proxy, max_bindings=3)
        self.profile(proxy, LI)
        self.profile(proxy, YU)
        self.call(ADMIN, "PATCH", "/proxies/" + proxy, max_bindings=1)
        self.assertEqual(self.items(ADMIN, "/proxies")[0]["bound_count"], 3)
        self.assertEqual(enter(LI), 409)

    def test_firefox_defaults_cover_existing_exit_and_request_but_not_failed_create(self):
        from features.browser_identities.runtime import Runtime
        template = self.s.firefox_template
        template.parent.mkdir()
        template.write_text("sha256:" + "3" * 64)
        runtime = Runtime(template.parent)
        a = self.profile(self.proxy(), request_id="bound")
        b = self.call(LI, "POST", "/profiles", name="wait", country="JP",
                      ip_mode="new", request_id="waiting")["profile"]
        self.fails(409, LI, "POST", "/profiles", name="full", country="JP", proxy_id=a["proxy_id"])
        self.assertTrue(runtime.is_firefox_pilot(a["id"]) and runtime.is_firefox_pilot(b["id"]))
        self.assertEqual(len(list(template.parent.glob("*/native-firefox.image"))), 2)
        template.write_text("invalid")
        self.fails(503, LI, "POST", "/profiles", name="invalid", country="JP")
        self.assertEqual(len(self.items(LI, "/profiles")), 2)

    def test_fixed_ua_concurrent_create_and_replay(self):
        def create(i):
            return self.call((LI, YU, OTHER)[i % 3], "POST", "/profiles",
                             name=f"test{i}", country="JP", ua="", request_id=f"ua-{i}")["profile"]
        with ThreadPoolExecutor(max_workers=8) as pool:
            profiles = list(pool.map(create, range(48)))
        self.assertEqual(len({p["ua"] for p in profiles}), len(profiles))
        for profile in profiles:
            self.assertIn("Linux x86_64", profile["ua"])
            self.assertRegex(profile["ua"], r" Chrome/\d+\.0\.\d+\.\d+ Safari/537\.36$")
        first = profiles[0]
        self.assertEqual(first, create(0))
        path = "/profiles/" + first["id"]
        for ua in ("", first["ua"]):
            self.assertEqual(first["ua"], self.call(LI, "PATCH", path, name="改名", ua=ua)["profile"]["ua"])
        self.fails(409, LI, "PATCH", path, ua=profiles[1]["ua"])
        self.assertEqual(first["ua"], Store(self.root).dispatch(LI, "GET", path)["profile"]["ua"])

    def test_existing_profiles_get_one_assignment_and_keep_other_settings(self):
        a = self.profile(self.proxy(), idle_minutes=30)
        b = self.call(LI, "POST", "/profiles", name="草稿", country="DE")["profile"]
        c = self.call(YU, "POST", "/profiles", name="未绑定", country="GB")["profile"]
        d = self.call(YU, "POST", "/profiles", name="原配置", country="JP")["profile"]
        with self.s._db(write=True) as db:
            db.execute("UPDATE profiles SET ua='' WHERE id<>?", (d["id"],))
            db.execute("UPDATE profiles SET ua='existing-custom' WHERE id=?", (d["id"],))
        before = {p["id"]:p for p in self.items(ADMIN, "/profiles")}
        self.s = Store(self.root)
        self.assertEqual(self.s.assign_missing_uas(), 3)
        after = {p["id"]:p for p in self.items(ADMIN, "/profiles")}
        self.assertEqual(before[d["id"]], after[d["id"]])
        for p in (a, b, c):
            row = after[p["id"]]
            self.assertTrue(row["ua"])
            self.assertEqual(row, dict(before[p["id"]], ua=row["ua"], updated_at=row["updated_at"],
                                       version=p["version"] + 1))
        self.assertEqual(len({p["ua"] for p in after.values()}), 4)
        self.s = Store(self.root)
        self.assertEqual(self.s.assign_missing_uas(), 0)
        self.assertEqual(after, {p["id"]:p for p in self.items(ADMIN, "/profiles")})
        self.assertEqual(sum(e["action"] == "profile.ua_assign" for e in self.items(ADMIN, "/audit")), 3)

    def test_ua_exhaustion_does_not_reuse_or_invalidate_existing_profiles(self):
        with patch("features.browser_identities.store._UA_GROUPS", (("only-value",),)):
            data = dict(name="first", country="US", request_id="once", ua="ignored-client-value")
            saved = self.call(LI, "POST", "/profiles", **data)
            self.assertEqual(saved["profile"]["ua"], "only-value")
            self.fails(409, YU, "POST", "/profiles", name="second", country="JP")
            self.assertEqual(self.call(LI, "POST", "/profiles", **data), saved)
            self.assertEqual(self.items(ADMIN, "/profiles"), [saved["profile"]])

    def test_pending_configuration_and_idle_version(self):
        a, b = self.proxy(), self.proxy(2)
        person = self.profile(a, idle_minutes=30)
        fixed = person["ua"]
        pid = person["id"]
        path = "/profiles/" + pid
        active = self.call(LI, "POST", path + "/start")["profile"]
        self.assertEqual(active["state"], "starting")
        self.assertEqual(self.call(LI, "POST", path + "/start")["profile"], active)
        self.s.set_runtime(pid, "running")
        self.fails(409, LI, "PATCH", path, ua="two", proxy_id=b)
        self.call(LI, "PATCH", path, proxy_id=b)
        self.assertFalse(self.s.idle_stop(pid, active["version"]))
        self.assertEqual(self.s.runtime_config(pid)[0]["ua"], fixed)
        self.assertEqual(self.s.runtime_config(pid)[1]["id"], a)
        self.assertEqual(self.s.runtime_config(pid)[1]["password"], SECRET)
        self.profile(b, YU)  # no reservation until confirmed stop
        version = self.call(LI, "GET", path)["profile"]["version"]
        self.assertTrue(self.s.idle_stop(pid, version))
        self.s.set_runtime(pid, "stopped")
        self.assertEqual(self.s.runtime_config(pid)[1]["id"], a)
        self.fails(409, LI, "POST", path + "/start")
        self.call(LI, "PATCH", path, discard_pending=True, idle_minutes=0)
        self.call(LI, "POST", path + "/start")
        current = self.s.set_runtime(pid, "running")
        self.assertFalse(self.s.idle_stop(pid, current["version"]))
        self.call(ADMIN, "PATCH", "/proxies/" + b, max_bindings=2)
        self.call(LI, "PATCH", path, proxy_id=b)
        self.call(LI, "POST", path + "/stop")
        self.assertEqual(self.s.runtime_config(pid)[1]["id"], a)
        self.s.set_runtime(pid, "stopped")
        self.assertEqual(self.s.runtime_config(pid)[0]["ua"], fixed)
        self.assertEqual(self.call(LI, "POST", path + "/start")["profile"]["ua"], fixed)
        self.assertEqual(self.s.runtime_config(pid)[1]["id"], b)
        self.assertEqual(self.items(ADMIN, "/proxies")[0]["bound_count"], 0)

    def test_no_node_no_approval_no_fallback_and_request_replay(self):
        args = dict(name="频道", country="JP", ip_mode="new", request_id="request-001")
        self.fails(409, LI, "POST", "/profiles", **args)
        self.assertEqual(self.items(ADMIN, "/ip-requests"), [])
        self.assertEqual(self.items(LI, "/profiles"), [])
        node = self.node()
        first = self.call(LI, "POST", "/profiles", **args)
        req = first["request"]
        self.assertEqual(req["status"], "pending")
        self.assertEqual(first, self.call(LI, "POST", "/profiles", **args))
        self.fails(409, LI, "POST", "/profiles", **dict(args, country="KR"))
        self.assertEqual(self.items(YU, "/ip-requests"), [])
        path = "/ip-requests/" + req["id"] + "/decision"
        person = "/profiles/" + first["profile"]["id"]
        self.fails(403, LI, "POST", path, decision="approve")
        self.fails(404, OTHER, "POST", path, decision="approve")
        self.fails(409, LI, "PATCH", person, country="US")
        self.call(ADMIN, "POST", path, decision="reject", reason="核对")
        self.call(ADMIN, "PATCH", "/nodes/" + node["id"], enabled=False)
        self.fails(409, LI, "PATCH", person, ip_mode="new", request_id="request-002")
        self.call(ADMIN, "PATCH", "/nodes/" + node["id"], enabled=True)
        self.assertEqual(len(self.items(ADMIN, "/ip-requests")), 1)
        req2 = self.call(LI, "PATCH", person, ip_mode="new", request_id="request-002")["request"]
        self.assertNotEqual(req["id"], req2["id"])
        self.assertEqual(req2["status"], "pending")
        path = "/ip-requests/" + req2["id"] + "/decision"
        self.call(ADMIN, "POST", path, decision="approve")
        self.call(ADMIN, "POST", path, decision="approve")
        self.fails(409, ADMIN, "POST", path, decision="reject")
        self.assertEqual(sum(r["action"] == "ip.approved" for r in self.items(ADMIN, "/audit")), 1)
        self.assertEqual(self.call(LI, "GET", person)["profile"]["state"], "unassigned")
        self.assertEqual(self.items(ADMIN, "/proxies"), [])
        self.fails(400, LI, "POST", person + "/start")

    def test_new_request_prefers_free_same_country_endpoint(self):
        self.proxy(1)
        second = self.node(2)
        request = self.call(LI, "POST", "/profiles", name="更多", country="JP",
                            request_id="spare", ip_mode="new")["request"]
        self.assertEqual(request["node_id"], second["id"])
        self.assertEqual(self.items(ADMIN, "/proxies")[0]["bound_count"], 0)

    def test_unknown_instance_and_cancel(self):
        p = self.profile(self.proxy())
        path = "/profiles/" + p["id"]
        self.call(LI, "POST", path + "/start")
        self.s.set_runtime(p["id"], "unknown", "http://u:pass@abc")
        self.assertNotIn("pass", self.call(LI, "GET", path)["profile"]["detail"])
        self.fails(409, LI, "POST", path + "/start")
        self.fails(409, LI, "PATCH", path, ip_mode="draft")
        self.assertEqual(self.call(LI, "POST", path + "/stop")["profile"]["state"], "unknown")
        req = self.call(LI, "POST", "/profiles", name="other", country="JP",
                        request_id="new", ip_mode="new")["request"]
        self.call(LI, "POST", "/ip-requests/" + req["id"] + "/cancel")
        self.fails(409, ADMIN, "POST", "/ip-requests/" + req["id"] + "/decision", decision="approve")


if __name__ == "__main__":
    unittest.main()
