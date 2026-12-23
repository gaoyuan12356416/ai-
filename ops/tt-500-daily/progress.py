"""Daily, read-only TT personal-account progress. Only --send can contact Feishu."""
import argparse
import gzip
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from features.post_daily_report.delivery import (
    DefiniteFailure, DeliveryStore, DeliveryUnknown, send_card,
)

BJ = timezone(timedelta(hours=8))
DISK = Path("/mnt/data-disk")
ROOT = DISK / "tt-500-daily"
FEISHU = "/root/.codex/plugins/feishu/config.json"
LANG = {
    "ro": "罗马尼亚语", "es": "西班牙语", "en": "英语", "ja": "日语",
    "pl": "波兰语", "ru": "俄语", "fr": "法语", "ko": "韩语", "de": "德语",
    "id": "印尼语", "pt-br": "巴西葡语", "it": "意大利语", "th": "泰语",
    "ar": "阿拉伯语", "tr": "土耳其语", "cs": "捷克语", "el": "希腊语",
    "zh-tw": "繁体中文", "ms": "马来语", "vi": "越南语", "hi": "印地语", "tl": "菲律宾语",
}


def norm(value):
    key = (value or "").strip().lower().replace("_", "-")
    return {"jp": "ja", "pt": "pt-br", "cz": "cs", "zh-hant": "zh-tw",
            "fil": "tl", "v": "vi"}.get(key, key)


def allocate(weights, initial, goal):
    """Keep the existing accounts, apportion the final stock by largest remainder."""
    if sum(initial.values()) > goal or not sum(weights.values()):
        raise ValueError("invalid_plan")
    left, fixed = set(initial) | set(weights), {}
    while left:
        slots = goal - sum(fixed.values())
        total = sum(weights.get(k, 0) for k in left)
        floor = {k for k in left if initial.get(k, 0)*total > slots*weights.get(k, 0)}
        if floor:
            fixed.update({k: initial[k] for k in floor})
            left -= floor
            continue
        if not total:
            raise ValueError("missing_spend")
        parts = {k: divmod(slots*weights.get(k, 0), total) for k in left}
        fixed.update({k: q for k, (q, _) in parts.items()})
        for k in sorted(left, key=lambda x: (-parts[x][1], x))[:goal-sum(fixed.values())]:
            fixed[k] += 1
        break
    return {k: fixed[k] for k in sorted(fixed) if fixed[k]}


def readonly(path):
    c = sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=5)
    c.execute("PRAGMA query_only=ON")
    c.execute("BEGIN")
    return c


def snapshot(tenant, client_id, root=DISK):
    with closing(readonly(root/"tt-promotion/promotion.sqlite3")) as db:
        row = db.execute("SELECT account_ids_json FROM promotion_channel_directory WHERE tenant=?",
                         (tenant,)).fetchone()
        if not row or not isinstance(json.loads(row[0]), list):
            raise ValueError("channel_directory_unavailable")
        members = set(map(str, json.loads(row[0])))
        settings = {str(k): (language, enabled) for k, language, enabled in db.execute(
            "SELECT account_id,language,enabled FROM promotion_channel_setting WHERE tenant=?", (tenant,))}
    with closing(readonly(root/"tt-post-publisher/tt-post.sqlite3")) as db:
        legacy = dict(db.execute("SELECT account_id,drama_language FROM tt_post_account_setting"))
    # No account credentials, names or stable account identifiers leave this function.
    counts, channels, identities = Counter(), set(), set()
    defaults = 0
    with closing(readonly(root/"tt-accounts/state/accounts.sqlite3")) as db:
        rows = db.execute("""SELECT b.channel_id,a.open_id FROM channel_bindings b
            JOIN accounts a ON a.id=b.account_id AND a.tenant_key=b.tenant
            WHERE b.tenant=? AND a.client_id=? AND a.disconnected=0 AND a.verified>0
            ORDER BY b.channel_id""", (tenant, client_id))
        for channel, identity in rows:
            channel = str(channel)
            lang, enabled = settings.get(channel, (None, None))
            if (channel not in members or enabled == 0 or channel in channels or
                    not identity or identity in identities):
                continue
            code = norm(lang) or norm(legacy.get(channel))
            defaults += int(not code)
            counts[code or "en"] += 1
            channels.add(channel)
            identities.add(identity)
    if members and not channels:
        raise ValueError("channel_identity_mismatch")
    data = dict(counts=dict(counts), defaults=defaults, excluded=len(members-channels))
    # The ad-identity export is secondary. It never determines creation progress.
    try:
        with gzip.open(root/"tt-assignment/state/accounts.json.gz", "rt", encoding="utf-8") as f:
            ads = json.load(f)
        if str(ads["product_id"]) == "1479":
            stamp = datetime.fromtimestamp(ads["checked_at"], BJ).strftime("%m-%d %H:%M")
            matched = channels.intersection(str(x["channel"]) for x in ads["channels"])
            data.update(matched=len(matched), checked=stamp)
    except (OSError, EOFError, ValueError, KeyError, TypeError, OverflowError):
        pass
    return data


def md(body):
    return {"tag": "div", "text": {"tag": "lark_md", "content": body}}


def make_card(day, plan, data, previous=None):
    title = "DramaWave TT 个号进度 · " + day
    elements = []
    if not data:
        elements.append(md("**本次未能读取在册个号，进度暂缺。**\n请核对后台授权与推广频道数据，本次不更新上次统计。"))
        color = "orange"
    else:
        counts, targets = Counter(data["counts"]), plan["targets"]
        total, goal = sum(counts.values()), plan["goal"]
        remaining = max(goal-total, 0)
        gaps = {k: max(t-counts[k], 0) for k, t in targets.items()}
        short = sum(gaps.values())
        color = "green" if not short else "blue"
        before, label = sum(plan["initial"].values()), "较启动时"
        if previous:
            label, before = "较"+previous[0][5:]+"播报", previous[1]
        summary = f"**在册 {total} / {goal} 个（{total/goal:.1%}）**　{label} {total-before:+d} 个"
        if not remaining:
            summary += "\n**总量已达标**" + ("，请核对各语言分布。" if short else "，各语言目标均已达成。")
        else:
            summary += f"\n**还需新建 {remaining} 个**"
        if short > remaining:
            summary += f"\n分语言共缺 {short} 个，另有 {short-remaining} 个可先核对语言，避免超建。"
        elements.append(md(summary))
        lines, done = [], []
        for k in sorted(targets, key=lambda x: (-gaps[x], -targets[x], x)):
            name = LANG.get(k, k)
            if gaps[k]:
                lines.append(f"{name}　{counts[k]}/{targets[k]}　**缺 {gaps[k]}**")
            else:
                done.append(f"{name} {counts[k]}/{targets[k]}")
        if lines:
            elements.extend([{"tag": "hr"}, md("**待补语言（在册 / 目标）**\n" + "\n".join(lines))])
        if done:
            elements.append(md("**已达标**　" + "、".join(done)))
        outside = sum(n for k, n in counts.items() if k not in targets)
        notes = []
        if outside:
            notes.append(f"目标以外的语言有 {outside} 个。")
        if data["defaults"]:
            notes.append(f"英语含 {data['defaults']} 个默认值，请核对新号的剧语言。")
        if data["excluded"]:
            notes.append(f"另有 {data['excluded']} 个频道暂停或未匹配已授权个号，未计入。")
        if gaps.get("ro") or gaps.get("el"):
            notes.append("批量设置剧语言时可直接填 ro（罗马尼亚语）或 el（希腊语）。")
        if notes:
            elements.append(md("\n".join(notes)))
        matched = (f"其中 {data['matched']} 个已入选广告选号池（{data['checked']}）。"
                   if "matched" in data else "广告选号池暂未核实。")
        elements.append({"tag": "note", "elements": [{"tag": "plain_text",
            "content": "统计已授权、已加入且启用的推广频道。" + matched + "\n目标按" +
                       plan["window"] + "的 TT App 和 W2A 消耗固定分配。"}]})
        elements.append({"tag": "action", "actions": [
            {"tag": "button", "type": "primary", "text": {"tag": "plain_text", "content": "核对频道语言"},
             "url": "https://ai.yingliangads.com/tt-promotion-channels.html"}]})
    return {"config": {"wide_screen_mode": True}, "header": {"template": color,
            "title": {"tag": "plain_text", "content": title}}, "elements": elements}


def deliver(plan, day, data, state, sender):
    """A crash after claim or an unknown response requires receipt reconciliation."""
    group = plan["chat_id"]
    store = DeliveryStore(state/"receipts.sqlite3", namespace="tt-500-daily")
    try:
        store.db.execute("""CREATE TABLE IF NOT EXISTS daily(
            day TEXT PRIMARY KEY, total INTEGER, payload TEXT NOT NULL)""")
        store.db.commit()
        prior = store.db.execute("""SELECT d.day,d.total FROM daily d
            JOIN delivery r ON d.day=r.report_date
            WHERE d.day<? AND r.chat_id=? AND r.status='sent' AND d.total IS NOT NULL
            ORDER BY d.day DESC LIMIT 1""", (day, group)).fetchone()
        item = store.db.execute("SELECT payload FROM daily WHERE day=?", (day,)).fetchone()
        if item:
            card = json.loads(item[0])
        else:
            card = make_card(day, plan, data, prior)
            total = sum(data["counts"].values()) if data else None
            with store.db:
                store.db.execute("INSERT INTO daily VALUES(?,?,?)",
                                 (day, total, json.dumps(card, ensure_ascii=False)))
        key = store.claim(day, group)
        if key is None:
            return {"status": "already_sent"}
        try:
            receipt = sender(FEISHU, group, card, key)
            message = receipt.get("message_id")
            if not message:
                raise DeliveryUnknown("missing_message_id")
        except DefiniteFailure as exc:
            store.finish(day, group, "failed", detail=str(exc))
            raise
        except Exception as exc:
            store.finish(day, group, "unknown", detail=type(exc).__name__)
            raise DeliveryUnknown("reconcile_before_resending") from None
        store.finish(day, group, "sent", message_id=message)
        return {"status": "sent", "message_id": message}
    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=ROOT/"plan.json")
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    expected = allocate(plan["cents"], plan["initial"], plan["goal"])
    if expected != plan["targets"]:
        raise ValueError("target_mismatch")
    day = datetime.now(BJ).date().isoformat()
    try:
        data = snapshot(plan["tenant"], plan["client_id"])
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        print("inventory_error="+type(exc).__name__, file=sys.stderr)
        data = None
    if not args.send:
        print(json.dumps(dict(data=data, card=make_card(day, plan, data)), ensure_ascii=False))
        return 0 if data else 1
    try:
        result = deliver(plan, day, data, ROOT/"state", send_card)
    except DeliveryUnknown:
        print("delivery_unconfirmed; check original receipt", file=sys.stderr)
        return 3
    except DefiniteFailure as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
