"""Run against youtube_pool_browser_fixture.py on localhost only."""
from playwright.sync_api import sync_playwright
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import sys


def check_picker(page):
    """A full page of missing posters must not clip the labels or checkboxes."""
    endpoint = '**/api/youtube-auto-publish/material-cards?*'
    def cards(route):
        params = parse_qs(urlsplit(route.request.url).query)
        rows = [dict(id=str(n),name='Drama '+str(n),content_id='Ab'+str(n),resource_id=str(100+n))
                for n in range(56,0,-1)]
        for key, field in [('content_ids','content_id'), ('resource_ids','resource_id')]:
            if key in params:
                rows = [r for r in rows if r[field] in params[key][0].split(',')]
        route.fulfill(json=dict(items=rows,uploaders=[]))
    page.route(endpoint,cards)
    page.locator('#yg-choose').click()
    page.wait_for_function("document.querySelectorAll('[data-pick]').length===56")
    assert page.locator('#yp-library').evaluate("""el=>el.scrollHeight>el.clientHeight &&
        [...el.querySelectorAll('input,label')].every(node=>node.getBoundingClientRect().bottom <=
        node.closest('article').getBoundingClientRect().bottom)""")
    page.locator('#yp-library label').last.click()
    page.locator('[data-filter="content_ids"]').click()
    page.locator('#yp-search').fill('Ab1，Ab2 Ab3, Ab2')
    page.wait_for_function("document.querySelectorAll('[data-pick]').length===3")
    assert page.locator('[data-pick="1"]').is_checked()
    page.locator('[data-filter="resource_ids"]').click()
    page.locator('#yp-search').fill('102, 104')
    page.wait_for_function("document.querySelectorAll('[data-pick]').length===2")
    page.locator('#yp-select-page').click()
    assert '已选 3 条' in page.locator('#yp-selected').inner_text()
    page.locator('[data-filter="search"]').click()
    page.locator('#yp-back').click()
    page.unroute(endpoint,cards)


def test(page, directory):
    page.set_default_timeout(6500)
    page.goto('http://127.0.0.1:18743/youtube-channels.html')
    page.locator('[data-profile]').first.click()
    page.locator('#yg-detail summary').first.click()
    assert '剧情' in page.locator('#yg-detail').inner_text()
    page.locator('#yg-close').click()
    expected = page.locator('#channel-table tr td:first-child .channel-meta').all_text_contents()
    assert len(expected)==2

    # A saved plan can refer to a channel that disappeared from the directory.
    orphan='UC'+'9'*22
    cold=True
    def previous_config(route):
        nonlocal cold
        response=route.fetch()
        body=response.json()
        body['pool']['channels'].append(orphan)
        body['plans'][orphan]={'2026-12-14':['09:30']}
        for row in body['items']:
            row['english_title']='The Story of '+row['material_id']
            row['english_title_status']='matched'
            if row['material_id']=='7':
                row['english_title']='The Heiress & the <Stranger>'
            elif row['material_id']=='6' and cold:
                row.update(english_title='',english_title_status='loading')
                cold=False
        route.fulfill(response=response,json=body)
    page.route('**/api/youtube-auto-publish/global-pool?*',previous_config)
    page.get_by_role('link',name='全局素材池').click()
    el=lambda field: page.locator('#yg-'+field)
    el('state').wait_for()
    if not el('selection').evaluate('d=>d.open'):
        el('selection').locator('summary').click()
    checks=page.locator('#yg-channels tr [data-channel]')
    checks.first.wait_for()
    assert checks.evaluate_all('xs=>xs.map(x=>x.dataset.channel)')==expected
    assert page.locator('#yg-channels tr').count()==len(expected)
    assert '已选 0' in el('count').inner_text() and orphan not in el('plans').text_content()
    assert el('toggle').is_disabled()
    el('lang').select_option('en')
    assert checks.count()==1
    checks.first.check()
    el('lang').select_option('')
    el('selected').check()
    assert checks.count()==1
    el('clear').click()
    assert checks.count()==0
    el('selected').uncheck()
    page.locator('#yg-channels [data-profile]').first.click()
    page.locator('#yg-detail summary').first.wait_for()
    page.locator('#yg-close').click()
    page.locator('#yg-channels [data-template]').first.click()
    page.locator('#template-dialog').wait_for()
    page.locator('#template-language:enabled').wait_for()
    assert page.locator('#template-language option[value="pl"]').count()==1
    assert page.locator('#template-language').input_value()=='en'
    page.locator('#close-template').click()
    el('find').fill('studio')
    page.wait_for_function("document.querySelectorAll('[data-channel]').length===1")
    el('all').click()
    el('find').fill('')
    assert '已选 1' in el('count').inner_text()
    el('mode').select_option('random')
    el('daily').fill('3')
    with page.expect_request('**/global-pool/settings') as save_request:
        el('save').click()
    assert save_request.value.post_data_json['channels']==expected[:1]
    page.wait_for_function("document.querySelector('#yg-save').disabled && document.querySelector('.yg-plan-row')")
    page.locator('#yg-plans').locator('..').locator('summary').click()
    saved=el('plans').inner_text()
    check_picker(page)
    el('choose').click()
    page.wait_for_function("document.querySelectorAll('[data-pick]').length===8")
    page.locator('#yp-select-page').click()
    page.locator('#yp-use').click()
    page.locator('#yp-confirm').wait_for()
    assert '可入池 8 条' in page.locator('#yp-results').inner_text()
    page.locator('#yp-commit').click()
    page.wait_for_function("document.querySelectorAll('.yg-entry').length===8")
    page.locator('.yg-english').get_by_text('The Story of 6',exact=True).wait_for()
    # Drill down without changing the full status totals or the unsaved plan.
    el('daily').fill('4')
    el('totals').get_by_role('button',name='日语 待分配 1 条').click()
    page.wait_for_function("document.querySelectorAll('.yg-entry').length===1")
    assert page.locator('.yg-entry strong').first.inner_text()=='Drama 3'
    assert page.locator('[data-up]').is_disabled() and page.locator('[data-pin]').is_enabled()
    assert el('move-note').is_visible() and el('daily').input_value()=='4'
    assert el('tabs').locator('[data-tab=pending] b').inner_text()=='8'
    el('tabs').locator('[data-tab=published]').click()
    page.locator('.yg-empty').wait_for()
    assert '日语' in el('result').inner_text()
    with page.expect_request('**/global-pool?*published_period=7d') as recent:
        el('range').get_by_text('近 7 天').click()
    assert 'language=ja' in recent.value.url
    page.locator('#yg-range [data-period="7d"][aria-pressed=true]').wait_for()
    assert '近7天发布' in el('result').inner_text()
    el('range').get_by_text('累计').click()
    el('tabs').locator('[data-tab=pending]').click()
    el('languages').get_by_role('button',name='全部语言').click()
    page.wait_for_function("document.querySelectorAll('.yg-entry').length===8")
    assert not el('move-note').is_visible()
    # Discard the intentional draft before the original plan activation checks.
    page.reload()
    page.wait_for_function("document.querySelectorAll('.yg-entry').length===8")
    assert el('daily').input_value()=='3'
    page.locator('[data-up]').nth(1).click()
    page.wait_for_function("document.querySelector('.yg-entry strong').textContent==='Drama 2'")
    assert '英文剧名' in el('head').inner_text()
    row=page.locator('.yg-entry').filter(has_text='Drama 7')
    assert row.locator('bdi').inner_text()=='The Heiress & the <Stranger>'
    row.get_by_role('button',name='置顶',exact=True).click()
    page.wait_for_function("document.querySelector('.yg-pinned strong')?.textContent==='Drama 7'")
    assert page.locator('.yg-entry strong').first.inner_text()=='Drama 7'
    assert row.locator('[data-up]').is_disabled() and row.locator('[data-down]').is_disabled()
    el('tabs').scroll_into_view_if_needed()
    el('tools').screenshot(path=directory/'queue-pin.png')
    row.get_by_role('button',name='取消置顶').click()
    page.wait_for_function("!document.querySelector('.yg-pinned') && document.querySelector('.yg-entry strong').textContent==='Drama 2'")
    page.once('dialog',lambda d:d.accept())
    page.locator('[data-remove]').last.click()
    page.wait_for_function("document.querySelectorAll('.yg-entry').length===7")
    el('toggle').click()
    page.wait_for_function("document.querySelector('#yg-state').textContent==='已启用'")
    page.screenshot(path=directory/'global-page.png')
    page.reload()
    el('state').wait_for()
    page.locator('#yg-plans').locator('..').locator('summary').click()
    page.wait_for_function("document.querySelectorAll('.yg-plan-row').length===1")
    assert saved==el('plans').inner_text() and orphan not in saved
    assert '已选 1' in el('count').inner_text()
    assert checks.count()==2
    el('toggle').click()
    page.wait_for_function("document.querySelector('#yg-state').textContent==='已暂停'")
    el('paste').click()
    el('ids').fill(','.join([str(i) for i in range(100,313)]+['100','888','999']))
    el('preview').click()
    page.locator('#yp-confirm').wait_for()
    text=page.locator('#yp-results').inner_text()
    assert '可入池 213 条' in text and '跳过 3 条' in text,text[:150]
    page.locator('#yp-commit').click()
    page.wait_for_function("document.querySelector('#yg-tabs [data-tab=pending] b').textContent==='220'")
    el('next').click()
    page.wait_for_function("document.querySelector('#yg-page').textContent==='2 / 5'")
    el('languages').locator('[data-code=ja]').click()
    page.wait_for_function("document.querySelector('#yg-page').textContent==='1 / 1'")
    assert page.locator('.yg-entry').count()==1 and el('next').is_disabled()
    el('languages').get_by_role('button',name='全部语言').click()
    el('next').click()
    page.wait_for_function("document.querySelector('#yg-page').textContent==='2 / 5'")
    first_on_page_two=page.locator('.yg-entry strong').first.inner_text()
    page.locator('[data-pin]').first.click()
    page.wait_for_function("document.querySelector('#yg-page').textContent==='1 / 5' && document.querySelector('.yg-pinned')")
    assert page.locator('.yg-entry strong').first.inner_text()==first_on_page_two
    el('refresh').click()
    page.locator('#yg-tools:enabled').wait_for()
    assert page.locator('.yg-pinned strong').first.inner_text()==first_on_page_two
    el('mode').select_option('fixed')
    el('times').fill('07:00, 17:25')
    el('save').click()
    page.wait_for_function("document.querySelector('#yg-plans').textContent.includes('17:25')")
    page.set_viewport_size({'width':390,'height':844})
    if not el('selection').evaluate('d=>d.open'):
        el('selection').locator('summary').click()
    el('selection').scroll_into_view_if_needed()
    page.screenshot(path=directory/'global-mobile.png')
    assert el('channels').evaluate('t=>t.parentNode.parentNode.scrollWidth<=t.parentNode.parentNode.clientWidth+1')
    el('summary').screenshot(path=directory/'summary-mobile.png')
    assert el('summary').evaluate('t=>t.scrollWidth<=t.clientWidth+1')
    page.locator('.yg-pinned').scroll_into_view_if_needed()
    assert page.locator('.yg-pinned .yg-english span').is_visible()
    page.screenshot(path=directory/'queue-mobile.png')
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
    print('Global pool desktop/mobile, profiles, settings, schedule, picker, bulk, titles, pin/unpin and pagination OK')


if __name__=='__main__':
    directory=Path(sys.argv[1])
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        page=browser.new_page(viewport={'width':1550,'height':960})
        errors=[]
        page.on('pageerror',lambda err:errors.append(str(err)))
        try:
            test(page,directory)
            assert not errors,errors
        except Exception:
            print(errors,page.locator('body').inner_text()[:450])
            page.screenshot(path=directory/'global-error.png')
            raise
        finally:
            browser.close()
