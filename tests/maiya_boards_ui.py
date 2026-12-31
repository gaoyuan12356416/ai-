"""Exercise the real form and preview API with a local chart/catalog fixture."""
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from test_maiya_boards import BoardBatch, TEMPLATE


def run(browser, width):
    fixture = BoardBatch()
    fixture.setUp()
    tpl = fixture.call("/templates", TEMPLATE)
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
        assert page.locator("#style option[value=hook]").count()==0
        page.select_option("#style","dw_highlight")
        assert page.input_value("#product")=="3731"
        assert page.input_value("#catalog")=="netshort"
        assert page.input_value("#intake")=="auto" and page.input_value("#episodes")=="free"
        assert page.input_value("#distribution")=="each"
        assert page.input_value("#minSeconds")==page.input_value("#maxSeconds")==""
        assert page.locator("#maxSeconds").get_attribute("max") is None
        page.check("#autoSchedule")
        assert page.input_value("#autoKindSelect")=="boards"
        page.click('#templateBoards [data-source="boards"]')
        page.click('#save')
        page.get_by_text('请至少选择一个麦芽官网榜单。').wait_for()
        for key in ("trending","recommended"):
            page.check(f'#templateBoards input[value="{key}"]')
        page.fill('#templateBoards input[type=number]',"2")
        check_panel("editor")
        page.locator("#style").evaluate("el=>el.closest('fieldset').scrollIntoView({block:'center'})")
        check_panel("highlightDuration")
        page.click("#save")
        page.get_by_text("趋势榜、推荐榜 · 每剧 2 条").wait_for()
        assert fixture.call("/templates")["items"][0]["boards"]==["trending","recommended"]
        saved=fixture.call("/templates")["items"][0]
        assert saved["style"]=="dw_highlight" and saved["recut"]["scheduled"]
        assert saved["max_seconds"] is None and saved["min_seconds"] is None
        page.locator(".template-details").get_by_text("时长不限",exact=False).first.wait_for()
        page.click('[data-action="copy"]')
        assert page.locator("#templateBoards input:checked").count()==2
        page.select_option("#product","1479")
        assert page.locator("#templateBoards").is_hidden()
        page.keyboard.press("Escape")
        page.click('[data-action="order"]')
        assert page.locator("#rows").is_hidden()
        assert page.input_value("#orderMin")==page.input_value("#orderMax")==""
        assert page.locator("#orderMax").get_attribute("max") is None
        assert page.locator("#materialKind").evaluate("el=>el.disabled && el.hidden"), page.locator("#materialKind").evaluate("el=>el.outerHTML")
        assert page.locator("#orderCount").is_hidden()
        page.fill("#orderMin","18")
        page.fill("#orderMax","3600")
        assert page.locator("#orderBoards input:checked").count()==2
        page.click("#resolve")
        page.get_by_text("2 个版本，共 4 条").wait_for()
        assert page.locator("#preview [data-count]").count()==2
        assert page.locator("#preview .badge").count()==4
        assert "去重 2 次" in page.locator("#preview").inner_text()
        check_panel("order")
        page.check('#orderBoards input[value="new"]')
        assert page.locator("#submit").is_hidden()
        page.click("#resolve")
        page.get_by_text("没有已确认的免费集").wait_for()
        assert "去重 3 次" in page.locator("#preview").inner_text()
        page.click('#orderBoards [data-source="manual"]')
        assert page.locator("#rows").is_visible() and page.locator("#submit").is_hidden()
        assert page.locator("#orderCount").is_visible()
        page.click('#orderBoards [data-source="boards"]')
        page.click("#resolve")
        page.get_by_text("2 个版本，共 4 条").wait_for()
        page.locator("#preview [data-count]").last.fill("0")
        page.click("#submit")
        page.locator(".target").first.wait_for()
        assert page.locator(".target").count()==1
        batch=fixture.call("/batches")["items"][0]["template"]
        assert batch["style"]=="dw_highlight" and batch["min_seconds"]==18 and batch["max_seconds"]==3600
        assert page.locator(".target .badge").count()==3
        assert fixture.call("/templates")["items"][0]["boards"]==["trending","recommended"]
        assert fixture.call("/templates")["items"][0]["id"]==tpl["id"]
        assert not errors, errors
        print("UI passed",width)
    finally:
        page.close()
        fixture.doCleanups()


if __name__ == "__main__":
    with sync_playwright() as pw:
        chromium = pw.chromium.launch(channel="chrome",headless=True)
        try:
            for w in (1380,390):
                run(chromium,w)
        finally:
            chromium.close()
