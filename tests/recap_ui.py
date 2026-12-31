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
    tpl = fixture.call("/templates", template())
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

    try:
        page.route("**/*",route)
        page.goto("https://test.invalid/clip-batches.html#templates")
        page.click('[data-action="edit"]')
        page.select_option('#rcLane','x')
        page.locator('#rcDest option[value="55"]').wait_for(state="attached")
        page.select_option('#rcDest','55')
        check_panel("recap")
        page.click("#rcSave")
        page.get_by_text("X · Mobo X",exact=True).wait_for()
        page.click('[data-action="copy"]')
        assert page.input_value('#rcLane')==""
        page.select_option('#rcProduct','3214')
        page.select_option('#rcLane','fb')
        page.locator('#rcDest option[value="55"]').wait_for(state="attached")
        page.select_option('#rcDest','55')
        page.check('#rcSchedule')
        page.fill('#rcName','DramaWave 测试')
        page.click('#rcSave')
        page.get_by_text("FB · DW FB",exact=True).wait_for()
        page.locator('[data-action="selectRecap"]').first.click()
        page.get_by_text("第 80 名").wait_for()
        page.click('#rqClear')
        assert page.locator('#rqStart').is_disabled()
        page.fill('#rqFind','Story B')
        page.locator('#rqList input').last.check()
        check_panel('recapOrder')
        page.click('#rqStart')
        page.wait_for_url("**/clip-batches.html#task/*",timeout=5000)
        page.locator('#summary').get_by_text('Story B',exact=False).first.wait_for()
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
