"""Run against youtube_pool_browser_fixture.py on localhost only."""
from playwright.sync_api import sync_playwright
from pathlib import Path
import sys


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
    def previous_config(route):
        response=route.fetch()
        body=response.json()
        body['pool']['channels'].append(orphan)
        body['plans'][orphan]={'2026-12-14':['09:30']}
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
    el('choose').click()
    page.wait_for_function("document.querySelectorAll('[data-pick]').length===8")
    page.locator('#yp-select-page').click()
    page.locator('#yp-use').click()
    page.locator('#yp-confirm').wait_for()
    assert '可入池 8 条' in page.locator('#yp-results').inner_text()
    page.locator('#yp-commit').click()
    page.wait_for_function("document.querySelectorAll('.yg-entry').length===8")
    page.locator('[data-up]').nth(1).click()
    page.wait_for_function("document.querySelector('.yg-entry strong').textContent==='Drama 2'")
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
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
    print('Global pool desktop/mobile, profiles, settings, schedule, picker, bulk, pagination OK')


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
