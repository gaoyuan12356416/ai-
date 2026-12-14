// From the repo root with an open Playwright CLI session:
// playwright-cli run-code --filename=scripts/test_fb_publish_page_filters.js
async page => {
  const tab = await page.context().newPage();
  const check = (ok, message) => { if (!ok) throw new Error(message); };
  const ids = ["9007199254740993", "2001", "2002", "2003", "9007199254740992", "12001"];
  const items = ids.map((page_id, i) => ({
    page_id, page_name: "Drama " + i, eligible_token_count: 1,
    language: i === 2 ? "en" : "ko", created_by: i === 3 ? "b" : "a",
  }));
  const responses = {
    "/api/ui/topbar": {authenticated: true, user: {permissions: {fb_video_publish: true}}},
    "/api/fb-video-publish/languages": {items: [{value: "ko", label: "韩语"}]},
    "/api/fb-video-publish/pages": {items},
    "/api/fb-video-publish/draft": {draft: null},
  };
  try {
    await tab.route("**/*", route => {
      const path = new URL(route.request().url()).pathname;
      if (route.request().method() !== "GET") return route.abort();
      if (responses[path]) return route.fulfill({json: responses[path]});
      if (["/fb-video-publish.html", "/fb-video-publish.js"].includes(path))
        return route.fulfill({path: "static" + path});
      if (path.endsWith(".js")) return route.fulfill({contentType: "text/javascript",
        body: "window.QuickNav=window.UiTopbar={render(){}};"});
      return route.fulfill({contentType: "text/css", body: ""});
    });
    await tab.goto("http://localhost/fb-video-publish.html");
    const input = tab.locator("#targetPageId"), apply = tab.locator("#applyPageFilters");
    const shown = () => tab.locator("#targetPages [data-page]").evaluateAll(rows => rows.map(r => r.dataset.page).join(","));
    await input.fill("2001");
    await apply.click();
    check(await shown() === "2001,12001", "single ID retains substring search");
    await tab.locator("[data-page='2001']").check();
    await tab.selectOption("#targetPageCreator", "a");
    await tab.selectOption("#targetPageLanguage", "ko");
    await input.fill("9007199254740993 2001，2001、2002;2003");
    check(await shown() === "2001,12001", "wait for confirmation");
    await apply.click();
    check(await shown() === "9007199254740993,2001", "exact string IDs, deduplication and combined filters");
    check(await tab.locator("[data-page='2001']").isChecked(), "keep previous selection");
    await input.evaluate(el => {
      el.select();
      const clipboardData = new DataTransfer();
      clipboardData.setData("text/plain", "2001\r\n12001\t9007199254740992\n");
      el.dispatchEvent(new ClipboardEvent("paste", {clipboardData, bubbles: true, cancelable: true}));
    });
    await input.press("Enter");
    check(await shown() === "2001,9007199254740992,12001", "spreadsheet row and column boundaries");
    return "FB Page ID filters passed";
  } finally {
    await tab.close();
  }
}
