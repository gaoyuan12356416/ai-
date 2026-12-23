"""Local HTTP checks with a disposable database and a stub for the real topbar service."""
import copy
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import layout_server as app


def payload(base=0, label="社媒运营"):
    return {"baseVersion": base, "layout": {"groups": [
        {"key": "facebook_platform", "label": label, "items": [
            {"key": "fbPageManagement", "description": "", "hidden": True},
            {"key": "custom_abc", "label": "工具", "custom": True, "href": "/tools?q=1#start"}
        ]}
    ]}}


class TestLayout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "layout.sqlite3"
        self.server = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.addCleanup(self.server.server_close)
        self.server.store = app.LayoutStore(self.path)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        mock = patch.object(app.http.client, "HTTPConnection")
        self.upstream = mock.start()
        self.addCleanup(mock.stop)
        self.connection = self.upstream.return_value
        self.response = self.connection.getresponse.return_value
        self.response.status = 200
        self.login("admin")

    def login(self, role, permissions=None):
        user = {"role": role, "user_id": role, "is_admin": role == "admin",
                "permissions": permissions or {}, "name": "编辑者" if role == "admin" else "普通用户"}
        self.response.read.return_value = json.dumps({"authenticated": True, "user": user})

    def api(self, data=None, path=app.ADMIN, status=200, headers=None):
        request_headers = {"Cookie": "test=mock", "Content-Type": "application/json", "Origin": app.ORIGIN}
        request_headers.update(headers or {})
        body = data if data is None or isinstance(data, bytes) else json.dumps(data).encode()
        with closing(HTTPConnection(*self.server.server_address, timeout=4)) as client:
            client.request("GET" if data is None else "POST", path, body, request_headers)
            response = client.getresponse()
            result = json.loads(response.read())
            self.assertEqual(status, response.status, result)
            self.assertIn("no-store", response.getheader("Cache-Control"))
            if status != 200:
                self.assertEqual(set(result), {"error"})
                self.assertNotIn("test=mock", result["error"])
            return result

    def test_main_api_cookie_only(self):
        self.api(path=app.UI, status=401, headers={"Cookie": "", "Authorization": "Bearer ignored"})
        self.upstream.assert_not_called()
        self.api(path=app.UI, headers={"Authorization": "Bearer ignored", "X-API-Token": "ignored"})
        self.upstream.assert_called_once_with("127.0.0.1", 8787, timeout=4)
        self.connection.request.assert_called_once_with("GET", "/api/ui/topbar", headers={"Cookie": "test=mock"})
        self.response.read.return_value = b'{"authenticated":false,"user":{"is_admin":true}}'
        self.api(payload(), status=401)
        self.response.read.return_value = b'{"authenticated":true,"user":null}'
        self.api(path=app.UI, status=401)
        self.response.status = 500
        self.api(payload(), status=503)
        self.response.status = 200
        self.login("user")
        self.api(status=403)
        self.api(payload(), status=403)
        self.api(path=app.UI + "?version=1", status=400)
        self.assertEqual(self.api(path=app.UI), {"version": 0, "layout": None, "updatedAt": None})

    def test_same_origin_and_json(self):
        for origin in ("", "null", "http://ai.yingliangads.com", app.ORIGIN + ".invalid"):
            self.api(payload(), status=403, headers={"Origin": origin, "Referer": app.ORIGIN + "/"})
        self.assertTrue(app.same_origin({"Referer": app.ORIGIN + "/navigation.html"}))
        self.api(payload(), status=415, headers={"Content-Type": "text/plain"})
        self.api(payload(), path=app.UI, status=404)
        self.api(b"{", status=400)
        self.api(payload(), status=413, headers={"Content-Length": str(app.MAX_BYTES + 1)})
        self.assertEqual(self.api()["history"], [])

    def test_persist_retry_conflict_restore(self):
        self.assertEqual(self.api(), {"version": 0, "layout": None, "updatedAt": None, "history": []})
        before = payload()
        one = self.api(before)
        self.assertEqual(one["layout"], before["layout"])
        self.assertEqual(one["version"], 1)
        self.assertEqual(one["history"], [{"version": 1, "updatedAt": one["updatedAt"], "author": "编辑者"}])
        self.assertTrue(one["updatedAt"].endswith("Z"))
        self.assertEqual(self.api(before), one)
        self.assertEqual(self.api(payload(1)), one)
        self.api(payload(0, "并发改名"), status=409)
        two = self.api(payload(1, "新分组"))
        self.assertEqual(two["version"], 2)
        self.server.store = app.LayoutStore(self.path)
        self.assertEqual(self.api(), two)
        self.api(before, status=409)
        self.api(path=app.ADMIN + "?version=3", status=404)
        self.assertIsNone(self.api(path=app.ADMIN + "?version=0")["layout"])
        first = self.api(path=app.ADMIN + "?version=1")
        restored = self.api({"baseVersion": 2, "layout": first["layout"]})
        self.assertEqual(restored["version"], 3)
        self.assertEqual(restored["layout"], before["layout"])
        self.assertEqual(self.api(path=app.ADMIN + "?version=2")["layout"], two["layout"])

    def test_history_window(self):
        for index in range(22):
            self.api(payload(index, f"版{index}"))
        self.assertEqual([row["version"] for row in self.api()["history"]], list(range(22, 2, -1)))
        self.assertEqual(self.api(path=app.ADMIN + "?version=1")["layout"], payload(0, "版0")["layout"])

    def test_two_writers(self):
        barrier = threading.Barrier(2)

        def edit(key):
            barrier.wait(timeout=3)
            try:
                return self.server.store.save(payload(0, key), {"user_id": key})["version"]
            except app.Problem as issue:
                return issue.status

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(edit, ["a", "b"])), [1, 409])
        self.assertEqual(len(self.api()["history"]), 1)

    def test_layout_filter_preserves_existing_entries(self):
        data = payload()
        groups = data["layout"]["groups"]
        for i, restrictions in enumerate([{"adminOnly": True}, {"module": "other"}, {"hidden": True},
                                          {"module": "allowed"}]):
            group = {"key": "group_" + str(i), "label": "业务组", **restrictions, "items": [
                {"key": "default_" + str(i)},
                {"key": "custom_group_" + str(i), "custom": True, "label": "自建", "href": "/extra"}]}
            groups.append(group)
            groups[0]["items"].append({"key": "custom_item_" + str(i), "custom": True,
                                       "label": "自建", "href": "/other", **restrictions})
        self.api(data)
        self.assertEqual(self.api(path=app.UI)["layout"], data["layout"])
        self.login("user", {"allowed": True})
        result = self.api(path=app.UI)
        self.assertNotIn("history", result)
        items = [[item["key"] for item in group["items"]] for group in result["layout"]["groups"]]
        self.assertEqual(items, [["fbPageManagement", "custom_abc", "custom_item_3"],
                                 ["default_0"], ["default_1"], ["default_2"], ["default_3", "custom_group_3"]])
        self.login("admin")
        self.assertEqual(self.api()["layout"], data["layout"])

    def test_validation(self):
        for value in ("javascript:alert(1)", "data:text/html,foo", "//host/path", "/\\host",
                      "/test\n/x", "http://name:pwd@example.org", "https://user@host", "https://",
                      "https://example.org:98765", "https://[::1]invalid/", "https://%40host"):
            self.assertFalse(app.valid_link(value), value)
        for value in ("/menu.html?foo=1&b=2#x", "http://127.0.0.1:80/x", "https://example.org",
                      "https://[::1]:8080", "https://测试.中国/页面"):
            self.assertTrue(app.valid_link(value), value)
        for invalid in ({"key": "aaa", "href": "/bad"}, {"key": "key", "adminOnly": "false"},
                        {"key": "bad", "custom": True, "label": "Bad", "href": "/bad"},
                        {"key": "ok", "module": {"x": "Y"}}, {"key": "abc", "other": True}):
            data = payload()
            data["layout"]["groups"][0]["items"].append(invalid)
            self.api(data, status=400)
        data = payload()
        groups = data["layout"]["groups"]
        groups.append(copy.deepcopy(groups[0]))
        self.api(data, status=400)
        groups[1]["key"] = "other"
        self.api(data, status=400)
        self.api({"baseVersion": True, "layout": {"groups": []}}, status=400)
        self.api({"baseVersion": 0, "layout": {"groups": []}})
        self.assertEqual(self.api()["version"], 1)


if __name__ == "__main__":
    unittest.main()
