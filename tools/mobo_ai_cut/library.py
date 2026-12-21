"""COS playback and official material registration. A request of unknown outcome is read back only."""

import base64
import hashlib
from pathlib import Path
from types import SimpleNamespace
import re
import requests

from common import APP, COS, PUBLIC, EDITOR, LANG, save, now, require, current, sha, service_settings
from director import verdict


class Artifacts:
    def __init__(self):
        from qcloud_cos import CosS3Client, CosConfig

        env = service_settings("drama-material-api")
        self.bucket = env["COS_BUCKET"]
        require(self.bucket == "ads-ai-1306474899" and env["COS_REGION"] == "ap-hongkong", "destination")
        self.client = CosS3Client(
            CosConfig(
                Region=env["COS_REGION"],
                SecretId=env["COS_SECRET_ID"],
                SecretKey=env["COS_SECRET_KEY"],
                Scheme="https",
            )
        )
        self.http = requests.Session()
        self.http.trust_env = False

    def put(self, path, key, md, mime):
        require(
            re.fullmatch(
                r"drama-materials/social/moboreels/\d{8}/[a-f0-9]{24}/(?:CODEX_MOBO_\d{8}_D_\d\d_\d+_[a-z]+\.mp4|watch-[a-f0-9]{12}\.html)",
                key,
            ),
            "object scope",
        )
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
        except Exception as e:
            if getattr(e, "get_status_code", lambda: 0)() != 404:
                raise
            url = self.client.get_presigned_url(
                Bucket=self.bucket, Key=key, Method="PUT", Expired=1800, SignHost=True
            )
            require(url.startswith(COS + key + "?"), "put destination")
            with path.open("rb") as f:
                p = self.http.put(
                    url,
                    data=f,
                    timeout=(14, 330),
                    allow_redirects=False,
                    headers={
                        "Content-Type": mime,
                        "Content-MD5": base64.b64encode(bytes.fromhex(md)).decode(),
                        "Content-Disposition": "inline",
                        "Cache-Control": "public,max-age=3600",
                    },
                )
                require(p.status_code == 200, "object status")
            head = self.client.head_object(Bucket=self.bucket, Key=key)
        require((head.get("ETag") or head.get("etag", "")).strip('"').lower() == md, "object hash mismatch")

    def video(self, path, key, qa):
        h = hashlib.sha256()
        with path.open("rb") as f:
            for b in iter(lambda: f.read(4194304), b""):
                h.update(b)
        require(h.hexdigest() == qa["sha"] and path.stat().st_size == qa["size"], "post-review change")
        self.put(path, key, qa["md"], "video/mp4")
        size = qa["size"]
        for a in (0, size // 2, size - 10000):
            with self.http.get(
                PUBLIC + key,
                headers={"Range": "bytes=%d-%d" % (a, a + 9999), "Accept-Encoding": "identity"},
                stream=True,
                allow_redirects=False,
                timeout=(9, 35),
            ) as r:
                require(
                    r.status_code == 206
                    and r.headers.get("Content-Range") == "bytes %d-%d/%d" % (a, a + 9999, size)
                    and r.headers["Content-Type"].startswith("video/mp4")
                    and "attachment" not in r.headers.get("Content-Disposition", "")
                    and len(r.content) == 10000
                    and (a or b"moov" in r.content),
                    "media playback",
                )

    def page(self, path, prefix):
        raw = path.read_bytes()
        key = prefix + "watch-" + hashlib.sha256(raw).hexdigest()[:12] + ".html"
        self.put(path, key, hashlib.md5(raw).hexdigest(), "text/html; charset=utf-8")
        p = self.http.get(PUBLIC + key, allow_redirects=False, timeout=(9, 30))
        require(
            p.status_code == 200 and p.content == raw and "text/html" in p.headers["Content-Type"],
            "page integrity",
        )
        return PUBLIC + key


def valid_owner(rt):
    require(
        rt.app.AD_MATERIAL_SOURCE_API_URL == "https://aa.yingliangads.com/api/material/source"
        and bool(rt.app.AD_MATERIAL_SOURCE_API_TOKEN)
        and str(rt.app.AD_MATERIAL_FINAL_USER_ID) == str(EDITOR),
        "material service",
    )
    require(rt.q("SELECT JSON_ARRAY(name) FROM DB.ads_apps_setting WHERE id=3642") == [[APP]], "product")
    require(
        len(
            rt.q(
                "SELECT JSON_ARRAY(sub_user_id) FROM DB.admin_user_group WHERE status=0 AND sub_user_id=248 AND substring_index(lower(email),'@',1) in ('gaoyuan','gao.yuan','yuan.gao','gaoyuan12356416') GROUP BY sub_user_id"
            )
        )
        == 1,
        "owner",
    )


def request(meta, n, row, qa, mark):
    require(verdict(qa, mark), "failed review")
    s = qa["spec"]
    key = meta["prefix"] + s["file"]
    require(
        1 <= n <= meta["target"]
        and ("board_day" not in meta or
             (row["rec_day"] == meta["board_day"] and row["rec_resource"] == row["resource"]
              and 1 <= row["take"] <= meta["resources"].get(row["resource"], 0)))
        and s["sid"] == row["sid"]
        and s["lang"] == LANG[row["lang_id"]][0]
        and s["name"] == row["name"]
        and s["tag"] == meta["tag"]
        and s["file"] == f"{meta['tag']}_{n:02}_{row['sid']}_{s['lang']}.mp4"
        and all(0 < e[0] < row["pay"] for e in s["list"]),
        "asset binding",
    )
    return dict(
        app_id=3642,
        country=s["country"],
        language=s["lang"],
        content_id=s["sid"],
        content_sign=sha("mobo-social-creative-v1|" + s["sid"] + "|" + qa["sha"]),
        url=COS + key,
        name=s["file"],
        user_id=EDITOR,
        initiator=EDITOR,
        category="dramawave_post",
        tag_name=s["name"],
        remark="creator=Codex | batch=" + meta["tag"] + " | item=%02d" % n,
    )


def reconcile(rt, slot):
    from features.video_editing.material_source import _literal

    req = slot["req"]
    cols = [
        "id",
        "product",
        "type",
        "data_source_id",
        "data_source",
        "content_sign",
        "category",
        "language",
        "url",
        "name",
        "user_id",
        "initiator",
        "is_delete",
        "remark",
        "tag_name",
        "video_duration",
    ]
    hits = rt.q(
        "SELECT JSON_OBJECT("
        + ",".join("'" + c + "',\x60" + c + "\x60" for c in cols)
        + ") FROM DB.ads_custom_source WHERE content_sign="
        + _literal(req["content_sign"])
        + " LIMIT 3"
    )
    if not hits:
        return False
    require(len(hits) == 1, "duplicate sign")
    item = hits[0]
    expected = {
        k: req[k]
        for k in (
            "category",
            "language",
            "name",
            "url",
            "content_sign",
            "user_id",
            "initiator",
            "remark",
            "tag_name",
        )
    }
    expected.update(product=APP, type=2, is_delete=0, data_source_id=req["content_id"], data_source=6)
    require(all(str(item[k]) == str(v) for k, v in expected.items()), "formal row mismatch")
    require(str(item["id"]).isdigit(), "invalid id")
    slot["material"] = str(item["id"])
    rid = slot.get("receipt")
    if not rid:
        links = rt.q(
            "SELECT JSON_ARRAY(id) FROM DB.ads_source WHERE source_type=3 AND source_id="
            + str(item["id"])
            + " LIMIT 2"
        )
        if len(links) != 1:
            return True
        rid = slot["receipt"] = str(links[0][0])
    require(str(rid).isdigit(), "invalid receipt")
    links = rt.sql.receipt(str(rid))
    if not links:
        return True
    require(
        len(links) == 1
        and str(links[0]["id"]) == str(rid)
        and str(links[0]["source_id"]) == slot["material"]
        and str(links[0]["source_type"]) == "3",
        "receipt conflict",
    )
    from edit_duration import record, resolve
    if slot.get("mark"):
        slot["duration_stored"] = record(slot)
    seconds, origin = resolve(slot, item.get("video_duration"))
    slot.update(state="waiting_duration", seconds=seconds or 0, duration_source=origin)
    if seconds:
        slot.update(state="verified", verified_at=now().isoformat())
    return True


def advance(rt, cos, path, slot):
    from features.video_editing.material_source import MaterialSource

    req = slot["req"]
    if slot["state"] == "reviewed":
        require(verdict(slot["qa"], slot["mark"]), "mark changed")
        asset = Path(slot["folder"]) / req["name"]
        current(rt, slot["row"])
        cos.video(asset, req["url"][len(COS) :], slot["qa"])
        slot.update(state="online", online_at=now().isoformat())
        save(path, slot)
    if slot["state"] == "online":
        if not reconcile(rt, slot):
            valid_owner(rt)
            current(rt, slot["row"])
            client = MaterialSource(SimpleNamespace(app=rt.app, store=None))
            slot.update(state="uncertain", sent_at=now().isoformat())
            # Persist BEFORE calling the external service. Never POST on restart from this state.
            save(path, slot)
            status, rid, _ = client.post(req)
            if status == "accepted" and str(rid).isdigit():
                slot.update(state="accepted", receipt=str(rid))
            slot["api_state"] = str(status)[:36]
            save(path, slot)
        else:
            if slot["state"] == "online":
                slot["state"] = "uncertain"
            save(path, slot)
    if slot["state"] != "verified":
        reconcile(rt, slot)
        save(path, slot)
