import time
import unittest
from urllib.parse import urlsplit
from named import issue, verify, OSS

class Link(unittest.TestCase):
    def test_named(self):
        key=b"k"*32
        path="/episode-videos/123/origin/aaa-bbb.mp4"
        item=dict(name="中文 ? I'm",cid="414",number=1,url="https://"+OSS+path)
        now=int(time.time())
        uri=urlsplit(issue(item,key,now+300)).path
        self.assertEqual(verify(uri,key),(path,"中文 _ I'm_414_EP001.mp4"))
        for bad in (uri.replace("EP001","EP002"),uri.replace("123/","321/"),urlsplit(issue(item,key,now-1)).path):
            self.assertIsNone(verify(bad,key))
        self.assertFalse(issue(dict(item,url="https://example.org"+path),key,now+300))
