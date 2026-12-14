"""Run against a temporary loopback fixture, never a production URL."""
import sys
from pathlib import Path
from threading import Thread
from playwright.sync_api import sync_playwright, expect

import youtube_pool_browser_fixture as ui


def test(page, base, out):
    page.set_default_timeout(5000)
    at = lambda field: page.locator('#'+field)
    status, all_rows, commit = at('channel-status'), at('channel-check-all'), at('channel-commit')
    modal, bulk = at('channel-confirm'), at('channel-delete')
    page.goto(base+'?pool=global')
    expect(at('yg-count')).to_contain_text('已选 2 个')
    at('yg-selection').locator('summary').click()
    checks=page.locator('[data-channel]:checked')
    expect(checks).to_have_count(2)
    # A channel with multiple warnings must appear under each matching filter.
    for key, count in [('blocked',2),('unknown',1),('checking',1),('language',2),
                       ('cover',2),('comment',1),('ready',1),('unavailable',5)]:
        status.select_option(key)
        expect(page.locator('[data-channel]')).to_have_count(count)
    status.select_option('blocked')
    at('yg-manage').click()
    expect(bulk).to_be_disabled()
    all_rows.check()
    expect(bulk).to_contain_text('2')
    at('yg-lang').select_option('en')
    expect(bulk).to_contain_text('1')
    at('yg-lang').select_option('')
    expect(page.locator('[data-mark]:checked')).to_have_count(1)
    assert all_rows.evaluate('x=>x.indeterminate')
    bulk.click()
    expect(at('channel-confirm-list').locator('li')).to_have_count(1)
    at('channel-cancel').click()
    at('yg-manage').click()
    status.select_option('')
    expect(checks).to_have_count(2)
    expect(at('yg-save')).to_be_disabled()
    at('yg-times').fill('18:25')
    status.select_option('blocked')
    at('yg-manage').click()
    all_rows.check()
    at('yg-selection').screenshot(path=out/'delete-mode.png')
    bulk.click()
    expect(at('channel-confirm-list').locator('li')).to_have_count(2)
    expect(at('channel-confirm-list')).not_to_contain_text('Studio')
    page.screenshot(path=out/'delete-confirm.png')
    with page.expect_request('**/channel-list/delete') as req:
        commit.click()
    assert [r['id'] for r in req.value.post_data_json['channels']]==['2','3']
    expect(modal).not_to_be_visible()
    expect(at('yg-channels')).to_contain_text('暂无匹配')
    status.select_option('')
    expect(checks).to_have_count(1)
    expect(at('yg-times')).to_have_value('18:25')
    at('yg-save').click()
    expect(at('yg-save')).to_be_disabled()
    expect(at('yg-notice')).to_contain_text('已保存')
    page.reload()
    expect(at('yg-count')).to_contain_text('显示 4 / 4')
    page.goto(base)
    expect(at('show-deleted')).to_contain_text('2')
    at('show-deleted').click()
    page.locator('[data-restore-channel="2"]').click()
    commit.click()
    expect(modal).not_to_be_visible()
    at('show-deleted').click()
    expect(page.locator('[data-mark]')).to_have_count(5)
    status.select_option('blocked')
    expect(page.locator('[data-mark]')).to_have_count(1)
    page.locator('[data-delete-channel="2"]').click()
    page.keyboard.press('Escape')
    expect(modal).not_to_be_visible()
    page.locator('[data-delete-channel="2"]').click()
    commit.click()
    expect(modal).not_to_be_visible()
    expect(at('channel-table')).to_contain_text('暂无匹配')
    status.select_option('')
    all_rows.check()
    at('channel-search').fill('Drama')
    expect(bulk).to_contain_text('2')
    page.screenshot(path=out/'delete-directory.png')
    page.set_viewport_size(dict(width=390,height=844))
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
    bulk.click()
    expect(at('channel-confirm-list').locator('li')).to_have_count(2)
    page.screenshot(path=out/'delete-mobile.png')
    commit.click()
    expect(modal).not_to_be_visible()
    page.reload()
    expect(at('show-deleted')).to_contain_text('4')
    expect(page.locator('[data-mark]')).to_have_count(2)
    page.goto(base+'?pool=global')
    expect(at('yg-count')).to_contain_text('已选 1 个')
    at('yg-selection').locator('summary').click()
    page.locator('[data-delete-channel="1"]').click()
    expect(at('channel-confirm-list').locator('li')).to_have_count(1)
    commit.click()
    expect(modal).not_to_be_visible()
    expect(at('yg-count')).to_contain_text('已选 0 个')
    expect(at('yg-toggle')).to_be_disabled()
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')


def seed(case):
    case.options[0].update(name='Story Studio',auth_status='verified')
    for i in range(3,7):
        case.options.append(dict(case.options[0],id=str(i),channel_id='UC'+str(i)*22))
    for i, state in enumerate(['blocked','blocked','unknown','checking','verified'],2):
        row=case.options[i-1]
        row.update(auth_status=state,eligible=state=='verified',comment_eligible=False,
                   name=['Mini Theater','Petit Film','Drama South','Drama East','Stories'][i-2])
        if i not in (3,4):
            case.save_template(str(i))
    case.w.global_pool.change(case.actor,'settings',dict(expected_version=0,mode='fixed',times=['12:15'],
        channels=[r['channel_id'] for r in case.options[:2]]))


if __name__=='__main__':
    out=Path(sys.argv[1])
    ui.fixture=case=ui.fixtures.ChannelPools()
    case.setUp()
    try:
        seed(case)
        with ui.ThreadingHTTPServer(('127.0.0.1',0),ui.Handler) as server, sync_playwright() as pw:
            Thread(target=server.serve_forever,daemon=True).start()
            browser=pw.chromium.launch()
            page=browser.new_page(viewport=dict(width=1550,height=960))
            errors=[]
            page.on('pageerror',lambda err:errors.append(str(err)))
            try:
                test(page,'http://127.0.0.1:%d/youtube-channels.html' % server.server_port,out)
                assert not errors,errors
                print('Channel filters, isolated multiselect, cancel, bulk/single deletion, drafts, restore and mobile OK')
            except Exception:
                print(errors)
                page.screenshot(path=out/'delete-error.png')
                raise
            finally:
                browser.close()
                server.shutdown()
    finally:
        case.doCleanups()
