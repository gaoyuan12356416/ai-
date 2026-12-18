import concurrent.futures
import json
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

from features import vividdrama_library as library


def episode(n=1, **args):
    item = dict(id=f"{n:032x}", cid="425", name="A drama", language="en", country="",
                series="425", audio=0, number=n, version="abc", cover="https://cdn.example/cover",
                description="What's next?\n第二行", filename=f"{n:04}.mp4",
                created="2026-12-17 01:23:45", updated="2026-12-18 01:23:45")
    item.update(args)
    return item


def encoded(*items):
    return [[json.dumps(v,ensure_ascii=False).encode().hex()] for v in items]


class TestLibrary(unittest.TestCase):
    def setUp(self):
        self.result = None
        self.queries = []
        self.actor = {"user_id": "user", "tenant_key": "tenant"}
        self.grant = True
        self.nav = True
        self.app = dict(load_session=lambda _: self.actor, SESSION_COOKIE_NAME="session",
                        has_module_permission=lambda user,k: self.grant and k==library.MODULE,
                        navigation_item_access=lambda user,k,tree: {"allowed": self.nav and k==library.KEY},
                        load_navigation_config=lambda: [],ad_control_run_mysql=self.read,
                        MYSQL_PORT="63350", json_response=self.response)
        patched = patch.object(library, "CATALOG", library.Catalog())
        patched.start()
        self.addCleanup(patched.stop)

    def _cookies(self):
        return {"session": "fake"}

    def read(self, stmt, **opts):
        self.assertTrue(opts["via_stdin"])
        self.assertIn("app_id=3620",stmt)
        self.assertIn("sub_number>0",stmt)
        self.queries.append(stmt)
        if "id IN (" in stmt:
            return encoded(episode(url="https://example.test/movie.mp4"),
                           episode(2,url="javascript:alert(1)"))
        return encoded(episode())

    def response(self, handler, status, data, no_store):
        self.assertTrue(no_store)
        self.result = (status,data)

    def request(self, suffix):
        library.dispatch(self,urlparse("/api/vividdrama/"+suffix),self.app)
        return self.result

    def test_every_route_checks_cookie_and_grant_before_cache(self):
        self.assertEqual(self.request("catalog")[0],200)
        for suffix in ("catalog", "sources?ids="+"1"*32):
            self.actor = None
            self.assertEqual(self.request(suffix)[0],401)
            self.actor={"auth_type":"api_token","user_id":"1","tenant_key":"test"}
            self.assertEqual(self.request(suffix)[0],401)
            self.actor.pop("auth_type")
            self.grant=False
            self.assertEqual(self.request(suffix)[0],403)
            self.grant=True
            self.nav=False
            self.assertEqual(self.request(suffix)[0],403)
            self.nav=True
        self.assertEqual(len(self.queries),1)

    def test_catalog_groups_by_real_episode_and_variant(self):
        data=library.build_catalog([episode(i) for i in range(1,22)] + [
            episode(1,id="b"*32), episode(1,id="c"*32,language="es"),
            episode(1,id="d"*32,version="other")])
        a,b=data["items"]
        self.assertEqual((a["count"],len(a["episodes"]),b["count"]),(21,22,1))
        self.assertNotEqual(a["key"],b["key"])
        self.assertEqual(a["episodes"][-1]["number"],21)

    def test_scope_and_url_filter(self):
        for path in ["catalog?app_id=1479", "sources?ids=1%27", "sources?ids="+"a"*32+"&app_id=1479"]:
            self.assertEqual(self.request(path)[0],400)
        self.assertFalse(self.queries)
        data=self.request("catalog")[1]
        self.assertNotIn('"url"', json.dumps(data))
        self.assertEqual(data["items"][0]["description"],episode()["description"])
        ids=",".join(episode(n)["id"] for n in (1,2))
        result=self.request("sources?ids="+ids)[1]
        self.assertEqual(len(result["items"]),1)
        self.assertEqual(result["items"][0]["filename"],"0001.mp4")
        self.app["MYSQL_PORT"]="63353"
        self.assertEqual(self.request("catalog")[0],503)

    def test_coalescing_and_refresh(self):
        start, release = threading.Event(),threading.Event()
        def query(stmt,**opts):
            start.set()
            release.wait(timeout=3)
            return self.read(stmt,**opts)
        with concurrent.futures.ThreadPoolExecutor(4) as executor:
            jobs=[executor.submit(library.CATALOG.read,query) for _ in range(4)]
            start.wait(timeout=2)
            release.set()
            self.assertTrue(all(len(job.result()["items"])==1 for job in jobs))
        self.request("catalog")
        self.assertEqual(len(self.queries),1)
        self.request("catalog?refresh=1")
        self.assertEqual(len(self.queries),2)

    def test_saved_navigation_setting_preserved(self):
        groups=library.ensure_navigation([{"key":"partner_libraries","items":[{"key":"existing"}]}])
        groups[0]["items"][-1]["enabled"]=False
        library.ensure_navigation(groups)
        self.assertEqual(len(groups[0]["items"]),2)
        self.assertFalse(groups[0]["items"][-1]["enabled"])
