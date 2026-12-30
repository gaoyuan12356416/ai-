"""Browser UI regression check: python tests/browser_identity_ui.py

Requires manager Python dependencies (including pycryptodome), Playwright >= 1.48
and installed Chrome. Set PLAYWRIGHT_CHANNEL=chromium to use bundled Chromium.
All requests are intercepted. Uses the real Store and Gateway with a temporary
database, simulated Feishu session, egress probe, worker API, runtime and RFB display.
Tests receipt of access grants, not the VNC protocol or remote browser itself.
"""
import json
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from features.browser_identities.gateway import Gateway
from features.browser_identities.store import DomainError, Store


ADMIN = {"name": "管理员", "id": "adm", "admin": True}
STAFF = {"name": "小林", "id": "staff", "admin": False}
BASE = "http://localhost/browser-identities.html"

RFB = """
export default class RFB extends EventTarget {
  constructor(container, socket) {
    super();
    this.socket = socket;
    socket.onmessage = () => {
      container.textContent = this.viewOnly ? "测试旁观" : "测试控制";
      this.canvas = container.appendChild(document.createElement("canvas"));
      this.canvas.tabIndex = -1;
      this.canvas.addEventListener("keydown", e => e.preventDefault());
      window.display = this;
      window.sent ??= [];
      this.dispatchEvent(new Event("connect"));
    };
  }
  focus() { this.canvas.focus(); }
  clipboardPasteFrom(text) { window.sent.push(text); }
  sendKey(sym, code, down) { window.sent.push([code ?? sym,down]); }
  disconnect() { this.socket.close(1000, "detached"); }
}
"""


class Fixture:
    def __init__(self, folder):
        self.store = Store(folder)
        self.gateway = Gateway(self.store, None)
        self.actor = ADMIN
        self.actions = []
        self.packets = []
        self.windows_id = None
        self.firefox_id = None
        self.workers_offline = False
        self.workers = [
            dict(id="local", name="本地 CPU", local=True, healthy=True, paused=False,
                 capacity=None, assigned=3, running=2, reserved=1, checked_at="2026-12-22T12:00:00Z"),
            dict(id="remote", name="远程 CPU", local=False, healthy=False, paused=True,
                 capacity=12, assigned=7, running=0, reserved=2, checked_at=None),
        ]

    def dispatch(self, request, path, query):
        data = request.post_data_json if request.post_data else {}
        if path == "/session":
            return {"actor": self.actor, "default_browser": self.store.default_browser}
        if path == "/workers":
            assert self.actor == ADMIN and request.method == "GET"
            if self.workers_offline:
                raise DomainError(503, "运行节点查询暂不可用")
            return {"items": self.workers}
        if path == "/workers/local":
            assert self.actor == ADMIN and request.method == "PATCH"
            assert data == {"paused": not self.workers[0]["paused"]}
            self.workers[0]["paused"] = data["paused"]
            return {"item": self.workers[0]}
        if path.endswith("/check"):
            address = path.split("/")[-2]
            return {"proxy": self.store.set_proxy_health(address, "192.0.2.19", "JP")}
        if path.endswith("/connections"):
            profile = self.store.dispatch(self.actor, "GET", path.rsplit("/", 1)[0])["profile"]
            grant = self.gateway.issue(profile, self.actor, self.actor["id"], data)
            self.actions.append(data.get("action", "open"))
            return grant
        if path.endswith("/control"):
            cid = parse_qs(query)["connection_id"][0]
            return self.gateway.status(path.split("/")[-2], self.actor["id"], cid)
        result = self.store.dispatch(self.actor, request.method, path, data)
        if path == "/profiles" and request.method == "GET":
            for item in result["items"]:
                if item["id"] == self.windows_id:
                    item["windows_pilot"] = True
                if item["id"] == self.firefox_id:
                    item["firefox_pilot"] = True
        if path.endswith("/start"):
            result["profile"] = self.store.set_runtime(result["profile"]["id"], "running")
        return result

    def serve(self, route):
        url = urlsplit(route.request.url)
        path = url.path
        if url.hostname != "localhost":
            return route.abort()
        if path == "/browser-client/core/rfb.js":
            return route.fulfill(body=RFB, content_type="text/javascript")
        if path == "/api/ui/topbar":
            user = {"name": self.actor["name"], "is_admin": self.actor["admin"],
                    "permissions": {"browser_identities": True}}
            return route.fulfill(json={"authenticated": True, "user": user})
        if path.startswith("/api/browser/"):
            try:
                result = self.dispatch(route.request, path[len("/api/browser"):], url.query)
                return route.fulfill(json=result)
            except DomainError as exc:
                return route.fulfill(json={"error": str(exc)}, status=exc.status)
        asset = ROOT / "static" / path.lstrip("/")
        if asset.is_file() and asset.resolve().is_relative_to((ROOT / "static").resolve()):
            return route.fulfill(path=asset)
        return route.fulfill(json={})

    def stream(self, ws):
        assert ws.url == "ws://localhost/api/browser/stream"

        def receive(payload):
            if isinstance(payload, bytes):
                self.packets.append(payload)
                return
            token = json.loads(payload)["ticket"]
            link = self.gateway.redeem(token, self.actor, self.actor["id"])
            assert not link.dead
            ws.send(b"frame")

        ws.on_message(receive)


def exercise(page, fixture):
    page.route("**/*", fixture.serve)
    page.route_web_socket("**/api/browser/stream", fixture.stream)
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def act(action, target=None):
        suffix = f'[data-id="{target}"]' if target else ""
        page.locator(f'[data-act="{action}"]' + suffix).first.click()

    def click(label):
        page.get_by_role("button", name=label, exact=True).first.click()

    def visit(actor, width=1440, suffix=""):
        fixture.actor = actor
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(BASE + suffix)
        if not suffix:
            page.wait_for_selector('[data-act="new"]')

    visit(ADMIN)
    act("section", "workers")
    local = page.locator("#workerPanel tr").filter(has_text="本地 CPU")
    remote = page.locator("#workerPanel tr").filter(has_text="远程 CPU")
    expect(local).to_contain_text("未设上限")
    expect(local.locator("td").nth(4)).to_have_text("2")
    expect(remote).to_contain_text("异常")
    expect(remote.locator("td").nth(6)).to_have_text("12")
    act("toggleWorker", "local")
    expect(local).to_contain_text("暂停新分配")
    expect(local.locator("td").nth(4)).to_have_text("2")
    act("toggleWorker", "local")
    expect(local).to_contain_text("允许新分配")
    fixture.workers_offline = True
    click("刷新节点")
    expect(page.locator("#workerPanel")).to_contain_text("暂时无法读取运行节点")
    act("section", "nodes")
    act("node")
    page.fill("#nodeName", "东京")
    page.fill("#nodeCountry", "JP")
    page.fill("#nodeHost", "192.0.2.1")
    page.fill("#nodePort", "3128")
    click("确认登记")
    page.get_by_text("东京").first.wait_for()
    act("section", "proxies")
    act("import")
    page.fill("#csvText", "JP-A,JP,192.0.2.1,3128\nJP-B,JP,192.0.2.1,3128\ninvalid")
    click("预览")
    click("导入 1 条有效记录")
    act("check")
    page.get_by_text("192.0.2.19").first.wait_for()
    act("proxySettings")
    page.fill("#limit", "2")
    click("保存")
    page.get_by_text("0 / 2").first.wait_for()

    visit(STAFF, 375)
    expect(page.locator('[data-act="section"][data-id="workers"]')).to_have_count(0)
    act("new")
    expect(page.locator("#ua")).to_have_value("创建时随机分配")
    expect(page.locator("#ua")).not_to_be_editable()
    page.fill("#name", "<b>X</b> & 草稿")
    page.select_option("#country", "BR")
    expect(page.locator("#newIP")).to_be_disabled()
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
    click("保存为待分配")
    page.get_by_text("<b>X</b> & 草稿").wait_for()
    act("edit")
    assigned = page.locator("#ua").input_value()
    assert " Chrome/" in assigned
    expect(page.locator("#ua")).not_to_be_editable()
    page.fill("#name", "日本账号")
    page.select_option("#country", "JP")
    page.locator("#newIP").check()
    click("提交审批")
    act("request")
    expect(page.locator('[data-act="approve"]')).to_have_count(0)

    visit(ADMIN, 1140)
    act("section", "requests")
    act("request")
    page.fill("#reason", "修改后重提")
    act("reject")
    page.get_by_text("已驳回", exact=True).last.wait_for()
    visit(STAFF)
    act("section", "requests")
    act("request")
    act("reapply")
    click("提交审批")
    expect(page.locator("#rows")).to_contain_text("待审批")
    visit(ADMIN)
    act("section", "requests")
    act("request")
    act("approve")
    page.get_by_text("已批准 · 待开通", exact=True).last.wait_for()
    act("section", "audit")
    expect(page.locator("main")).to_contain_text("批准新 IP")
    visit(STAFF, 380)
    act("edit")
    expect(page.locator("#name")).to_be_disabled()
    expect(page.locator("#ua")).to_have_value(assigned)
    expect(page.locator("#ua")).not_to_be_editable()
    click("保存配置")
    page.get_by_text("身份配置已保存。").wait_for()
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
    assert len(fixture.store.dispatch(STAFF, "GET", "/profiles")["items"]) == 1
    assert len(fixture.store.dispatch(STAFF, "GET", "/ip-requests")["items"]) == 2

    # Existing public exit opens directly; switching control uses new grants.
    act("new")
    page.fill("#name", "日语频道")
    click("保存并打开")
    expect(page.locator("#screen")).to_have_text("测试控制")
    canvas = page.locator("#screen canvas")
    canvas.focus()

    def paste_text(text):
        canvas.evaluate("""(el, value) => {
            const data = new DataTransfer();
            data.setData('text/plain', value);
            el.dispatchEvent(new ClipboardEvent('paste', {clipboardData:data, bubbles:true, cancelable:true}));
        }""", text)

    assert canvas.evaluate("""el => el.dispatchEvent(new KeyboardEvent('keydown',
        {key:'v',ctrlKey:true,bubbles:true,cancelable:true}))""")
    sample = "测试 🌏\nline two"
    paste_text(sample)
    keys = [["ControlLeft", True], ["KeyV", None], ["ControlLeft", False]]
    assert page.evaluate("sent") == [sample, *keys]
    paste_text("x"*10001)
    expect(page.locator("#notice")).to_contain_text("10000")
    act("paste")
    page.fill("#pasteText", "dialog")
    paste_text("blocked")
    click("发送并粘贴")
    assert page.evaluate("sent") == [sample, *keys, *keys]
    assert fixture.packets == [b"\x06\0\0\0\0\0\0\x06dialog"]
    assert page.evaluate("display.qualityLevel") == 3
    act("quality")
    assert page.evaluate("display.qualityLevel") == 6
    page.evaluate("""() => {
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    paste_text("hidden")
    page.evaluate("""() => {
      delete document.hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    expect(page.locator("#screen")).to_have_text("测试控制")
    act("release")
    expect(page.locator("#screen")).to_have_text("测试旁观")
    canvas.focus()
    paste_text("viewer")
    assert page.evaluate("sent") == [sample, *keys, *keys]
    assert len(fixture.packets) == 1
    act("resume")
    expect(page.locator("#screen")).to_have_text("测试控制")
    assert fixture.actions == ["open", "release", "resume"]
    act("detach")
    expect(page.locator("#rows")).to_contain_text("日语频道")
    profile = next(p for p in fixture.store.profiles_for_runtime() if p["name"] == "日语频道")
    assert profile["ua"] and profile["ua"] != assigned
    fixture.gateway.disconnect(profile["id"])
    fixture.gateway.issue(profile, STAFF, STAFF["id"], {})
    fixture.windows_id = profile["id"]
    visit(ADMIN, suffix="?open=" + profile["id"])
    expect(page.locator("#screen")).to_have_text("测试旁观")
    expect(page.locator("#content")).to_contain_text("Windows Server 2022")
    expect(page.locator("#content")).to_contain_text("Firefox ESR")
    expect(page.locator("#content")).to_contain_text("关闭 Windows")
    expect(page.locator("#content")).not_to_contain_text(profile["ua"])
    act("takeover")
    expect(page.locator("#screen")).to_have_text("测试控制")
    assert fixture.actions[-1] == "takeover"
    canvas.focus()
    paste_text("invalid\n")
    expect(page.locator("#notice")).to_contain_text("单行英文")
    paste_text("Az@9")
    assert page.evaluate("sent") == [["ControlLeft", False], ["ControlRight", False],
                                     [65, None], [122, None], [64, None], [57, None]]
    assert len(fixture.packets) == 1
    assert not errors, errors
    act("detach")
    fixture.gateway.disconnect(profile["id"])
    fixture.windows_id = None
    fixture.firefox_id = profile["id"]
    visit(STAFF, suffix="?open=" + profile["id"])
    expect(page.locator("#screen")).to_have_text("测试控制")
    expect(page.locator("#content")).to_contain_text("Linux · Firefox ESR")
    expect(page.locator("#content")).to_contain_text("停止 Firefox")
    expect(page.locator("#content")).not_to_contain_text(profile["ua"])
    expect(page.locator("#content")).not_to_contain_text("Windows")
    canvas.focus()
    paste_text(sample)
    assert page.evaluate("sent") == [sample, *keys]
    assert not errors, errors
    act("detach")
    visit(STAFF)
    act("edit", profile["id"])
    expect(page.locator("#browserEngine")).to_have_value("Firefox ESR · Linux")
    expect(page.locator("#ua")).to_have_count(0)
    template = fixture.store.firefox_template
    template.parent.mkdir(exist_ok=True)
    template.write_text("sha256:" + "b" * 64)
    visit(STAFF, 375)
    act("new")
    expect(page.locator("#browserEngine")).to_have_value("Firefox ESR · Linux")
    expect(page.locator("#browserEngine")).not_to_be_editable()
    expect(page.locator("#profileForm")).to_contain_text("新建身份默认使用 Firefox")
    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")


if __name__ == "__main__":
    os.environ["BROWSER_TRUSTED_PROXY_CIDRS"] = "192.0.2.0/24"
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PLAYWRIGHT_CHANNEL", "chrome"))
        try:
            exercise(browser.new_page(locale="zh-CN"), Fixture(folder))
        finally:
            browser.close()
    print("Browser identity UI smoke passed.")
