"""Offline regression for shared navigation, sticky offsets and leaving an editor."""
import json
from pathlib import Path
import sys

from playwright.sync_api import expect, sync_playwright

from youtube_shorts_browser import Fixture, STATIC

URL = 'http://localhost:38889/youtube-shorts.html'


def check(browser, width, height, out):
    page = browser.new_page(viewport=dict(width=width, height=height), locale='zh-CN')
    page.set_default_timeout(4500)
    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    fixture = Fixture()
    fixture.templates = [dict(fixture.templates[i % 3], id=100-i, owner_name='测试运营',
                              next_plan_at='2031-04-22T04:30:00Z' if i % 3 != 2 else '')
                         for i in range(30)]
    groups = json.loads((STATIC/'navigation.json').read_text(encoding='utf-8'))
    items = next(g['items'] for g in groups if g['key']=='youtube_platform')
    # Saved navigation still includes the old report for API permission checks.
    items.append(dict(key='youtubeAnalytics', label='YouTube 数据报表', enabled=True,
                      href='/youtube-analytics.html', module='youtube_auto_publish', order=30))
    shorts = next(i for i in items if i['key']=='youtubeShorts')
    shorts['label'] = '测试导航'
    for i in range(9):
        groups.insert(0, dict(key='g'+str(i), label='分组'+str(i), order=-i,
                              items=[dict(key='test'+str(i), label='示例', href='/#tasks')]))
    page.route('**/*', fixture.route)
    page.route('**/navigation.json', lambda route: route.fulfill(json=groups))
    at = page.locator
    active = at('#quickNav a.active')
    page.goto(URL)
    expect(at('#home')).to_be_visible()
    expect(at('.entry')).to_have_count(30)
    expect(active).to_contain_text('测试导航')
    youtube = at('#quickNav [data-quick-nav-group="youtube_platform"] a')
    assert youtube.evaluate_all('links => links.map(a => a.dataset.quickNavKey)') == [
        'youtubeAutoPublish', 'youtubeShorts', 'youtubeChannelList', 'youtubeGlobalPool']
    expect(at('#quickNav .nav-group:not(.collapsed)')).to_have_count(1)
    assert not at('#quickNav a[href^="#"]').count()
    if width <= 760:
        at('#nav-open').click()
    expect(active).to_be_in_viewport(ratio=.98)
    if width>760:
        expect(at('.sidebar .brand')).to_be_in_viewport(ratio=.99)
        assert at('#quickNav').evaluate('e=>e.scrollTop>0')
    if width <= 760:
        page.keyboard.press('Escape')
        expect(at('#quickNav')).to_be_hidden()
    at('#density').click()
    expect(at('#list')).not_to_have_class('compact')
    at('#density').click()
    at('.more summary').first.click()
    expect(at('.more[open]')).to_have_count(1)
    page.keyboard.press('Escape')
    expect(at('.more[open]')).to_have_count(0)
    page.evaluate('scrollTo(0, 876)')
    expect(at('.topbar')).to_have_class('topbar pinned raised')
    side = at('.sidebar').bounding_box()
    head = at('.topbar').bounding_box()
    bottom = head['y'] + head['height']
    if out:
        page.screenshot(path=out/f'scroll-{width}.png')
    print(width, side, head, flush=True)
    assert side['y']==0 and abs(head['y']-8-(side['height'] if width<=760 else 0))<1
    if width>760:
        expect(at('.sidebar .brand')).to_be_in_viewport(ratio=.99)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    if width > 1120:
        row = at('.template-table thead th').first.bounding_box()
        assert bottom <= row['y'] <= bottom+14, row
        assert abs(side['width']-260)<1
    page.evaluate('scrollTo(0,0)')
    at('#list [data-action="edit"]').first.click()
    field = at('[name=template_name]')
    expect(field).to_be_visible()
    field.fill('不要丢失修改')
    if width > 1120:
        at('[data-action=jump]').nth(2).click()
        assert at('#section-2').bounding_box()['y'] >= bottom
        assert at('.summary').bounding_box()['y'] >= bottom
        if out:
            page.screenshot(path=out/f'editor-{width}.png')
    for selector in ['#refreshPage','#authButton','[data-quick-nav-key=youtubeChannelList]']:
        if width<=760 and 'nav-key' in selector:
            at('#nav-open').click()
        at(selector).click()
        expect(at('#confirm')).to_be_visible()
        at('#cancel').click()
        expect(field).to_have_value('不要丢失修改')
    assert not fixture.external and not fixture.writes and not errors, (fixture.writes,errors)
    page.close()
    if width == 1366:
        for removed in (False, True):
            shorts['enabled'] = False
            if removed:
                items.remove(shorts)
            other = browser.new_page()
            other.route('**/*', fixture.route)
            other.route('**/navigation.json', lambda route: route.fulfill(json=groups))
            other.goto(URL)
            expect(other.locator('#home')).to_be_visible()
            expect(other.locator('[data-quick-nav-key=test8]')).to_have_count(1)
            expect(other.locator('[data-quick-nav-key=youtubeShorts]')).to_have_count(0)
            other.close()


if __name__ == '__main__':
    target = Path(sys.argv[1]) if len(sys.argv)>1 else None
    with sync_playwright() as p:
        chromium = p.chromium.launch(headless=True)
        for dimensions in [(1366,768),(2560,1280),(1001,780),(820,820),(390,844)]:
            check(chromium, *dimensions, target)
        chromium.close()
    print('Shorts shell passed')
