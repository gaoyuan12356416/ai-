"""Exercise the report HTTP boundary with synthetic identities and MP4 byte ranges."""
from contextlib import nullcontext
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import threading
import unittest
from unittest.mock import Mock, patch

import playback
from preview import PreviewError, StopBatch
from webapp import BASE, Handler


class Playback(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1',0), Handler)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.stub('webapp.authorize',side_effect=self.authorize)
        self.stub('playback.selection',return_value=(b'key',1,'12345','','67890'))
        self.stub('playback.Reader')
        self.variants = self.stub('playback.preview', return_value=[
            ('67890','HD','https://video.fbcdn.net/hd.mp4',5),
            ('67890','SD','https://video.fbcdn.net/sd.mp4',5)])
        self.size = self.stub('playback.media_size',return_value=100)
        self.source = self.stub('playback.requests.get')
        self.addCleanup(playback._sources.clear)

    def stub(self, target, **opts):
        p = patch(target,**opts)
        self.addCleanup(p.stop)
        return p.start()

    @staticmethod
    def authorize(cookie, *, membership, actor):
        if not cookie:
            return 401
        if cookie=='revoked':
            return 403
        actor.update(tenant_key='org',user_id=cookie)
        return 200

    def call(self, method, path='preview', cookie='alice', **extra):
        conn = HTTPConnection(*self.server.server_address,timeout=4)
        try:
            conn.request(method,BASE+path,body='{}' if method=='POST' else None,
                         headers={'Cookie':cookie,'Content-Type':'application/json',**extra})
            res = conn.getresponse()
            return res.status, res.headers, res.read()
        finally:
            conn.close()

    def open(self):
        status,_,body = self.call('POST')
        self.assertEqual(status,200)
        self.assertNotIn(b'fbcdn',body)
        data = json.loads(body)
        self.assertEqual(set(data),{'id','quality'})
        return 'preview?id='+data['id']

    def test_scope_and_expiry(self):
        self.assertEqual(self.call('POST',cookie='')[0],401)
        self.assertEqual(self.call('POST',**{'Sec-Fetch-Site':'cross-site'})[0],403)
        self.variants.assert_not_called()
        url = self.open()
        for cookie,code in (('',401),('revoked',403),('bob',404)):
            self.assertEqual(self.call('GET',url,cookie)[0],code)
        self.assertEqual(self.call('GET',url,**{'Sec-Fetch-Site':'cross-site'})[0],403)
        with patch('playback.time.monotonic',return_value=10**12):
            self.assertEqual(self.call('GET',url)[0],404)
        self.source.assert_not_called()

    def test_inline_seek_and_header_integrity(self):
        url = self.open()
        self.assertEqual(self.call('HEAD',url)[0],200)
        self.source.assert_not_called()
        for header,interval in [('bytes=0-1','0-1'),('bytes=65-','65-99'),('bytes=-7','93-99'),('bytes=90-150','90-99')]:
            first,last = map(int,interval.split('-'))
            body = bytes(range(first,last+1))
            expected = 'bytes '+interval+'/100'
            src = Mock(status_code=206,headers={'Content-Length':str(len(body)),
                        'Content-Type':'video/mp4','Content-Range':expected})
            src.iter_content.return_value = [body]
            self.source.return_value = nullcontext(src)
            status,headers,result = self.call('GET',url,Range=header)
            self.assertEqual((status,headers['Content-Range'],result),(206,expected,body))
            self.assertEqual(headers['Content-Disposition'],'inline')
            self.assertEqual(headers['Accept-Ranges'],'bytes')
            self.assertIn('no-store',headers['Cache-Control'])
            opts = self.source.call_args.kwargs
            self.assertEqual(opts['headers']['Range'],'bytes='+interval)
            self.assertFalse(opts['allow_redirects'])
        src.headers['Content-Range']='bytes 0-9/100'
        self.assertEqual(self.call('GET',url,Range='bytes=90-')[0],502)
        for header in ('bytes=1-2,5-6','bytes=100-','bytes=-0','bytes=3-1'):
            self.assertEqual(self.call('GET',url,Range=header)[0],416)

    def test_fallback_and_quota(self):
        self.size.side_effect = [PreviewError('unavailable'),100]
        self.assertEqual(json.loads(self.call('POST')[2])['quality'],'SD')
        self.size.side_effect = StopBatch('quota')
        self.assertEqual(self.call('POST')[0],429)
        self.assertEqual(self.size.call_count,3)
        self.variants.side_effect = PreviewError('private upstream error')
        status,_,body = self.call('POST')
        self.assertEqual(status,409)
        self.assertNotIn(b'private upstream',body)
