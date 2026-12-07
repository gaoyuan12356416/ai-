"""Narrow, repeatable integration into the current production files.

Apply the same edits locally and on the server; never deploy an old monolith or
replace unrelated navigation changes with a stale worktree snapshot.
"""
import json
from pathlib import Path

ITEM = {"key": "ttAccounts", "label": "TikTok 账号授权", "description": "登录并管理归属当前后台用户的 TikTok 账号",
        "kind": "page", "href": "/tt-accounts.html", "enabled": True, "order": 1,
        "module": "tt_accounts", "adminOnly": False}


def once(text, anchor, replacement):
    if text.count(anchor) != 1:
        raise ValueError("Integration anchor must occur once: " + anchor[:100])
    return text.replace(anchor, replacement, 1)


def patch_app(text):
    if '"tt_accounts": "TikTok账号授权管理"' not in text:
        anchor = '    "x_accounts": "X账号授权管理",'
        text = once(text, anchor, anchor + '\n    "tt_accounts": "TikTok账号授权管理",')
    if '"tt_accounts": False' not in text:
        anchor = '    "x_accounts": False,'
        text = once(text, anchor, anchor + '\n    "tt_accounts": False,')
    block = ('        if parsed.path == "/api/tt-accounts" or parsed.path.startswith("/api/tt-accounts/"):\n'
             '            from features.tt_accounts.routes import dispatch\n'
             '            return dispatch(self, parsed, globals())\n\n')
    if text.count('from features.tt_accounts.routes import dispatch') == 0:
        for anchor in ['        if parsed.path == "/api/x-accounts/config":', '        if parsed.path == "/api/x-accounts/authorize":']:
            text = once(text, anchor, block + anchor)
    if text.count('from features.tt_accounts.routes import dispatch') != 2:
        raise ValueError("Incomplete TT route integration")
    return text


def patch_quicknav(text):
    if 'ttAccounts: "/tt-accounts.html"' not in text:
        anchor = '    xAccounts: "/x-accounts.html",'
        text = once(text, anchor, '    ttAccounts: "/tt-accounts.html",\n' + anchor)
    if 'key: "ttAccounts"' not in text:
        anchor = '    if (!Array.isArray(tiktokPlatform.items)) tiktokPlatform.items = [];'
        addition = '''
    // Each TikTok feature has its own permission; preserve old item gates.
    if (tiktokPlatform.module === "tt_posts") {
      tiktokPlatform.items.forEach(item => { if (!item.module) item.module = "tt_posts"; });
      delete tiktokPlatform.module;
    }
    if (!tiktokPlatform.items.some(item => item && item.key === "ttAccounts")) {
      tiktokPlatform.items.push({
        key: "ttAccounts", label: "TikTok 账号授权", kind: "page",
        description: "登录并管理归属当前后台用户的 TikTok 账号",
        href: "/tt-accounts.html", module: "tt_accounts", order: 1,
        enabled: true, adminOnly: false,
      });
    }'''
        text = once(text, anchor, anchor + addition)
    return text


def patch_navigation(text):
    data = json.loads(text)
    group = next(g for g in data if g.get("key") == "tiktok_platform")
    if group.get("module") == "tt_posts":
        for item in group.get("items", []):
            item.setdefault("module", "tt_posts")
        del group["module"]
    if not any(item.get("key") == "ttAccounts" for item in group["items"]):
        group["items"].insert(0, dict(ITEM))
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


TRANSFORMS = {"app.py": patch_app, "static/quick-nav.js": patch_quicknav, "static/navigation.json": patch_navigation}


def apply(root):
    for relative, transform in TRANSFORMS.items():
        path = Path(root) / relative
        text = path.read_text(encoding="utf-8")
        updated = transform(text)
        if updated != text:
            path.write_bytes(updated.encode("utf-8"))


if __name__ == "__main__":
    import sys
    apply(sys.argv[1])
