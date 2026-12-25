"""Resolve business IDs into immutable, episode-scoped editor source keys."""

import re
import uuid
from collections import defaultdict

from ai_video_editing.catalog import LANGUAGES, literal, source_key
from ai_video_editing.runtime import Fault, check
from features.video_editing.material_source import ReadOnlyCatalog

PRODUCTS = {1479: "dramawave", 3360: "moboreels", 2373: "moboreels", 3214: "dramawave", 3642: "moboreels"}
LANGUAGE_NAMES = dict(
    zip(
        LANGUAGES.values(),
        "繁体中文 英语 西班牙语 葡萄牙语 法语 俄语 意大利语 日语 阿拉伯语 印尼语 泰语 越南语 韩语 菲律宾语 德语 印地语 孟加拉语 马来语 土耳其语".split(),
    )
)
LANGUAGE_NAMES.update(
    {
        "zh-cn": "简体中文",
        "zh": "中文",
        "pl": "波兰语",
        "nl": "荷兰语",
        "ro": "罗马尼亚语",
        "hu": "匈牙利语",
        "cs": "捷克语",
        "el": "希腊语",
        "uk": "乌克兰语",
        "sv": "瑞典语",
        "bg": "保加利亚语",
        "da": "丹麦语",
        "nb": "挪威语（书面语）",
        "he": "希伯来语",
        "fa": "波斯语",
        "ta": "泰米尔语",
        "te": "泰卢固语",
        "ur": "乌尔都语",
    }
)


def split_count(n, length, i):
    return n // length + int(i < n % length)


def code(value):
    value = str(value or "").lower().replace("_", "-")
    return {"pt-br": "pt", "fil": "tl", "zh-hant": "zh-tw", "zh-hans": "zh-cn", "jp": "ja", "kr": "ko"}.get(
        value, value
    )


class Sources:
    def __init__(self, catalog):
        self.cat = catalog
        self.db = ReadOnlyCatalog(catalog.platform)

    def products(self, actor):
        schema = self.db.database
        condition = ""
        if not actor["admin"]:
            uid = self.db.initiator(actor["email"])
            allowed = self.cat.platform.mysql_csv_contains_expr("ara.values", "CAST(a.id AS CHAR)")
            condition = (
                f" AND EXISTS(SELECT 1 FROM {schema}.admin_role_users aru "
                f"JOIN {schema}.admin_role_apps ara ON ara.id=aru.role_app_id "
                f"WHERE aru.user_id={int(uid)} AND (ara.is_all=1 OR {allowed}))"
            )
        ids = ",".join(map(str, PRODUCTS))
        products = self.db.query(
            f"SELECT JSON_OBJECT('id',id,'name',name) FROM {schema}.ads_apps_setting a "
            f"WHERE id IN ({ids}){condition} ORDER BY id"
        )
        return [dict(p, id=int(p["id"]), catalog=PRODUCTS[int(p["id"])]) for p in products]

    def product(self, actor, product_id):
        item = next((p for p in self.products(actor) if p["id"] == product_id), None)
        check(item, "product", "产品不可用或当前账号没有该产品权限", 403)
        return item

    def _dw_resources(self, ids, languages):
        # Many language and client versions can share a business code. Validate
        # playback on episode 1. The covering index identifies candidate numbers
        # only. verify_range intersects them with the product's playable episodes.
        schema, table = self.db.database, self.cat.dw_table
        values = ",".join(literal(i) for i in ids)
        rows = self.cat.query(
            "SELECT HEX(JSON_OBJECT('id',CAST(i.series_code AS CHAR),'cid',CAST(i.content_id AS CHAR),'title',r.name,"
            "'app',i.app,'country',i.country,'language',i.language,"
            "'free',LEAST(COALESCE(i.unlocked_episodes_count,0),COALESCE(r.unlocked_episodes_count,0)),"
            "'episodes',(SELECT GROUP_CONCAT(DISTINCT e.sub_number ORDER BY e.sub_number) "
            f"FROM {table} e FORCE INDEX(actcld) WHERE e.app=i.app AND e.content_id=i.content_id "
            "AND BINARY e.content_id=BINARY i.content_id AND e.type=2 AND e.country=i.country "
            "AND e.language=i.language AND e.sub_number>0))) "
            f"FROM {schema}.ads_drama_info i FORCE INDEX(scoo) JOIN {table} r FORCE INDEX(actcld) "
            "ON r.app=i.app AND r.content_id=i.content_id AND BINARY r.content_id=BINARY i.content_id "
            "AND r.type=2 AND r.country=i.country AND r.language=i.language "
            "AND r.sub_number=1 AND r.app_id=1479 WHERE i.app_id=1479 "
            f"AND i.series_code IN ({values}) AND r.sub_url<>'' LIMIT 5001"
        )
        check(len(rows) < 5001, "size", "资源版本数量过多，请分批预览")
        wanted = set(map(code, languages))
        result = defaultdict(list)
        for row in rows:
            identifier = str(row["id"])
            if (
                identifier in ids
                and row["cid"]
                and row["episodes"]
                and (not wanted or code(row["language"]) in wanted)
            ):
                result[identifier].append(row)
        for versions in result.values():
            versions.sort(key=lambda row: (-row["episodes"].count(","), row["app"], row["country"]))
        return result

    def _lookup(self, catalog, kind, ids, languages=()):
        # Use the indexed business code to resolve IDs first, then load exact
        # source metadata by content ID in bounded queries. Never expose URLs.
        if catalog == "dramawave" and kind == "resource":
            return self._dw_resources(ids, languages)
        resources = defaultdict(set)
        if kind == "resource":
            values = ",".join(literal(i) for i in ids)
            schema = self.db.database
            rows = self.cat.query(
                "SELECT DISTINCT HEX(JSON_OBJECT('id',CAST(series_code AS CHAR),'cid',CAST(content_id AS CHAR))) "
                f"FROM {schema}.ads_drama_info FORCE INDEX(scoo) WHERE app_id='2373' "
                f"AND series_code IN ({values}) LIMIT 5001"
            )
            check(len(rows) < 5001, "size", "资源版本数量过多，请分批预览")
            for row in rows:
                if row["id"] in ids and row["cid"]:
                    resources[row["cid"]].add(row["id"])
        else:
            for i in ids:
                resources[i].add(i)
        result = defaultdict(list)
        keys = list(resources)
        width = 20 if catalog == "dramawave" else 100
        for offset in range(0, len(keys), width):
            cids = ",".join(
                "'" + i + "'" if re.fullmatch("[A-Za-z0-9_-]+", i) else literal(i)
                for i in keys[offset : offset + width]
            )
            if catalog == "dramawave":
                rows = self.cat.query(
                    "SELECT HEX(JSON_OBJECT('cid',content_id,'title',MAX(name),'language',language,"
                    "'app',app,'country',country,'free',MIN(COALESCE(unlocked_episodes_count,0)),"
                    "'episodes',GROUP_CONCAT(DISTINCT sub_number ORDER BY sub_number))) FROM "
                    + self.cat.dw_table
                    + " FORCE INDEX(content_id) WHERE app_id='1479' AND type=2 "
                    f"AND content_id IN ({cids}) AND sub_number>0 AND sub_url<>'' "
                    "GROUP BY content_id,language,app,country ORDER BY COUNT(DISTINCT sub_number) DESC,app,country"
                )
            else:
                rows = self.cat.query(
                    "SELECT HEX(JSON_OBJECT('cid',CAST(story_id AS CHAR),'title',story_name,'lang',lang_id,"
                    "'free',CAST(payepisfrom AS SIGNED)-1)) FROM ads_ai.cdreader_koc_drama WHERE "
                    + self.cat.mobo_scope
                    + f" AND story_id IN ({cids})"
                )
            for row in rows:
                cid = str(row["cid"])
                if cid not in resources:
                    continue
                for identifier in sorted(resources[cid]):
                    result[identifier].append(row)
        return result

    def _versions(self, config, rows, expected_key=None):
        catalog = config["catalog"]
        allowed = set(map(code, config["languages"]))
        seen, versions = set(), []
        free = {}
        for row in rows:
            key = row["cid"]
            limit = int(row.get("free") or 0)
            free[key] = min(free.get(key, limit), limit)
        for row in rows:
            cid = row["cid"]
            lang = code(row.get("language") or LANGUAGES.get(row.get("lang")))
            if not lang or (allowed and lang not in allowed) or (cid, lang) in seen:
                continue
            keys = [cid]
            if catalog == "dramawave":
                keys += [str(row[k] or "") for k in ("app", "country", "language")]
            key = source_key(keys)
            if expected_key is not None and expected_key != key:
                continue
            seen.add((cid, lang))
            error = ""
            try:
                if config["free_only"] and free[cid] <= 0:
                    raise Fault("no_free", "没有已确认的免费集")
                if catalog == "dramawave":
                    numbers = [int(i) for i in row["episodes"].split(",") if i.isdecimal()]
                    if len(row["episodes"]) >= 1024:
                        numbers = [s["number"] for s in self.cat.episodes(catalog, key)["items"]]
                elif config["free_only"]:
                    numbers = list(range(1, free[cid] + 1))
                else:
                    numbers = [s["number"] for s in self.cat.episodes(catalog, key)["items"]]
                if config["free_only"]:
                    numbers = [n for n in numbers if n <= free[cid]]
                check(numbers, "empty", "此剧在所选集数范围内没有可用片源")
            except Fault as exc:
                numbers, error = [], exc.message
            versions.append(
                dict(
                    catalog=catalog,
                    source_key=key,
                    content_id=cid,
                    title=row["title"] or cid,
                    language=lang,
                    episodes=numbers,
                    error=error,
                )
            )
        return sorted(versions, key=lambda v: (v["language"], v["content_id"]))

    def preview(self, config, kind, rows):
        auto = kind == "auto" and config.get("style") == "dw_romance"
        check(
            (auto or kind in ("resource", "drama")) and isinstance(rows, list) and rows,
            "input",
            "请提供剧 ID 或资源 ID 和数量",
        )
        entries = {}
        for row in rows:
            check(isinstance(row, dict), "row", "请检查输入行")
            value = str(row.get("id") or "").strip()
            count = row.get("count")
            check(
                re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", value) and type(count) is int and count > 0,
                "row",
                "请填写有效 ID 和正整数数量",
            )
            check(value not in entries, "duplicate", f"ID {value} 重复，请合并数量后预览")
            entries[value] = count
        out = []

        def resolve(ids):
            try:
                groups = self._lookup(config["catalog"], "drama" if auto else kind, ids, config["languages"])
                if auto:
                    resources = self._lookup("dramawave", "resource", ids, config["languages"])
            except Fault as exc:
                for i in ids:
                    out.append(dict(id=i, error=exc.message, count=0))
                return
            for i in ids:
                versions = self._versions(config, groups.get(i, []))
                is_drama = kind == "drama" or (auto and bool(versions))
                if auto:
                    linked = self._versions(config, resources.get(i, []))
                    if versions and linked and (
                        {v["source_key"] for v in versions} != {v["source_key"] for v in linked}
                    ):
                        out.append(dict(id=i, error="该 ID 同时匹配不同的剧和资源，请指定 ID 类型", count=0))
                        continue
                    versions = versions or linked
                if not versions:
                    out.append(dict(id=i, error="未匹配所选剧库和语言的可用剧目", count=0))
                    continue
                by_lang = defaultdict(list)
                for v in versions:
                    if not v["error"]:
                        by_lang[v["language"]].append(v)
                    v.update(id=i, key=uuid.uuid4().hex, count=0)
                for j, lang_versions in enumerate(by_lang.values()):
                    n = entries[i]
                    if is_drama or config["distribution"] == "total":
                        n = split_count(n, len(by_lang), j)
                    for k, v in enumerate(lang_versions):
                        v["count"] = split_count(n, len(lang_versions), k)
                out.extend(versions)

        ids = list(entries)
        for start in range(0, len(ids), 50):
            resolve(ids[start : start + 50])
        return out

    def verify_range(self, config, target):
        # Resolve again when execution starts. A changed entitlement may only
        # narrow a frozen range, never introduce an extra episode.
        cid, catalog = target["content_id"], target["catalog"]
        rows = self._lookup(catalog, "drama", [cid])[cid]
        versions = self._versions(config, rows, expected_key=target["key"])
        item = next((v for v in versions if v["source_key"] == target["key"]), None)
        check(item and not item["error"], "changed", "剧集范围已改变或片源不可用，请检查后重试", 409)
        valid = set(item["episodes"])
        if catalog == "moboreels":
            valid &= {v["number"] for v in self.cat.episodes(catalog, target["key"], refresh=True)["items"]}
        result = sorted(valid.intersection(target["episodes"]))
        check(result, "empty", "原范围内已无可用剧集", 409)
        return result
