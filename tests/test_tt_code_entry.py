"""Offline regression for the generated TT page. No publishing or tracking requests leave the browser."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from features.tt_discovery import build
from features.tt_discovery.server import LOCALES, search

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, 'Requires Playwright Chromium')
class CodeEntryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.base = Path(folder.name)
        items = [dict(series='10', revenue=1, published='2026-12-01',
                      codes={'XZ42': 'MixedCase0', 'XZ52': 'MixedCase0'},
                      variants=[dict(cid='MixedCase0', lang='en', title='A Winter Story', cover='', tags=['Family'])])]
        with patch.object(build, 'BASE', cls.base):
            stats = build.build(items, ['2026-12-01'], activate=False)
        cls.snap = cls.base/'snapshots'/stats['version']
        runner = sync_playwright().start()
        cls.addClassCleanup(runner.stop)
        cls.browser = runner.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.events=[]
        self.headers=[]
        self.errors=[]
        self.arm='a'
        self.fail = False
        self.mismatch = False
        self.calls = []
        self.locale = 'en'
        self.page = self.browser.new_page(viewport={'width': 360, 'height': 540}, is_mobile=True)
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3000)
        self.page.on('pageerror',lambda exc:self.errors.append(str(exc)))
        self.page.route('**/*', self.serve)
        self.page.goto('https://test.invalid/tt-code')
        self.box = self.page.locator('#q')

    def serve(self, route):
        u = urlsplit(route.request.url)
        params = dict((k, v[0]) for k, v in parse_qs(u.query).items())
        if u.path in ('/tt', '/tt-code'):
            markup=(self.snap/'html'/(self.arm+'-'+self.locale+'.html')).read_text('utf8')
            return route.fulfill(body=markup.replace('__TT_VISIT__',('f' if self.arm=='b' else '0')*32),
                                 content_type='text/html; charset=utf-8')
        if u.path.endswith('.webp'):
            return route.fulfill(path=self.base/'assets'/Path(u.path).name, content_type='image/webp')
        if '/feed/' in u.path:
            return route.fulfill(path=self.snap/'feed'/u.path.split('/')[-2]/'1.json',content_type='application/json')
        if u.path.endswith('.js'):
            src = self.base/'assets' if 'discovery' in u.path else build.GUIDE_ASSETS
            return route.fulfill(path=src/Path(u.path).name, content_type='application/javascript')
        if u.path.endswith('/event'):
            self.events.append(params)
            return route.fulfill(status=204)
        if u.path.endswith('/search'):
            result = search(self.snap/'index.sqlite3', params['q'], 'en', params['mode'], False, 1)
            return route.fulfill(json=result)
        if u.path.endswith('/resolve'):
            self.headers.append(route.request.headers.get('x-tt-visit'))
            key = params['query']
            self.calls.append(key)
            if self.fail:
                return route.fulfill(status=503)
            if key not in ('XZ42', 'XZ52', 'MixedCase0'):
                return route.fulfill(status=404)
            is_code = len(key) == 4
            cid = 'ChangedKey' if self.mismatch else 'MixedCase0'
            channel = 'TT' if is_code else params['source']
            target = 'https://www.dramawavew2a.com/ads/101/2250/view?af_dp='+cid+'&c=fixture&af_c_id=22&af_channel='+channel
            return route.fulfill(json=dict(found=True, item=dict(content_id=cid, target_url=target,
                title='A Winter Story', description='A long synopsis. '*60,
                query_type='code' if is_code else 'content_id',
                route_mode='code_exact' if is_code else 'published_clone')))
        return route.abort()

    def submit(self, text):
        self.box.fill(text)
        self.box.press('Enter')

    def test_wrapped_code_and_id(self):
        for value in ['xz42', ' 🔍 【xz42】 ', '「ＸＺ４２」', '🔎 X Z 4 2', '“XZ42”', '[XZ42]', 'MixedCase0']:
            self.submit(value)
            self.page.wait_for_selector('#watch:visible')
            self.assertEqual(self.calls[-1], 'MixedCase0' if value=='MixedCase0' else 'XZ42')
            self.assertIn('af_channel='+('Search' if value=='MixedCase0' else 'TT'), self.page.get_attribute('#watch','href'))
            self.assertLess(self.page.locator('#watch').bounding_box()['y'], 390)
        self.box.fill('🔎 【xz42】')
        self.assertIn('XZ42', self.page.locator('#suggest button').first.inner_text())

    def test_miss_requires_confirmation_and_live_check(self):
        self.submit('ZX42')
        card = self.page.locator('[data-correction]')
        card.wait_for()
        self.assertIsNone(self.page.get_attribute('#watch','href'))
        self.assertEqual(self.calls, ['ZX42'])
        card.click()
        self.page.wait_for_selector('#watch:visible')
        self.assertEqual(self.calls, ['ZX42','XZ42'])
        self.submit('ZX52')
        card.wait_for()
        self.mismatch = True
        card.click()
        self.page.wait_for_selector('#feedback .retry')
        self.assertIsNone(self.page.get_attribute('#watch','href'))

    def test_failed_resolution_and_text_search(self):
        self.fail = True
        self.submit('XZ42')
        self.page.wait_for_selector('#feedback .retry')
        self.assertIsNone(self.page.get_attribute('#watch','href'))
        self.assertEqual(self.page.locator('[data-correction]').count(), 0)
        self.fail = False
        self.page.locator('#feedback .retry').click()
        self.page.wait_for_selector('#watch:visible')
        for text in ['Winter', 'Family']:
            self.submit(text)
            self.page.wait_for_selector('#results-list .card')
            self.assertIsNone(self.page.get_attribute('#watch','href'))
        self.submit('【XZ42】 【XZ52】')
        self.page.wait_for_selector('#feedback:visible')
        self.assertEqual(self.calls, ['XZ42', 'XZ42'])

    def test_localized_guide(self):
        for lang in LOCALES:
            self.locale = lang
            self.page.goto('https://test.invalid/tt')
            self.page.locator('#guide summary').click()
            self.assertIn(LOCALES[lang]['help'], self.page.locator('#guide').inner_text())
            self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'), lang)

    def test_b_details_keep_visit_and_valid_target(self):
        self.arm='b'
        self.page.goto('https://test.invalid/tt?af_adset_id=profile')
        self.page.locator('#guide').click()
        self.page.locator('#howto:visible').wait_for()
        self.page.locator('#close').click()
        self.submit('🔍【xz42】')
        self.page.wait_for_selector('#watch:visible')
        self.assertIn('af_channel=TT',self.page.get_attribute('#watch','href'))
        self.assertNotIn('visit=',self.page.get_attribute('#watch','href'))
        self.assertEqual(self.headers[-1],'f'*32)
        self.assertTrue(self.page.locator('#preview').is_hidden())
        self.page.locator('#save').click()
        self.page.locator('#back').click()
        self.page.locator('#saves').click()
        self.page.locator('#results-list .card').first.click()
        self.page.wait_for_selector('#watch:visible')
        self.assertEqual(self.calls,['XZ42','XZ42'])
        self.page.locator('#back').click()
        self.page.locator('#reset').click()
        self.page.locator('#picks .card').first.click()
        self.page.wait_for_selector('#watch:visible')
        self.assertIn('af_channel=Featured',self.page.get_attribute('#watch','href'))
        self.assertTrue(self.page.url.startswith('https://test.invalid/tt?'))
        self.assertFalse(any(e['event'] in ('featured_open','continue') for e in self.events))
        self.page.evaluate("document.addEventListener('click',e=>e.preventDefault(),{once:true})")
        with self.page.expect_request('**/event?event=featured_open*') as req:
            self.page.locator('#watch').click()
        self.assertIn('visit='+'f'*32,req.value.url)
        self.assertIn('account=profile',req.value.url)
        self.assertEqual(self.errors,[])

    def test_b_no_horizontal_scroll_and_locale(self):
        self.arm='b'
        for lang in LOCALES:
            self.locale=lang
            self.page.goto('https://test.invalid/tt')
            self.assertTrue(self.page.evaluate('document.documentElement.scrollWidth <= innerWidth'),lang)
            self.assertEqual(self.page.locator('#langName').inner_text(),lang.split('-')[0].upper())
        self.page.locator('#lang').click()
        self.page.locator('#options button[lang=en]').click()
        self.page.wait_for_function("document.documentElement.lang==='en'")
        self.submit('Family')
        self.page.locator('#results-list .card').first.click()
        self.page.wait_for_selector('#watch:visible')
        self.assertIn('af_channel=Search',self.page.get_attribute('#watch','href'))
        self.assertEqual(self.headers[-1],'f'*32)
        self.assertEqual(self.errors,[])
