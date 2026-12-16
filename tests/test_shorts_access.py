"""Run the real permission and routing functions without starting the main API."""
import ast
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


class ShortsAccess(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tree = ast.parse((ROOT/'app.py').read_text(encoding='utf-8-sig'))
        constants = {'MODULE_PERMISSIONS','DEFAULT_USER_PERMISSIONS','ADMIN_PERMISSIONS'}
        methods = {'normalize_user_permissions','has_module_permission','navigation_item_access',
                   '_youtube_auto_actor','_dispatch_youtube_auto_publish'}
        nodes = [n for n in tree.body if isinstance(n,ast.Assign)
                 and getattr(n.targets[0],'id',None) in constants]
        nodes.extend(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name in methods)
        cls.ns = dict(re=re, SESSION_COOKIE_NAME='session', parse_json_text=lambda text,_:json.loads(text))
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'app.py','exec'), cls.ns)

    def setUp(self):
        self.config = json.loads((ROOT/'static/navigation.json').read_text(encoding='utf-8'))
        self.user = dict(user_id='100', tenant_key='t', role='user', permissions={})
        self.reply = Mock()
        self.ns.update(load_session=lambda _:self.user, load_navigation_config=lambda:self.config,
                       json_response=self.reply)
        self.handler = SimpleNamespace(_cookies=lambda:dict(session='fixture'),command='GET')
        self.handler._youtube_auto_actor = lambda key:self.ns['_youtube_auto_actor'](self.handler,key)

    def test_legacy_and_revocation(self):
        normalize = self.ns['normalize_user_permissions']
        self.assertFalse(normalize({})['youtube_shorts'])
        self.assertTrue(normalize('{"youtube_auto_publish":true}')['youtube_shorts'])
        self.assertTrue(normalize({},'admin')['youtube_shorts'])
        self.user['permissions'] = dict(youtube_auto_publish=True,youtube_shorts=False)
        self.assertIsNotNone(self.handler._youtube_auto_actor('youtubeAutoPublish'))
        self.assertIsNone(self.handler._youtube_auto_actor('youtubeShorts'))
        self.assertEqual(self.reply.call_args.args[1],403)

    def test_shorts_only_both_methods_and_disabled_menu(self):
        self.user['permissions'] = dict(youtube_shorts=True)
        self.assertIsNone(self.handler._youtube_auto_actor('youtubeAutoPublish'))
        self.assertIsNone(self.handler._youtube_auto_actor('youtubeChannelList'))
        group = next(g for g in self.config if g['key']=='youtube_platform')
        item = next(i for i in group['items'] if i['key']=='youtubeShorts')
        route = urlsplit('/api/youtube-auto-publish/shorts/templates')
        with patch('features.youtube_auto_publish.shorts_routes.dispatch') as dispatch:
            for method in ('GET','POST'):
                self.handler.command = method
                self.ns['_dispatch_youtube_auto_publish'](self.handler,route)
                dispatch.assert_called_once()
                self.assertEqual(dispatch.call_args.args[1]['tenant_key'],'t')
                self.assertEqual(dispatch.call_args.args[2],'/templates')
                dispatch.reset_mock()
            item['enabled'] = False
            self.ns['_dispatch_youtube_auto_publish'](self.handler,route)
            self.assertEqual(self.reply.call_args.args[1],403)
            group['items'].remove(item)
            self.ns['_dispatch_youtube_auto_publish'](self.handler,route)
            self.assertEqual(self.reply.call_args.args[1],403)
            dispatch.assert_not_called()

    def test_no_token_or_anonymous_access(self):
        self.user.update(role='admin',auth_type='api_token')
        self.assertIsNone(self.handler._youtube_auto_actor('youtubeShorts'))
        self.assertEqual(self.reply.call_args.args[1],401)
        self.user.clear()
        self.assertIsNone(self.handler._youtube_auto_actor('youtubeShorts'))
        self.assertEqual(self.reply.call_args.args[1],401)
