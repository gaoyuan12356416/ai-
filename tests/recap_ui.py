"""Check both recap products and publish selection without a live post."""
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_clip_recap import Recaps, template


def run(browser, width):
    fixture = Recaps()
    fixture.setUp()
    # Two distinct templates under the same platform as well as across platforms.
    from clip_batches import recut_publish
    from unittest.mock import patch
    original=recut_publish.templates
    def choices(*args,**kwargs):
        option=original(*args,**kwargs)[0]
        option.update(minimum=1,maximum=1200,accounts=3,capacity=2)
        return [option,dict(option,id='66',version=6,name=option['name']+' B')]
    picker=patch.object(recut_publish,'templates',side_effect=choices)
    picker.start()
    fixture.addCleanup(picker.stop)
    fixture.call("/templates", template())
    page = browser.new_page(viewport={"width": width, "height": 935})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(5000)
    assets = Path(__file__).resolve().parents[1]/"static"

    def route(r):
        path = urlsplit(r.request.url).path
        if path in ("/clip-batches.html","/clip-batches.js","/clip-batches.css","/ui-topbar.css"):
            return r.fulfill(path=str(assets/path[1:]))
        if path=="/quick-nav.js":
            return r.fulfill(content_type="text/javascript",body="window.QuickNav={render:async()=>{},setActive(){}}")
        if path=="/ui-topbar.js":
            return r.fulfill(content_type="text/javascript",body="window.UiTopbar={render(){}}")
        if path=="/api/ui/topbar":
            return r.fulfill(json=dict(authenticated=True,user=dict(permissions=dict(video_editing=True))))
        if path.startswith("/api/clip-batches/"):
            result=fixture.call(path[len("/api/clip-batches"):],r.request.post_data_json)
            return r.fulfill(json=result)
        return r.abort()

    def check_panel(name):
        panel=page.locator("#"+name)
        assert panel.evaluate("el=>el.scrollWidth <= el.clientWidth + 1"), name
        if os.environ.get("CHART_SHOTS"):
            page.screenshot(path=str(Path(os.environ["CHART_SHOTS"])/f"{name}-{width}.png"))

    def choose(lane):
        page.check('#rcLane-'+lane)
        page.check('#rcDest-'+lane+'-55')

    try:
        page.route("**/*",route)
        page.goto("https://test.invalid/clip-batches.html#templates")
        page.click('[data-action="edit"]')
        assert '旁白语速提高 15%' in page.inner_text('#recap')
        assert '按剧情视角选择男声或女声' in page.inner_text('#recap')
        assert '英语' not in page.inner_text('#recapTitle')
        page.fill('#rcMin','300')
        page.fill('#rcMax','1200')
        assert page.locator('#recapForm').evaluate('f=>f.checkValidity()')
        assert not page.locator('#rcLane-tt').count()
        assert '仅入库' in page.inner_text('#rcPublishHint')
        choose('x')
        choose('fb')
        page.uncheck('#rcLane-fb')
        assert page.is_checked('#rcDest-x-55')
        page.fill('#rcMaxMaterials','5')
        page.locator('#rcEnabled').scroll_into_view_if_needed()
        check_panel("recap")
        page.click("#rcSave")
        page.get_by_text("X · Mobo X",exact=True).wait_for()
        page.click('[data-action="copy"]')
        assert not page.locator('#rcLanes :checked').count() and page.input_value('#rcMaxMaterials')=='5'
        assert page.input_value('#rcMin')=='300' and page.input_value('#rcMax')=='1200'
        page.fill('#rcMin','')
        page.fill('#rcMax','')
        choose('x')
        page.select_option('#rcProduct','3214')
        assert not page.locator('#rcLanes :checked').count()
        for lane in ('fb','x','tt'):
            choose(lane)
        page.fill('#rcMaxMaterials','1')
        page.fill('#rcLimit','2')
        page.check('#rcSchedule')
        page.select_option('#rcScheduleMode','random')
        page.fill('#rcRuns','3')
        page.uncheck('#rcTiming [data-day][value="7"]')
        page.locator('#rcTiming').scroll_into_view_if_needed()
        check_panel('rcTiming')
        page.fill('#rcName','DramaWave 测试')
        page.click('#rcSave')
        card=page.locator('.card').filter(has_text='DramaWave 测试')
        card.get_by_text("Facebook · DW FB、X · DW X、TikTok · DW TT",exact=True).wait_for()
        assert '旁白 1.15× · 画面原速' in card.inner_text()
        assert '随机 3 次' in card.inner_text()
        assert '时长不限' in card.inner_text()
        card.locator('[data-action="edit"]').click()
        assert page.input_value('#rcRuns')=='3'
        assert page.input_value('#rcMin')==page.input_value('#rcMax')==''
        assert '各语种' in page.inner_text('#rcSource')
        assert not page.is_checked('#rcTiming [data-day][value="7"]')
        for lane in ('fb','x','tt'):
            page.locator('#rcDest-'+lane+'-55:checked').wait_for(state='attached')
        page.locator('#rcEnabled').scroll_into_view_if_needed()
        check_panel('recap')
        page.click('#rcClear')
        assert not page.locator('#rcLanes :checked').count()
        page.click('#recap .dialog-foot [data-close]')
        page.locator('[data-action="selectRecap"]').first.click()
        page.get_by_text("第 80 名").wait_for()
        assert page.locator('#rqList input').last.is_disabled()
        assert '自动发布' in page.inner_text('#rqStart')
        page.click('#rqClear')
        assert page.locator('#rqStart').is_disabled()
        page.fill('#rqFind','Story B')
        page.locator('#rqList input').last.check()
        check_panel('recapOrder')
        page.click('#rqStart')
        page.wait_for_url("**/clip-batches.html#task/*",timeout=5000)
        page.locator('#summary').get_by_text('Story B',exact=False).first.wait_for()
        assert 'TikTok' in page.inner_text('#summary')
        page.click('#detail a[href="#tasks"]')
        page.click('#returnTemplates')
        page.click('#create')
        page.fill('#name','普通模板测试')
        page.select_option('#product','3214')
        page.fill('#maxMaterials','5')
        page.check('#autoSchedule')
        page.fill('#autoTime','08:30')
        page.click('#autoTiming [data-plus]')
        page.locator('#autoTiming [data-times] input').last.fill('21:15')
        page.select_option('#autoKindSelect','drama')
        page.fill('#autoRows','A 2\nB 2')
        page.check('#autoLane-fb')
        page.check('#autoDest-fb-55')
        page.check('#autoDest-fb-66')
        page.locator('#autoPublish').scroll_into_view_if_needed()
        check_panel('autoPublish')
        page.click('#save')
        regular=page.locator('.card').filter(has_text='普通模板测试')
        regular.get_by_text('单次最多 5 条').wait_for()
        assert '08:30、21:15' in regular.inner_text()
        assert 'Facebook · DW FB、Facebook · DW FB B' in regular.inner_text()
        regular.locator('[data-action="plan"]').click()
        page.locator('#autoDest-fb-66:checked').wait_for(state='attached')
        assert page.is_checked('#autoDest-fb-55')
        assert page.locator('#autoTiming [data-times] input').last.input_value()=='21:15'
        page.uncheck('#autoSchedule')
        page.click('#save')
        page.locator('#editor').wait_for(state='hidden')
        regular.get_by_text('关闭',exact=True).wait_for()
        regular.locator('[data-action="copy"]').click()
        assert not page.is_checked('#autoSchedule') and not page.is_checked('#autoLane-fb')
        page.click('#editor .dialog-head [data-close]')
        regular.locator('[data-action="order"]').click()
        page.fill('#rows','A 3\nB 3')
        page.click('#resolve')
        page.get_by_text('合计 6 条，单次上限 5 条',exact=False).wait_for()
        assert page.is_disabled('#submit')
        page.click('#fitLimit')
        assert page.locator('[data-count]').last.input_value()=='2'
        assert page.is_enabled('#submit')
        page.locator('[data-count]').first.fill('4')
        assert page.is_disabled('#submit')
        page.locator('[data-count]').first.fill('3')
        assert page.is_enabled('#submit')
        page.click('#order .dialog-head [data-close]')
        page.click('#createRecut')
        page.fill('#cutMaxMaterials','5')
        page.select_option('#cutDest','55')
        page.check('#cutEnabled')
        page.click('#cutTiming [data-plus]')
        page.check('#cutLane-x')
        page.check('#cutDest-x-66')
        page.check('#cutLane-fb')
        page.check('#cutDest-fb-55')
        page.click('#cutSave')
        daily=page.locator('.card.daily')
        daily.get_by_text('单次最多 5 条').wait_for()
        daily.locator('[data-action="edit"]').click()
        assert page.input_value('#cutMaxMaterials')=='5'
        page.locator('#cutDest-x-66:checked').wait_for(state='attached')
        assert page.is_checked('#cutDest-fb-55') and page.input_value('#cutDest')=='55'
        assert page.locator('#cutTiming [data-times] input').count()==2
        page.click('#recut .dialog-head [data-close]')
        page.click('#newRecap')
        assert not page.input_value('#rcMin') and not page.input_value('#rcMax')
        assert not errors,errors
        print("Passed",width)
    finally:
        page.close()
        fixture.doCleanups()


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="chrome",headless=True)
        try:
            for w in (1380,390):
                run(browser,w)
        finally:
            browser.close()
