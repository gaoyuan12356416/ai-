import base64
import csv
import io
import json
from collections import Counter
from common import HERE, PUBLIC, COS, load, save, now, require
from scoring import GROUPS_BY_VERSION, LEGACY_GROUPS, VERSION

NAMES = {
    "en": "英语",
    "ja": "日语",
    "ko": "韩语",
    "es": "西语",
    "id": "印尼语",
    "pt": "葡语",
    "fr": "法语",
    "de": "德语",
    "ru": "俄语",
    "it": "意语",
    "vi": "越南语",
    "tr": "土耳其语",
    "tl": "菲律宾语",
}


def thumb(path):
    from PIL import Image

    with Image.open(path) as picture:
        b = io.BytesIO()
        picture.crop((0, 0, 252, 448)).save(b, format="JPEG", quality=84)
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


def slot_files(d):
    files = (p for p in d.glob("slot-[0-9]*.json") if p.stem[5:].isdigit())
    return sorted(files, key=lambda p: int(p.stem[5:]))


def slots(d):
    return [load(p) for p in slot_files(d)]


def board_status(meta, rows):
    if "board_day" not in meta:
        return {}
    reviewed = Counter(s["row"]["resource"] for s in rows)
    verified = Counter(s["row"]["resource"] for s in rows if s["state"] == "verified")
    detail = {code:dict(target=n, reviewed=reviewed[code], verified=verified[code],
                        remaining=max(0, n-verified[code])) for code,n in meta["resources"].items()}
    state = "retry" if meta.get("board_error") else "available" if detail else "waiting"
    return dict(board_day=meta["board_day"], board_at=meta.get("board_at"), board_state=state,
                board_error=meta.get("board_error"), unmapped=meta.get("unmapped", []),
                resource_count=len(detail), per_resource=detail,
                below_two=[code for code in detail if verified[code] < 2])


def view(d):
    meta = load(d / "meta.json")
    ready = slots(d)
    done = [x for x in ready if x["state"] == "verified"]
    result = {
        "date": d.name,
        "tag": meta["tag"],
        "target": meta["target"],
        "prior_today": meta.get("prior_today", 0),
        "verified": len(done),
        "reviewed": len(ready),
        "receipt_count": sum(bool(x.get("receipt")) for x in ready),
        "progress": dict(Counter(x["state"] for x in ready)),
        "failed_attempts": len(list((d / "rejects").glob("*.json"))),
        "durations": [x["qa"]["duration"] for x in done],
        "scores": [sum(x["mark"]["rubric"]) for x in done],
        "languages": dict(Counter(x["row"]["lang"] for x in done)),
        "stories": len({x["row"]["sid"] for x in done}),
        "structures": dict(Counter(x["cut"].get("structure", "legacy") for x in done)),
        "watch": load(d / "published.json", {}).get("url"),
        "signals": load(d / "signals.json", {}),
        "time": now().isoformat(),
    }
    result.update(board_status(meta, ready))
    result["verified_today"] = result["verified"] + result["prior_today"]
    return result


def export(d, cos=None):
    meta = load(d / "meta.json")
    rows = slots(d)
    public = []
    report = io.StringIO(newline="")
    writer = csv.writer(report)
    writer.writerow(
        [
            "批次",
            "序号",
            "素材ID",
            "回执ID",
            "状态",
            "原剧版本ID",
            "资源ID",
            "语种",
            "原剧名",
            "选剧来源",
            "首次上线",
            "推荐日期",
            "买量截至",
            "近7天消耗",
            "近7天平台购买",
            "近7天AF首日收入",
            "社媒近7完整日收入",
            "社媒近7完整日充值笔数",
            "社媒近30日收入",
            "时长秒",
            "AI复审",
            "开场得分",
            "叙事得分",
            "悬念20",
            "字幕与引导15",
            "视听得分",
            "选题",
            "悬念",
            "审核意见",
            "改进点",
            "备注",
            "文件名",
            "COS播放器直链",
            "SHA256",
            "开场结构",
            "闪回方式",
            "衔接检查",
            "入库核验时长来源",
            "评分版本",
            "衔接自然度15",
            "复核切点数",
            "开场满分",
            "叙事满分",
            "视听满分",
        ]
    )
    for slot in rows:
        r = slot["row"]
        q = slot["qa"]
        m = slot["mark"]
        scheme = m.get("scheme", "legacy")
        counts = LEGACY_GROUPS if scheme == "legacy" else GROUPS_BY_VERSION.get(scheme)
        c = slot["cut"]
        req = slot["req"]
        num = "%02d" % slot["number"]
        url = PUBLIC + req["url"][len(COS) :]
        row = [
            meta["tag"],
            num,
            slot.get("material", ""),
            slot.get("receipt", ""),
            slot["state"],
            r["sid"],
            r["resource"],
            r["lang"],
            r["name"],
            r["lane"],
            r["published"],
            r.get("rec_day"),
            r.get("ad_day"),
            r.get("spend7"),
            r.get("buys7"),
            r.get("af0"),
            r.get("rev7"),
            r.get("paid7"),
            r.get("rev30"),
            q["duration"],
            sum(m["rubric"]),
            *m["rubric"][:5],
            c["angle"],
            c["payoff"],
            m["reason"],
            m.get("fix", ""),
            req["remark"],
            req["name"],
            url,
            q["sha"],
            {"flashback": "单段高光后闪回", "linear": "顺叙"}.get(c.get("structure"), "旧版"),
            {"none": "无", "native": "原片", "label": "时间提示", "soft": "柔白加时间提示"}.get(
                c.get("transition"), ""
            ),
            m.get("continuity", ""),
            ("成片实测" if slot.get("duration_source") == "edit_qa" else "原库") if slot["state"] == "verified" else "待核验",
            scheme,
            m["rubric"][5] if scheme == VERSION else "",
            len(m.get("seams", [])) if scheme == VERSION else "",
            *(5 * counts[i] if counts else "" for i in (0, 1, 4)),
        ]
        writer.writerow(
            [
                "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
                for v in row
            ]
        )
        if slot["state"] == "verified":
            public.append(
                dict(
                    i=num,
                    title=r["name"],
                    url=url,
                    line=c["title_zh"],
                    lang=r["lang"],
                    poster=slot["poster"],
                    dur="%02d:%02d" % divmod(int(q["duration"]), 60),
                )
            )
    temp = d / "report.part"
    temp.write_bytes(report.getvalue().encode("utf-8-sig"))
    temp.replace(d / "report.csv")
    if cos and public and len(public) != load(d / "published.json", {}).get("count"):
        labels = {x["lang"]: NAMES[x["lang"]] for x in public}
        s = (HERE / "player.tpl").read_text()
        s = s.replace("%%BANNER%%", f"{len(labels)} 个语种 · {len(public)} 条成片")
        s = s.replace("%%LANG%%", json.dumps(labels, ensure_ascii=False)).replace(
            "%%ROWS%%", json.dumps(public, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        )
        require("creator=Codex" not in s and '"receipt":' not in s and '"rev7":' not in s, "private field")
        page = d / "watch.html"
        page.write_text(s)
        url = cos.page(page, meta["prefix"])
        save(d / "published.json", {"url": url, "count": len(public)})
    save(d / "status.json", view(d))
