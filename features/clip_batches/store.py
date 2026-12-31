"""Durable batch snapshots. Editor jobs and material receipts keep their native identities."""

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ai_video_editing import youtube_material
from ai_video_editing.runtime import Fault, check, packed, owner
from .sources import LANGUAGE_NAMES, PRODUCTS
from . import netshort, recut_rank, recut_schedule, recap_board, automation, romance_daily

TZ = timezone(timedelta(hours=8))


def now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def ident(prefix):
    return prefix + uuid.uuid4().hex


def access(actor, row):
    check(
        row is not None and (row["owner"] == owner(actor) or actor["admin"]), "not_found", "未找到记录", 404
    )
    return row


def highlight_template(cfg):
    # Only templates and unsubmitted previews use this alias. Historical batch
    # configs are part of the engine checkpoint and keep their original style.
    if cfg.get("style") == "hook":
        return dict(cfg, style="dw_highlight", default_count=cfg.get("default_count", 1))
    return cfg


def optional_duration(low, high):
    check(all(n is None or (type(n) is int and n > 0) for n in (low, high))
          and (low is None or high is None or low <= high),
          "duration", "时长可留空或填正整数秒，最短时长不能超过最长时长")


def normalize(data):
    data = highlight_template(data)
    config = {
        k: data.get(k)
        for k in (
            "product_id",
            "catalog",
            "languages",
            "free_only",
            "distribution",
            "style",
            "mode",
            "variants",
            "min_seconds",
            "max_seconds",
            "intake",
            "enabled",
        )
    }
    config["name"] = str(data.get("name") or "").strip()
    limit = data.get("max_materials")
    if limit is not None:
        check(type(limit) is int and 0 < limit <= 9007199254740991,
              "max_materials", "单次剪辑素材上限请填写正整数，或留空不限制")
        config["max_materials"] = limit
    check(
        0 < len(config["name"]) <= 100 and type(config["product_id"]) is int,
        "template",
        "请填写模板名称并选择素材产品",
    )
    for k, options in [
        ("catalog", ("dramawave", "moboreels", "netshort")),
        ("distribution", ("total", "each")),
        ("style", ("long", "dw_romance", "dw_highlight", recut_rank.STYLE, recap_board.STYLE)),
        ("mode", ("independent", "variant", "mixed")),
        ("intake", ("auto", "review")),
    ]:
        check(config[k] in options, "config", "请检查剧库、分配、剪辑及入库方式")
    check(
        type(config["enabled"]) is bool and type(config["free_only"]) is bool,
        "switch",
        "请检查模板状态及免费集选项",
    )
    if config["catalog"] == "netshort" or config["product_id"] == 3731:
        check(config["catalog"] == "netshort" and config["product_id"] == 3731,
              "product", "麦芽剧库必须对应麦芽社媒素材产品 3731")
        check(config["free_only"], "config", "麦芽只取免费集")
        if config["style"] != "dw_romance":
            check(config["intake"] == "auto" and config["style"] in ("dw_highlight", "long"),
                  "config", "麦芽剧情高光前置和连贯剧情通过检查后自动入库")
    if "boards" in data and data["boards"] != []:
        check(config["catalog"] == "netshort", "boards", "官网榜单仅适用于麦芽剧库")
        config.update(netshort.chart_settings(data["boards"], data.get("board_count", 1)))
    langs = config["languages"]
    check(
        isinstance(langs, list) and all(isinstance(x, str) and x in LANGUAGE_NAMES for x in langs),
        "language",
        "请选择支持的语言",
    )
    config["languages"] = list(dict.fromkeys(langs))
    if config["mode"] == "independent":
        config["variants"] = 1
    check(
        type(config["variants"]) is int and 1 <= config["variants"] <= 5,
        "variants",
        "每套剪法支持 1 到 5 个版本",
    )
    low, high = 600, 1200
    if config["style"] in ("dw_romance", "dw_highlight"):
        highlight = config["style"] == "dw_highlight"
        check(PRODUCTS.get(config["product_id"]) == config["catalog"], "product",
              "请使用与入库产品对应的剧库")
        if not highlight:
            if romance_daily.active(data):
                romance_daily.normalize(data, config)
            else:
                check(config["mode"] == "independent" and config["intake"] == "review",
                      "config", "亲密戏前置使用独立剪辑，成片需人工审核")
        config["default_count"] = (config["recut"]["copies"] if romance_daily.active(config)
                                   else data.get("default_count", 5))
        check(
            type(config["default_count"]) is int and config["default_count"] > 0,
            "count", "默认制作条数须为正整数",
        )
        low, high = 60, 1800
    if config["style"] == recut_rank.STYLE:
        recut_rank.normalize(data, config)
        low, high = 600, 1800
        if config.get("edit_mode") == "parent_v1":
            low, high = 0, 1200
            check(type(config["max_seconds"]) is int and config["max_seconds"] > 0,
                  "duration", "请设置不超过 20 分钟的时长上限")
    if config["style"] == recap_board.STYLE:
        recap_board.normalize(data, config)
    a, b = config["min_seconds"], config["max_seconds"]
    if config["style"] in ("dw_highlight", recap_board.STYLE):
        optional_duration(a, b)
    else:
        check(type(a) is int and type(b) is int and low <= a <= b <= high,
              "duration", f"请填写 {low} 到 {high} 秒内的时长范围")
    automation.normalize(config, data)
    return config


class Store:
    def __init__(self, path, sources):
        self.path, self.sources = Path(path), sources
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite validates every view when upgrading legacy recut tables below.
        youtube_material.setup(self)
        with self.db() as db:
            db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS templates(id TEXT PRIMARY KEY,owner TEXT NOT NULL, config TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS drafts(token TEXT PRIMARY KEY,owner TEXT NOT NULL,expires REAL NOT NULL,
                template TEXT NOT NULL,items TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY, owner TEXT NOT NULL, actor TEXT NOT NULL,
                config TEXT NOT NULL,created TEXT NOT NULL, op TEXT NOT NULL,digest TEXT NOT NULL,
                token TEXT UNIQUE NOT NULL, UNIQUE(owner,op));
            CREATE TABLE IF NOT EXISTS targets(id TEXT PRIMARY KEY,batch TEXT NOT NULL REFERENCES batches(id),
                target TEXT NOT NULL,state TEXT NOT NULL DEFAULT '{}', stage TEXT NOT NULL DEFAULT '排队中',
                progress INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0, retry INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '', next_at REAL NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS target_batch ON targets(batch);
            CREATE INDEX IF NOT EXISTS target_queue ON targets(done,next_at);
            CREATE TABLE IF NOT EXISTS outputs(id TEXT PRIMARY KEY,target TEXT NOT NULL REFERENCES targets(id),
                output TEXT NOT NULL, intake TEXT NOT NULL DEFAULT '',intake_error TEXT NOT NULL DEFAULT '',
                next_at REAL NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS out_target ON outputs(target);
            CREATE INDEX IF NOT EXISTS out_pending ON outputs(intake,next_at);
            CREATE TABLE IF NOT EXISTS schedules(id TEXT PRIMARY KEY,source TEXT NOT NULL UNIQUE,created TEXT NOT NULL);
            INSERT OR IGNORE INTO schedules VALUES('daily-mobo','mobo-ai-cut.timer',datetime('now','+8 hours'));
            CREATE VIEW IF NOT EXISTS netshort_material_binding AS
              SELECT m.material_id, m.receipt_id, m.task_id, b.owner, b.id AS batch,
                json_extract(t.target,'$.content_id') AS short_play_id,
                json_extract(m.snapshot,'$.drama.series_code') AS series_code,
                json_extract(t.target,'$.language') AS language,
                json_extract(m.snapshot,'$.duration_ms') AS duration_ms, m.sha256
              FROM ai_youtube_final_material m JOIN outputs o ON m.task_id=o.id
                JOIN targets t ON t.id=o.target JOIN batches b ON b.id=t.batch
              WHERE m.state='ready' AND m.material_id<>'' AND m.receipt_id<>'' AND o.intake='sent'
                AND json_extract(b.config,'$.product_id')=3731
                AND json_extract(t.target,'$.catalog')='netshort'
                AND json_extract(t.target,'$.key')=json_extract(m.snapshot,'$.drama.source_key')
                AND json_extract(t.target,'$.content_id')=json_extract(m.snapshot,'$.request.content_id')
                AND json_extract(t.target,'$.language')=json_extract(m.snapshot,'$.request.language');
            CREATE TABLE IF NOT EXISTS netshort_social_draft(
              id TEXT PRIMARY KEY,owner TEXT NOT NULL,task TEXT NOT NULL REFERENCES outputs(id),
              lane TEXT NOT NULL,version INTEGER NOT NULL,updated TEXT NOT NULL,data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS ns_drafts_by_actor ON netshort_social_draft(owner,task,lane);
            CREATE TABLE IF NOT EXISTS recut_delivery(
              op TEXT PRIMARY KEY,bid TEXT NOT NULL, pairs TEXT NOT NULL, state TEXT NOT NULL,
              result TEXT NOT NULL, updated REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS recut_delivery_batch ON recut_delivery(bid);
            """)
        with self.db(True) as db:
            recut_schedule.setup(db)
            # Preserve the plan version and schedule slots for outstanding
            # deliveries. Never migrate batches, targets, or receipts.
            old = db.execute("""SELECT id,config FROM templates WHERE json_extract(config,'$.style')='hook'
                                AND json_extract(config,'$.deleted_at') IS NULL""").fetchall()
            for row in old:
                cfg = highlight_template(json.loads(row["config"]))
                db.execute("UPDATE templates SET config=? WHERE id=?", (packed(cfg), row["id"]))

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    def templates(self, actor, db=None):
        if db is None:
            with self.db() as db:
                return self.templates(actor, db)
        rows = db.execute(
            """SELECT owner,config FROM templates WHERE (owner=? OR ?)
               AND json_extract(config,'$.deleted_at') IS NULL ORDER BY rowid DESC""",
            (owner(actor), actor["admin"]),
        )
        result = []
        for row in rows:
            cfg = json.loads(row["config"])
            if "recut" in cfg:
                cfg["can_edit"] = owner(actor) == row["owner"]
            result.append(cfg)
        return result

    def control(self, actor, data, *, delete=False):
        """Change only the selected revision. Never delete the row used by handoff and receipts."""
        tid, version = data.get("id"), data.get("version")
        check(isinstance(tid, str) and type(version) is int, "template", "请选择有效模板和版本")
        enabled = False if delete else data.get("enabled")
        check(type(enabled) is bool, "switch", "请选择开启或关闭")
        with self.db(write=not enabled) as db:
            row = access(actor, db.execute("SELECT * FROM templates WHERE id=?", (tid,)).fetchone())
            cfg = json.loads(row["config"])
            check(not cfg.get("daily") and cfg.get("can_edit", True) and
                  ("recut" not in cfg or row["owner"] == owner(actor)), "owner", "当前模板只读", 403)
            check(not cfg.get("deleted_at"), "not_found", "模板已删除", 404)
            check(version == cfg["version"], "version", "模板已更新，请刷新后再操作", 409)
            if not delete and cfg["enabled"] == enabled:
                return cfg
            if not enabled:
                # Keep the original schedule and bindings. The existing version checks stop
                # new submissions, while accepted work and reconciliation keep their ledgers.
                stamp = now()
                cfg.update(enabled=False, version=version+1, updated_at=stamp)
                if delete:
                    cfg.update(deleted_at=stamp, deleted_by=owner(actor))
                db.execute("UPDATE templates SET config=? WHERE id=?", (packed(cfg),tid))
                return dict(id=tid, deleted=True) if delete else cfg

        # Re-enabling uses the ordinary product, destination and final version checks.
        # A recut's enable switch is its timer. A manual template stays manual.
        cfg["enabled"] = True
        if cfg["style"] == recut_rank.STYLE:
            cfg["recut"]["scheduled"] = True
        destinations = cfg.get("destinations", {})
        cfg["destination_versions"] = {
            automation.key(t): (destinations.get(automation.key(t)) or destinations.get(t["channel"])
                                or cfg.get("destination", {})).get("version")
            for t in automation.bindings(cfg.get("recut", {}))
        }
        return self.save(actor, cfg)

    def save(self, actor, data):
        config = normalize(data)
        tid = data.get("id")
        if tid:
            with self.db() as db:
                prior = json.loads(
                    access(actor, db.execute("SELECT * FROM templates WHERE id=?", (tid,)).fetchone())[
                        "config"
                    ]
                )
            # A page opened before the upgrade must not silently drop a saved cap or extra platforms.
            check(not prior.get("deleted_at"), "not_found", "模板已删除", 404)
            if "max_materials" not in data and "max_materials" in prior:
                config["max_materials"] = prior["max_materials"]
            check("recut" not in prior or isinstance(data.get("recut"),dict),
                  "config", "此模板已保存自动执行设置，请刷新后编辑", 409)
            if prior.get("recut", {}).get("targets"):
                check("targets" in data.get("recut", {}), "destination", "模板已关联多个发布模板，请刷新页面后再编辑", 409)
            if not config["enabled"] and all(prior.get(k) == v for k, v in config.items() if k != "enabled"):
                product = dict(name=prior["product_name"])
            else:
                product = self.sources.product(actor, config["product_id"])
        else:
            product = self.sources.product(actor, config["product_id"])
        if tid and romance_daily.active(prior) != romance_daily.active(config):
            check(False, "style", "自动亲密戏与手动剪辑请分别建计划")
        if tid and ("recut" in config or "recut" in prior):
            if {config["style"],prior["style"]} & {recap_board.STYLE,recut_rank.STYLE}:
                check(config["style"] == prior["style"], "style", "请新建独立的剪辑计划")
            with self.db() as db:
                check(db.execute("select owner from templates where id=?",(tid,)).fetchone()[0] == owner(actor),
                      "owner","请复制到本账号后设置自动发布",403)
        if "recut" in config:
            automation.freeze(self.sources.cat.platform, owner(actor), config, data, prior if tid else None)
        with self.db(True) as db:
            if tid:
                old = access(actor, db.execute("SELECT * FROM templates WHERE id=?", (tid,)).fetchone())
                prior = json.loads(old["config"])
                check(not prior.get("deleted_at"), "not_found", "模板已删除", 404)
                check(data.get("version") == prior["version"], "version", "模板已更新，请刷新后再编辑", 409)
                who, name, version = old["owner"], prior["owner"], prior["version"] + 1
            else:
                tid, who, name, version = ident("tpl_"), owner(actor), actor["name"], 1
            config.update(
                id=tid,
                version=version,
                owner=name,
                updated_at=now(),
                product_name=product["name"],
                daily=False,
                can_edit=True,
            )
            romance_daily.preserve_runs(config, prior if data.get("id") else None)
            recut_schedule.save_offset(db, config)
            db.execute(
                "INSERT INTO templates VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET config=excluded.config",
                (tid, who, packed(config)),
            )
        return config

    def _template(self, db, actor, tid, version, *, manual_recut=False):
        config = json.loads(
            access(actor, db.execute("SELECT * FROM templates WHERE id=?", (tid,)).fetchone())["config"]
        )
        check(
            not config.get("deleted_at") and config["version"] == version and (config["enabled"] or (
                manual_recut and config["style"] == recut_rank.STYLE
                and config["recut"]["source"] == recut_rank.PAID
                and owner(actor) == db.execute("SELECT owner FROM templates WHERE id=?", (tid,)).fetchone()[0]
            )),
            "template_changed",
            "模板已停用或变更，请重新预览",
            409,
        )
        return config

    def preview(self, actor, data, *, scheduled=False, manual_recut=False):
        with self.db() as db:
            config = self._template(db, actor, data.get("template_id"), data.get("version"),
                                    manual_recut=scheduled and manual_recut)
        check(config["style"] != recut_rank.STYLE or scheduled, "scheduled", "每日二剪按选材计划运行")
        self.sources.product(actor, config["product_id"])
        # An on-demand NetShort cut can use a flash-forward without changing
        # the saved long-form template or enabling any posting schedule.
        if data.get("highlight_opening") is True:
            check(config["catalog"] == "netshort" and config["product_id"] == netshort.PRODUCT
                  and config["style"] == "long" and config["mode"] == "independent"
                  and config["free_only"] and config["intake"] == "auto",
                  "highlight", "请使用麦芽独立连贯剧情模板")
            low = data.get("min_seconds", config["min_seconds"])
            high = data.get("max_seconds", config["max_seconds"])
            optional_duration(low, high)
            config.update(highlight_opening=True, min_seconds=low, max_seconds=high,
                          name=config["name"] + " · 剧情高光前置")
        if config["style"] in ("dw_romance", "dw_highlight"):
            for field in ("min_seconds", "max_seconds"):
                if field in data:
                    config[field] = data[field]
            normalize(config)
        if "recut" in config:
            with self.db() as db:
                check(db.execute("SELECT owner FROM templates WHERE id=?", (config["id"],)).fetchone()[0]
                      == owner(actor), "owner", "请复制到本人账号后发起制作", 403)
            if config.get("destination") and not config.get("destinations") and config["style"] != recut_rank.STYLE:
                from .recut_publish import resolve
                check(resolve(self.sources.cat.platform, owner(actor), config)["version"] == config["destination"]["version"],
                      "destination_changed", "发布模板已更新，请重新关联", 409)
            if config.get("destinations") or config.get("destination"):
                config["min_seconds"], config["max_seconds"] = recap_board.shared_duration(config)
                if config.get("highlight_opening"):
                    optional_duration(config["min_seconds"], config["max_seconds"])
                else:
                    normalize(config)
        kind = data.get("kind")
        if romance_daily.active(config):
            check(scheduled, "scheduled", "自动亲密戏按计划选剧，请使用独立手动模板试剪")
            at = data.get("scheduled_at") or config["recut"]["time"]
            items, config["board_summary"] = romance_daily.choose(self, config, datetime.now(TZ).date(), at)
            config["board_summary"]["scheduled_at"] = at
            if not items:
                return dict(token="", items=[], board_summary=config["board_summary"])
        elif config["style"] == recap_board.STYLE:
            items, config["board_summary"] = recap_board.preview(self, config, datetime.now(TZ).date(), scheduled=scheduled)
            if not items:
                return dict(token="", items=[], board_summary=config["board_summary"])
        elif kind=="rank" and scheduled and config.get("recut",{}).get("source")==automation.CATALOG:
            items=automation.ranked_preview(self,config,datetime.now(TZ).date())
        elif kind == "boards" or (kind is None and config.get("boards") and not data.get("rows")):
            check(config["catalog"] == "netshort" and config["product_id"] == netshort.PRODUCT,
                  "boards", "官网榜单仅适用于麦芽剧库")
            check(not data.get("rows"), "boards", "按榜单选剧时无需提交手填 ID")
            config.update(netshort.chart_settings(data.get("boards", config.get("boards")),
                                                 data.get("board_count", config.get("board_count", 1))))
            items, config["board_summary"] = self.sources.preview_boards(config)
            if not items:
                return dict(token="", items=[], board_summary=config["board_summary"])
        else:
            # A one-off manual run must not inherit the template's default chart selection.
            config.pop("boards", None)
            config.pop("board_count", None)
            kwargs = {"actor": actor} if config["style"] in ("dw_highlight", recut_rank.STYLE) else {}
            items = self.sources.preview(config, kind, data.get("rows"), **kwargs)
        token = ident("pre_")
        with self.db(True) as db:
            db.execute("DELETE FROM drafts WHERE expires<?", (time.time(),))
            db.execute(
                "INSERT INTO drafts VALUES(?,?,?,?,?)",
                (token, owner(actor), time.time() + 3600, packed(config), packed(items)),
            )
        return dict(
            token=token,
            **({"board_summary": config["board_summary"]} if "board_summary" in config else {}),
            items=[
                dict(
                    {k: v for k, v in item.items() if k != "source_key"},
                    episodes=len(item.get("episodes", [])),
                )
                for item in items
            ],
        )

    def create(self, actor, data, *, recut=None):
        op, token, items = data.get("operation_id"), data.get("token"), data.get("items")
        check(
            isinstance(op, str)
            and 1 <= len(op) <= 160
            and isinstance(token, str)
            and isinstance(items, list)
            and items,
            "submit",
            "请先预览并确认数量",
        )
        digest = hashlib.sha256(packed([token, items]).encode()).hexdigest()
        who = owner(actor)
        with self.db(True) as db:
            old = db.execute(
                "SELECT * FROM batches WHERE owner=? AND (op=? OR token=?)", (who, op, token)
            ).fetchone()
            if old:
                check(old["digest"] == digest, "conflict", "该预览已提交，数量变更请重新预览", 409)
                return dict(id=old["id"])
            draft = db.execute("SELECT * FROM drafts WHERE token=? AND owner=?", (token, who)).fetchone()
            check(draft and draft["expires"] > time.time(), "expired", "请重新预览剧集范围和数量", 409)
            config = highlight_template(json.loads(draft["template"]))
            if config["catalog"] == "netshort":
                self.sources.product(actor, 3731)
            once = bool(recut and recut.get('manual') is True)
            self._template(db, actor, config["id"], config["version"], manual_recut=once)
            if once:
                config['recut_once'] = True
            if "recut" in config and config["style"] != recut_rank.STYLE:
                board_day = config["board_summary"]["day"] if config["style"]==recap_board.STYLE else now()[:10]
                if romance_daily.active(config):
                    check(recut and recut["day"] == config["board_summary"]["day"] == board_day,
                          "scheduled", "选剧日期发生变化，请重新选剧", 409)
                    at = config["board_summary"]["scheduled_at"]
                    check(at == recut.get("scheduled_at"), "scheduled", "执行时间已变更", 409)
                    rows = romance_daily.inventory(db, config["id"], recut["day"], at)
                    available = romance_daily.remaining(rows,config["recut"]["daily"])
                if not recut:
                    # The automatic run uses slot 1. Manual orders never consume it.
                    number = db.execute("SELECT min(slot) FROM recut_run WHERE template=? AND day=?",
                                        (config["id"], board_day)).fetchone()[0]
                    recut = dict(day=board_day, slot=min(0, number or 0) - 1)
                recut.update(picks=[])
                if config["style"]==recap_board.STYLE or romance_daily.active(config):
                    recut.update(board=config["board_summary"])
                else:
                    recut.setdefault("source","manual")
            check(("recut" in config) == bool(recut), "scheduled", "批次来源不匹配")
            if recut:
                check(owner(actor)==db.execute("SELECT owner FROM templates WHERE id=?", (config["id"],)).fetchone()[0],
                      "owner","计划所属账号不符",403)
                config['recut_day']=recut['day']
                config['recut_slot']=recut.get('slot',1)
                config['recut_time']=recut.get('scheduled_at','')
            valid = {v["key"]: v for v in json.loads(draft["items"]) if not v["error"]}
            bid = ident("cb_")
            db.execute(
                "INSERT INTO batches VALUES(?,?,?,?,?,?,?,?)",
                (bid, who, packed(actor), packed(config), now(), op, digest, token),
            )
            seen = set()
            total = 0
            limit = config.get("max_materials")
            for v in items:
                check(
                    isinstance(v, dict) and type(v.get("count")) is int and v["count"] >= 0,
                    "count",
                    "请检查每行制作数量",
                )
                if v["count"] == 0:
                    continue
                total += v["count"]
                check(not limit or total <= limit, "max_materials",
                      f"单次剪辑素材上限为 {limit} 条，请调整各剧和语言的制作条数", 422)
                row = valid.pop(v.get("key"), None)
                check(row, "invalid_target", "请勿重复选择或添加未预览的剧目")
                signature = (row["content_id"], row["language"])
                check(
                    signature not in seen, "duplicate", "多行匹配到同一剧目版本，请合并数量或将重复行设为 0"
                )
                seen.add(signature)
                target = dict(
                    row, input_id=row["id"], key=row["source_key"], id=ident("t_"), count=v["count"]
                )
                if romance_daily.active(config):
                    check(total <= available and v["count"] <= row["count"], "count", "超出本次剩余制作数量", 409)
                if config["style"] == recap_board.STYLE:
                    check(v["count"] == 1, "count", "每剧仅制作一条，可另选剧目")
                if recut and config["style"]!=recut_rank.STYLE:
                    recut["picks"].append(dict(cid=row["content_id"], title=row["title"], rank=row.get("rank"),
                                                rid=row["id"], language=row["language"]))
                if recut and config['recut']['source']==recut_rank.PAID:
                    pick=next(v for v in recut['picks'] if v['mid']==row['id'])
                    target['channel_max_seconds']=pick['maximum']
                db.execute(
                    "INSERT INTO targets(id,batch,target) VALUES(?,?,?)",
                    (target["id"], bid, packed(target)),
                )
            check(seen, "empty", "请至少选择一条可制作的剧目")
            if recut:
                if recut.get('supersedes'):
                    # One active commission per slot. Keep both batches and the original
                    # frozen run. Any output or dispatch intent rules out replacement.
                    prior = db.execute("""SELECT r.* FROM recut_run r JOIN batches b ON b.id=r.bid
                        WHERE r.template=? AND r.day=? AND r.bid=? AND b.owner=? AND r.stage='停止交接'
                        AND json_extract(b.config,'$.recut_once')=1 AND json_extract(b.config,'$.edit_mode') IS NULL
                        AND NOT EXISTS(SELECT 1 FROM targets t LEFT JOIN outputs o ON t.id=o.target
                            WHERE t.batch=r.bid AND (NOT t.done OR o.id IS NOT NULL))
                        AND NOT EXISTS(SELECT 1 FROM recut_delivery d WHERE d.bid=r.bid)""",
                        (config['id'],recut['day'],recut['supersedes'],who)).fetchone()
                    check(once and prior and config.get('edit_mode')=='parent_v1',
                          'conflict', '原批次已有制作或交接记录，不能替换',409)
                    recut['superseded_run']=dict(prior)
                    db.execute("""UPDATE recut_run SET version=?,bid=?,info=?,stage='制作中',error='',updated=?
                                  WHERE bid=?""",(config['version'],bid,packed(recut),time.time(),prior['bid']))
                else:
                    db.execute("""INSERT INTO recut_run(template,day,slot,version,bid,info,stage,updated)
                    VALUES(?,?,?,?,?,?,'制作中',?)""",
                        (config['id'],recut['day'],config['recut_slot'],config['version'],bid,packed(recut),time.time()))
            db.execute("DELETE FROM drafts WHERE token=?", (token,))
            return dict(id=bid)

    def change(self, actor, bid, action, data):
        with self.db(True) as db:
            access(actor, db.execute("SELECT * FROM batches WHERE id=?", (bid,)).fetchone())
            if action == "retry" and data.get("target_id"):
                check(not romance_daily.active(json.loads(db.execute(
                    "SELECT config FROM batches WHERE id=?", (bid,)).fetchone()[0])),
                    "daily", "自动选剧缺额由原计划补选，避免重复制作", 409)
                cur = db.execute(
                    """UPDATE targets SET done=0,retry=1,error='',stage='等待重试',next_at=0,failures=0
                                  WHERE batch=? AND id=? AND done=1 AND error<>''""",
                    (bid, data["target_id"]),
                )
                check(cur.rowcount, "state", "该剧当前没有可重试的剪辑失败项", 409)
                return dict(count=1)
            ids = data.get("ids")
            check(
                isinstance(ids, list) and ids and all(isinstance(x, str) for x in ids),
                "ids",
                "请先选择成片",
            )
            count = 0
            for tid in set(ids):
                row = db.execute(
                    "SELECT o.* FROM outputs o JOIN targets t ON t.id=o.target WHERE t.batch=? AND o.id=?",
                    (bid, tid),
                ).fetchone()
                if not row:
                    continue
                if (
                    action == "approve"
                    and row["intake"] == "review"
                    or action == "retry"
                    and row["intake"] == "failed"
                ):
                    count += db.execute(
                        "UPDATE outputs SET intake='pending',intake_error='',failures=0,next_at=0 WHERE id=?",
                        (tid,),
                    ).rowcount
                elif action == "retry" and row["intake"] == "sent":
                    count += db.execute(
                        "UPDATE ai_youtube_final_material SET state='queued',copy_failures=0,next_at=0,error='' "
                        "WHERE task_id=? AND state='failed'",
                        (tid,),
                    ).rowcount
            check(count, "state", "所选成片当前没有可操作项，请刷新状态", 409)
            return dict(count=count)

    def media(self, actor, tid):
        with self.db() as db:
            row = access(
                actor,
                db.execute(
                    "SELECT b.owner,b.actor,o.output FROM outputs o JOIN targets t ON t.id=o.target "
                    "JOIN batches b ON b.id=t.batch WHERE o.id=?",
                    (tid,),
                ).fetchone(),
            )
            check(json.loads(row["output"])["status"] == "ready", "media", "成片尚未就绪", 409)
            return json.loads(row["actor"])
