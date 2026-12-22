"""Integration with the existing Feishu cookie session and navigation tree."""
KEY = "browserIdentities"
MODULE = "browser_identities"


def navigation(groups):
    if any(item.get("key") == KEY for group in groups for item in group.get("items", [])):
        return groups
    group = next((g for g in groups if g.get("key") == "browser_tools"), None)
    if group is None:
        group = dict(key="browser_tools", label="浏览器管理", order=18, enabled=True)
        groups.append(group)
    group.setdefault("items", []).append(dict(
        key=KEY, label="浏览器身份", order=10, kind="page", module=MODULE,
        enabled=True, href="/browser-identities.html"))
    return groups


def session_response(handler, app):
    # Only actual site sessions are valid, even if other endpoints accept service tokens.
    session = app["load_session"](handler._cookies().get(app["SESSION_COOKIE_NAME"], ""))
    if (not session or session.get("auth_type") == "api_token" or session.get("source") == "api_token"
            or not session.get("tenant_key") or not session.get("user_id")):
        return 401, {"error": "请先登录"}
    if not app["has_module_permission"](session, MODULE) or not app["navigation_item_access"](
            session, KEY, app["load_navigation_config"]()).get("allowed"):
        return 403, {"error": "没有浏览器身份权限"}
    tenant, user = str(session["tenant_key"]), str(session["user_id"])
    return 200, {"actor": {"id": tenant + ":" + user, "tenant": tenant,
                          "name": session.get("name") or user, "admin": session.get("role") == "admin"}}
