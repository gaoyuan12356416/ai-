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
    page.get_by_role('link',name='全局素材池').click()
    el=lambda field: page.locator('#yg-'+field)
    el('state').wait_for()
    if not el('selection').evaluate('d=>d.open'):
        el('selection').locator('summary').click()
    el('find').fill('studio')
    page.wait_for_function("document.querySelectorAll('[data-channel]').length===1")
    el('all').click()
    el('find').fill('')
    assert '已选 1' in el('count').inner_text()
    el('mode').select_option('random')
    el('daily').fill('3')
    el('save').click()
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
    assert saved==el('plans').inner_text()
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
    page.screenshot(path=directory/'global-mobile.png')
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
