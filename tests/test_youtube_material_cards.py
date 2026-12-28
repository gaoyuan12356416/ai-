import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from unittest.mock import Mock, patch

from features.youtube_auto_publish.material_cards import ROUTE, authorize, make_handler
from features.youtube_auto_publish.card_filter import CardFilter
from features.youtube_auto_publish.source import MaterialSource
from features.youtube_auto_publish.templates import WorkflowError


class CardRoutes(unittest.TestCase):
    def setUp(self):
        self.source = Mock()
        self.source.list.return_value = {'configured': True, 'items': [], 'uploaders': []}
        def auth(headers):
            if headers.get('Cookie') != 'valid-session':
                raise WorkflowError('permission_denied', 'denied', 403)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.source, auth))
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)

    def test_permission_denial_never_reads_catalog(self):
        with self.assertRaises(HTTPError) as ctx:
            urlopen(self.url + ROUTE)
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()
        self.source.list.assert_not_called()

    def test_only_authenticated_cards_and_filters(self):
        req = Request(self.url + ROUTE + '?search=example&uploader_id=947&refresh=1', headers={'Cookie': 'valid-session'})
        with urlopen(req) as response:
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            self.assertTrue(json.load(response)['ok'])
        self.source.list.assert_called_once_with('example', uploader_id='947', refresh=True, compact=True)

    def test_picker_preserves_case_and_entire_list(self):
        ids = ['Aa_1', 'aA_1'] + ['Ab-%d' % n for n in range(70)]
        query = urlencode({'content_ids': 'Aa_1， aA_1,\t' + ' '.join(ids), 'uploader_id': '25', 'before': '900'})
        with urlopen(Request(self.url + ROUTE + '?' + query, headers={'Cookie':'valid-session'})) as response:
            self.assertTrue(json.load(response)['ok'])
        options = self.source.list.call_args.kwargs
        self.assertEqual(options['picker'], CardFilter('content_ids', tuple(sorted(ids)), '900'))
        self.assertEqual(options['uploader_id'], '25')

    def test_invalid_filter_never_becomes_unfiltered(self):
        for params in ({'resource_ids': '10,20 OR 1=1'}, {'content_ids': ' ,  ，'}, {'picker':'1','before':'-1'}):
            with self.assertRaises(HTTPError) as ctx:
                urlopen(Request(self.url + ROUTE + '?' + urlencode(params), headers={'Cookie':'valid-session'}))
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
        self.source.list.assert_not_called()

    def test_auth_delegates_cookie_and_fails_closed(self):
        with patch('features.youtube_auto_publish.material_cards.HTTPConnection') as cls:
            conn = cls.return_value
            response = conn.getresponse.return_value
            for status, body, expected in ((200, b'{"source":{"configured":true}}', None),
                                           (401, b'{}', 401), (403, b'{}', 403),
                                           (302, b'{}', 503), (200, b'{}', 503),
                                           (503, b'{}', 503)):
                response.status = status
                response.read.return_value = body
                if expected:
                    with self.assertRaises(WorkflowError) as ctx:
                        authorize({'Cookie': 'valid-session'})
                    self.assertEqual(ctx.exception.status, expected)
                else:
                    authorize({'Cookie': 'valid-session'})
            args, kwargs = conn.request.call_args
            self.assertEqual(args[:2], ('GET', '/api/youtube-auto-publish/bootstrap?include_channels=0'))
            self.assertEqual(kwargs['headers']['Cookie'], 'valid-session')


class PickerPages(unittest.TestCase):
    def test_catalog_and_pagination_are_scoped_to_filters(self):
        def row(mid):
            obj = dict(id=str(mid), url='https://ai.yingliangads.com/a.mp4', resource_id='123')
            return (json.dumps(obj).encode().hex(),)
        query = Mock(side_effect=[[row(i) for i in range(201,100,-1)], [row(101)], [row(7)]])
        source = MaterialSource('', query)
        source.configuration = lambda: ('SELECT videos', {'configured': True})
        source._read_uploaders = lambda sql: []
        def read(**params):
            return source.list(picker=CardFilter.parse({k:[v] for k,v in params.items()}),
                               uploader_id='25',compact=True)
        page = read(resource_ids='123，456 123')
        self.assertEqual(len(page['items']),100)
        self.assertEqual(page['items'][0]['resource_id'],'123')
        self.assertEqual(page['next_before'],'102')
        sql = query.call_args.args[0]
        self.assertIn("BINARY series_code IN ('123','456')",sql)
        self.assertIn('pool.app_id=req.app_id',sql)
        self.assertIn('pool.uploader_id=25',sql)
        self.assertEqual(page,read(resource_ids='456 123'))
        self.assertEqual(query.call_count,1)
        page = read(resource_ids='123,456',before='102')
        self.assertIn('pool.id < 102',query.call_args.args[0])
        self.assertNotIn('next_before',page)
        self.assertEqual(read(content_ids='aB1 Ab1')['items'][0]['id'],'7')
        self.assertIn('BINARY pool.content_id=BINARY req.cid',query.call_args.args[0])

    def test_original_source_uses_tag_and_formal_uses_content_id(self):
        scope = CardFilter.parse({'content_ids':['aB_3, Xyz']})
        self.assertIn('k.tag_name=req.cid',scope.table('SELECT original', True))
        self.assertIn('k.data_source_id=req.cid',scope.table('SELECT formal', False))


if __name__ == '__main__':
    unittest.main()
