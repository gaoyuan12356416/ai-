"""Daily edits. Operational data lives off the root partition."""

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

TZ = dt.timezone(dt.timedelta(hours=8))
ROOT = Path("/mnt/data-disk/mobo-ai-cut")
LIVE = Path("/root/drama_material_service")
HERE = Path(__file__).resolve().parent
PUBLIC = "https://ads-ai.yingliang.tech/"
COS = "https://ads-ai-1306474899.cos.ap-hongkong.myqcloud.com/"
APP = "社媒moboreel"
EDITOR = 248
LEGACY_TARGET = 50
LANG = {
    3: ("en", "US", "Earlier", "Continue on MoboReels"),
    4: ("es", "ES", "Antes", "Sigue la historia en MoboReels"),
    5: ("pt", "BR", "Antes", "Continue no MoboReels"),
    6: ("fr", "FR", "Plus tôt", "Voir la suite sur MoboReels"),
    7: ("ru", "RU", "Ранее", "Продолжение в MoboReels"),
    8: ("it", "IT", "Prima", "Continua su MoboReels"),
    9: ("ja", "JP", "それより前", "続きは MoboReels で"),
    11: ("id", "ID", "Sebelumnya", "Tonton lanjutannya di MoboReels"),
    13: ("vi", "VN", "Trước đó", "Xem tiếp trên MoboReels"),
    14: ("ko", "KR", "그보다 앞서", "MoboReels에서 계속 보기"),
    15: ("tl", "PH", "Bago nito", "Panoorin pa sa MoboReels"),
    16: ("de", "DE", "Zuvor", "Weiter auf MoboReels"),
    22: ("tr", "TR", "Daha önce", "Devamı MoboReels’te"),
}


def now():
    return dt.datetime.now(TZ)


def load(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save(p, x):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=p.parent, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(x, f, ensure_ascii=False, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, p)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def require(cond, msg):
    if not cond:
        raise ValueError(msg)


def service_settings(service):
    pid = (
        subprocess.check_output(["systemctl", "show", "-p", "MainPID", "--value", service], timeout=15)
        .decode()
        .strip()
    )
    require(pid.isdigit() and int(pid) > 0, "inactive " + service)
    data = Path("/proc", pid, "environ").read_bytes().decode("utf8", "ignore")
    return dict(x.split("=", 1) for x in data.split("\0") if "=" in x)


def setup():
    os.umask(0o077)
    # Spawned editors inherit this path before their first import. Keep this
    # package ahead of unrelated backend modules.
    paths = [
        str(HERE),
        "/opt/ai-video-editing/current",
        "/opt/moboreels-library/current",
        str(LIVE),
        "/opt/moboreels-social-daily-report/current/features/moboreels_daily_report",
    ]
    sys.path[:] = paths + [p for p in sys.path if p not in paths]
    import features

    if str(LIVE / "features") not in features.__path__:
        features.__path__.append(str(LIVE / "features"))
    from features.moboreels_library.settings import Settings, read_env_file
    from features.moboreels_library.catalog import Catalog
    from features.moboreels_library.db import Database
    from features.moboreels_library.content_tools import ContentTools
    from features.moboreels_library.provider import ProviderClient
    from features.video_editing.material_source import ReadOnlyCatalog

    cfg = read_env_file(str(LIVE / ".env"))
    cfg.update(service_settings("drama-material-api"))
    app = SimpleNamespace(**cfg)
    sql = ReadOnlyCatalog(app)

    def query(s):
        return sql.query(s.replace("DB.", sql.database + "."))

    s = Settings.from_env()
    cat = Catalog(s, Database(s))
    ct = ContentTools(s, cat, ProviderClient(s))
    return SimpleNamespace(settings=s, cat=cat, ct=ct, sql=sql, app=app, q=query)


def current(rt, row):
    if row.get("take"):
        require(rt.cat.db.recommendation_resource_ids([row["sid"]]).get(row["sid"]) == row["resource"],
                "recommended resource changed")
    fresh = rt.cat.db.read_catalog_ids([row["sid"]]).get(row["sid"])
    require(
        fresh
        and fresh["is_show"] == 1
        and fresh["lang_id"] == row["lang_id"]
        and fresh["payepisfrom"] == row["pay"]
        and fresh["story_name"] == row["name"]
        and (
            not fresh.get("source_publish_time")
            or fresh["source_publish_time"] <= now().strftime("%Y-%m-%d %H:%M:%S")
        ),
        "catalog changed or not available",
    )
    return fresh
