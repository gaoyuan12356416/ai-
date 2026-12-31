"""Drive the template list with duplicate names and isolated API responses."""
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


ASSETS = Path(__file__).resolve().parents[1] / "static"


def run(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 940})
    page.set_default_timeout(4000)
    errors, writes = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    account = dict(user_id="user1", tenant_key="test", is_admin=True)
    templates = [
        dict(id=f"tpl_{i:08}", name=f"模板 {i}", owner="小林", version=3, can_edit=True,
             updated_at="2026-12-30 12:00:00", style="dw_highlight", default_count=1, mode="independent",
             min_seconds=60, max_seconds=180, enabled=True, intake="auto", languages=["en"],
             product_id=1479, catalog="dramawave", product_name="剧集")
        for i in range(53)
    ]
    templates[2].update(name="同名模板", enabled=False)
    templates[37].update(name="同名模板", product_id=3642, catalog="moboreels", owner="小陈")
    templates[3].update(recut=dict(scheduled=True, times=["09:00","16:30"]),
                        schedule_today=dict(next_at="2027-01-01 09:00", remaining=[]),
                        execution=dict(at="2026-12-31 16:32:48", label="部分完成", attention=True,
                                       status="partial", detail="缺口 1", batch="job-37"))
    templates[4].update(style="story_recap", recut=dict(scheduled=False, daily=1), can_edit=False)
    templates[5].update(id="daily-mobo", daily=True, schedule="每天 08:25", can_edit=False,
                        schedule_today=dict(next_at="2027-01-01 08:25", estimated=True))
    templates[6].update(name="<em>长名称</em>" * 10, enabled=None, daily=True, can_edit=False)
    batches = [dict(id=f"job-{i}", template=templates[i], name="同名模板", status="ready")
               for i in (2, 37)]
    batches.append(dict(id="daily-1", daily=True, template_id="daily-mobo", name="每日", status="ready"))

    def route(r):
        path = urlsplit(r.request.url).path
        if r.request.method != "GET":
            writes.append((path, r.request.post_data_json))
            if path not in ("/api/clip-batches/templates/toggle","/api/clip-batches/templates/delete"):
                return r.abort()
            data = r.request.post_data_json
            saved = next(t for t in templates if t["id"] == data["id"])
            if path.endswith('/delete'):
                templates.remove(saved)
                return r.fulfill(json=dict(id=saved["id"], deleted=True))
            saved.update(enabled=data["enabled"], version=saved["version"]+1)
            return r.fulfill(json=saved)
        if path == "/api/ui/topbar":
            return r.fulfill(json=dict(authenticated=True, user=account))
        if path == "/api/clip-batches/options":
            return r.fulfill(json=dict(languages=[dict(id="en", name="英语")], products=[]))
        if path == "/api/clip-batches/templates":
            return r.fulfill(json=dict(items=templates))
        if path == "/api/clip-batches/batches":
            return r.fulfill(json=dict(items=batches))
        if path == "/api/clip-batches/batches/job-37":
            return r.fulfill(json=batches[1])
        if path[1:] in ("clip-batches.html", "clip-batches.css", "clip-batches.js",
                         "quick-nav.js", "navigation.json", "ui-topbar.css", "ui-topbar.js"):
            return r.fulfill(path=str(ASSETS/path[1:]))
        return r.abort()

    page.route("**/*", route)
    page.goto("https://test.invalid/clip-batches.html#templates")
    rows = page.locator(".card")
    expect(rows).to_have_count(25)
    assert not page.locator(".template-name em").count()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.click('#attentionOnly')
    expect(rows).to_have_count(2)
    expect(rows.first.locator('.run-last')).to_contain_text("16:32:48")
    expect(rows.first.locator('.run-next')).to_contain_text("2027-01-01")
    expect(rows.first.locator('.run-result')).to_contain_text("部分完成")
    expect(rows.first.locator('.run-result a')).to_have_attribute('href','#task/job-37')
    page.click('#attentionOnly')
    for sort, expected in (('lastRun','16:32:48'),('nextRun','08:25')):
        page.select_option('#templateSort', sort)
        expect(rows.first.locator('.run-cells')).to_contain_text(expected)
    page.select_option('#templateSort', 'updated')
    page.click("#nextPage")
    expect(rows.first).to_contain_text("模板 25")
    rows.filter(has_text="同名模板").locator(".star").click()
    page.reload()
    expect(rows.first.locator(".star")).to_have_attribute("aria-pressed","true")
    expect(rows.first).to_contain_text("小陈")
    account["user_id"] = "user2"
    page.reload()
    expect(rows.first).to_contain_text("模板 0")
    account["user_id"] = "user1"
    page.reload()
    page.click("#favorites")
    expect(rows).to_have_count(1)
    page.click("#resetFilters")
    if page.is_visible("#toggleFilters"):
        page.click("#toggleFilters")
    page.select_option("#filter", "daily")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("09:00、16:30")
    rows.last.locator(".disclosure").click()
    rows.last.locator(".detail-meta a").first.click()
    expect(page.locator(".batch")).to_have_count(1)
    expect(page.locator(".batch")).to_have_attribute("href", "#task/daily-1")
    page.click("#templatesTab")
    expect(rows).to_have_count(2)
    page.select_option("#filter","readonly")
    expect(rows).to_have_count(3)
    assert not page.locator(".card [data-action]:not([data-action=copy])").count()
    page.click("#resetFilters")
    page.select_option("#templateSort","name")
    page.fill("#search","同名 英语")
    expect(rows).to_have_count(2)
    page.click('[data-scope="moboreels"]')
    page.select_option("#ownerFilter","小陈")
    page.select_option("#styleFilter","dw_highlight")
    page.select_option("#productFilter","3642")
    page.select_option("#filter","on")
    expect(rows).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    rows.locator(".disclosure").click()
    rows.locator(".detail-meta a").first.click()
    expect(page.locator(".batch")).to_have_count(1)
    expect(page.locator(".batch")).to_have_attribute("href", "#task/job-37")
    page.click(".batch")
    page.locator("#summary h2").wait_for()
    page.click("#detail .back")
    expect(page.locator(".batch")).to_have_count(1)
    page.click("#templatesTab")
    expect(rows).to_have_count(1)
    expect(page.locator("#search")).to_have_value("同名 英语")
    expect(rows.locator(".template-details")).to_be_visible()
    assert not writes
    expect(rows.locator('[role=switch]')).to_have_attribute('aria-checked','true')
    rows.locator("[data-action=toggle]").click()
    page.locator("#savedOutside button").wait_for()
    assert len(writes)==1 and writes[0][1]["id"]=="tpl_00000037"
    assert writes[0][1]["version"]==3 and not writes[0][1]["enabled"]
    expect(page.locator("#filter")).to_have_value("on")
    page.click("#savedOutside button")
    expect(rows.first).to_contain_text("已停用")
    page.fill("#search","#00000037")
    expect(rows).to_have_count(1)
    expect(rows.locator('[role=switch]')).to_have_attribute('aria-checked','false')
    rows.locator('[role=switch]').click()
    expect(rows.locator('[role=switch]')).to_have_attribute('aria-checked','true')
    assert writes[1][1] == dict(id="tpl_00000037",version=4,enabled=True)
    rows.locator('[data-action=delete]').click()
    expect(page.locator('#deleteIdentity')).to_contain_text('tpl_00000037')
    page.click('#deleteTemplate .dialog-foot [data-close]')
    assert len(writes)==2
    rows.locator('[data-action=delete]').click()
    page.click('#confirmDelete')
    expect(rows).to_have_count(0)
    assert writes[2] == ('/api/clip-batches/templates/delete', dict(id="tpl_00000037",version=5))
    page.fill('#search','同名')
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text('#00000002')
    page.click('#tasksTab')
    expect(page.locator('.batch')).to_have_count(3)
    assert not errors, errors
    page.close()
    print("Template list passed",width)


if __name__ == "__main__":
    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        try:
            for viewport in (1440, 390):
                run(chrome, viewport)
        finally:
            chrome.close()
