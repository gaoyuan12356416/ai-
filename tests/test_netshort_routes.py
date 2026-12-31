"""Loopback integration with a fake Feishu topbar and no external network."""
import http.client
import json
import tempfile
import threading
import unittest

from features.netshort.server import Handler, Server, authenticate, ORIGIN
from features.netshort.service import Service


class RouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = Server(("127.0.0.1", 0), Handler)
        cls.app.service = Service(cls.tmp.name, {})
        def auth(cookie):
            if not cookie:
                return authenticate(cookie)
            return dict(user_id="operator", tenant_key="team", is_admin=cookie=="scope=admin",
                        permissions={"netshort_library":cookie=="scope=library",
                                     "netshort_report":cookie=="scope=report"})
        cls.app.auth = auth
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.app.server_close()
        cls.tmp.cleanup()

    def request(self, route, cookie="", data=None, origin=ORIGIN):
        conn = http.client.HTTPConnection(*self.app.server_address, timeout=3)
        try:
            headers = {"Cookie":cookie, "Content-Type":"application/json", "Origin":origin}
            conn.request("GET" if data is None else "POST", "/api/netshort/"+route,
                         None if data is None else json.dumps(data), headers)
            response = conn.getresponse()
            self.assertIn("no-store",response.getheader("Cache-Control"))
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_cookie_grants_and_snapshots(self):
        self.assertEqual(self.request("orders")[0],401)
        self.assertEqual(self.request("status","scope=none")[0],403)
        self.assertEqual(self.request("summary","scope=report")[0],403)
        self.assertEqual(self.request("catalog","scope=report")[0],403)
        self.assertEqual(self.request("orders","scope=library")[0],403)
        code, page = self.request("catalog","scope=library")
        self.assertEqual(set(page.pop("boards")), {"trending","recommended","new"})
        self.assertEqual((code,page),(200,{"list":[],"total":0}))
        self.assertEqual(self.request("catalog?board=trending","scope=report")[0],403)
        self.assertEqual(self.request("catalog?board=bad","scope=library")[0],400)
        self.assertEqual(self.request("catalog?board=new","scope=library")[1]["total"],0)
        self.assertEqual(self.request("orders?board=new","scope=report")[0],400)
        self.assertFalse(self.request("status","scope=admin")[1]["configured"])

    def test_mutations(self):
        self.assertEqual(self.request("links","scope=admin",{},origin="https://elsewhere.invalid")[0],403)
        self.assertEqual(self.request("sync","scope=library",{"kind":"catalog"})[0],403)
        self.assertEqual(self.request("sync","scope=admin",{"kind":"catalog"})[0],503)
        self.assertEqual(self.request("orders?size=10&size=2","scope=admin")[0],400)
        self.assertEqual(self.request("links","scope=admin",{"requestId":"one","linkType":2,"channelNo":"test"})[0],503)
        self.assertEqual(self.request("link?requestId=one","scope=admin")[0],404)
