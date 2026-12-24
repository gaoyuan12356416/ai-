"""Add only NetShort to the deployed permission registry and each live menu."""
import ast
import json

MODULES = (
    ("netshort_library", "NetShort 短剧库", "netshortLibrary", "partner_libraries", "/netshort-library.html"),
    ("netshort_report", "NetShort 收益报表", "netshortReport", "drama_reports", "/netshort-library.html#reports"),
)


def registry(content):
    text = content.decode("utf-8")
    if any('"' + m[0] + '"' in text for m in MODULES):
        raise RuntimeError("NetShort already present in application")
    for block, defaults in (("MODULE_PERMISSIONS", False), ("DEFAULT_USER_PERMISSIONS", True)):
        anchor = "\n" + block + " = {\n"
        if text.count(anchor) != 1:
            raise RuntimeError("Cannot identify permission block: " + block)
        additions = "".join('    "%s": %s,\n' % (key, "False" if defaults else json.dumps(title, ensure_ascii=False))
                            for key, title, *_ in MODULES)
        text = text.replace(anchor, anchor + additions)
    compile(text, "app.py", "exec")
    # Decode only dictionary constants; no startup hooks, DB migrations or jobs.
    found = {}
    for node in ast.parse(text).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            key = node.targets[0].id
            if key in ("MODULE_PERMISSIONS", "DEFAULT_USER_PERMISSIONS"):
                found[key] = ast.literal_eval(node.value)
    for name, label, *_ in MODULES:
        if found["MODULE_PERMISSIONS"].get(name) != label or found["DEFAULT_USER_PERMISSIONS"].get(name) is not False:
            raise RuntimeError("Unexpected permission mapping")
    if "ADMIN_PERMISSIONS = {key: True for key in MODULE_PERMISSIONS}" not in text:
        raise RuntimeError("Review administrator module assignment")
    return text.encode("utf-8")


def navigation(content):
    groups = json.loads(content.decode("utf-8-sig"))
    for module, title, key, group_key, href in MODULES:
        if any(item.get("key") == key for group in groups for item in group.get("items", [])):
            raise RuntimeError("Duplicate feature: " + key)
        matched = [group for group in groups if group.get("key") == group_key]
        if len(matched) != 1 or matched[0].get("module") or matched[0].get("adminOnly"):
            raise RuntimeError("Review navigation group " + group_key)
        items = matched[0]["items"]
        items.append(dict(key=key, label=title, module=module, kind="page", href=href,
                          enabled=True, order=max((int(i.get("order", 0)) for i in items), default=0) + 10))
    return (json.dumps(groups, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
