"""Deliver a single Feishu DM when the frozen 24-hour run reaches terminal outcomes."""
import fcntl
import json
import os
import sqlite3
import sys
import time
import uuid
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path("/mnt/data-disk/fb-ai-label")
BJ = timezone(timedelta(hours=8))


def beijing(epoch):
    return datetime.fromtimestamp(epoch, BJ).strftime("%m月%d日 %H:%M:%S")


def main():
    recipient, requested_end = sys.argv[1], int(sys.argv[2])
    receipt = ROOT / f"notification-{requested_end}.json"
    with (ROOT / f"notification-{requested_end}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if receipt.exists():
            return
        while True:
            with closing(sqlite3.connect((ROOT / "labels.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                end = db.execute("SELECT value FROM config WHERE name='history_end'").fetchone()[0]
                scanned = db.execute("SELECT value FROM config WHERE name='scan_to'").fetchone()[0]
                if end != requested_end or scanned < end:
                    raise RuntimeError("historical window mismatch")
                summary = dict(db.execute("SELECT state,count(*) FROM labels WHERE historical=1 GROUP BY state"))
                if summary and set(summary) <= {"accepted","unavailable"}:
                    issues = Counter()
                    for reason, n in db.execute("SELECT reason,count(*) FROM labels WHERE historical=1 AND state='unavailable' GROUP BY reason"):
                        if reason == "no_eligible_authorization" or ":190:" in reason or ":200:" in reason or ":10:" in reason:
                            issues["Page 授权不可用或权限不足"] += n
                        elif reason.startswith(("resolve:", "page_lookup:")):
                            issues["未能从该 Page 确认对应帖子"] += n
                        else:
                            issues["Meta 拒绝更新"] += n
                    break
            time.sleep(20)
        ok, failed = summary.get("accepted", 0), summary.get("unavailable", 0)
        msg = (f"FB 帖子 AI 标签补标已结束\n"
               f"北京时间 {beijing(end - 86400)} 至 {beijing(end)}\n"
               f"已发布帖子共 {ok+failed:,} 条。Meta 已接受补标 {ok:,} 条，未成功 {failed:,} 条。")
        if issues:
            msg += "\n" + "\n".join(f"· {reason} {n:,} 条" for reason, n in issues.items())
        msg += "\n\n后续新帖按 Page 管理页右上角「发布时添加 AI 标签」开关执行，默认已勾选。\nhttps://ai.yingliangads.com/fb-pages.html"
        sys.path.insert(0, "/root/codex_test")
        from fb_page_ad_restriction_report import tenant_access_token, post_json, FEISHU_BASE_URL
        conf = json.loads(Path("/root/.codex/plugins/feishu/config.json").read_text())
        if conf.get("appId") != "cli_a96d87091579dbd2":
            raise RuntimeError("unexpected sending app")
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"fb-ai-label/{end}/{recipient}"))
        payload = {"receive_id":recipient, "msg_type":"text", "uuid":key,
                   "content":json.dumps({"text":msg}, ensure_ascii=False)}
        result = post_json(FEISHU_BASE_URL + "/im/v1/messages?receive_id_type=open_id", payload,
                           token=tenant_access_token(conf))
        mid = (result.get("data") or {}).get("message_id")
        if result.get("code") != 0 or not mid:
            raise RuntimeError("Feishu receipt missing: " + str(result.get("code")))
        tmp = receipt.with_suffix(".new")
        tmp.write_text(json.dumps({"message_id":mid,"accepted_at":int(time.time()),"recipient":recipient,
                                   "summary":summary, "failures":dict(issues)}, ensure_ascii=False))
        os.replace(tmp, receipt)
        print("Feishu accepted", mid, flush=True)


if __name__ == "__main__":
    main()
