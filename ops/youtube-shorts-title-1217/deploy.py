"""Reuse the scheduler-aware owner switch for the Shorts copy and static UI only."""
import argparse
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("owner", ROOT/"ops/social-trends-1217/deploy.py")
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)

def entries(group):
    owner.check(group=="youtube", "unexpected platform")
    for name, before in [
        ("shorts_copy.py","2c748fb4d223baf22b6ef75680e326a35d1cc99e"),
        ("shorts_store.py","1364ef4684c0767dc0b4db4f152e79d918b4a588"),
    ]:
        rel=Path("features/youtube_auto_publish")/name
        yield owner.MAIN/rel, before, (ROOT/rel).read_bytes()
    for name, before in [
        ("youtube-shorts.js","1867e737e6eeb0aa1328e6af7541c31b091aab21"),
        ("youtube-shorts.html","6bb65ffb7133f1a65ad84d87c7cdcc746a89bfad"),
    ]:
        for directory in (owner.MAIN/"static",owner.WEB):
            yield directory/name, before, (ROOT/"static"/name).read_bytes()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("check","apply","verify","rollback"))
    action=parser.parse_args().action
    sha=(owner.BASE/"commit").read_text().strip()
    owner.check(len(sha)==40 and owner.BASE==owner.DISK/("yt-shorts-title-"+sha[:12]),"release mismatch")
    owner.files=entries
    owner.OWNERS["youtube"]=[owner.PLANNER,owner.API]
    if action=="check":
        owner.ready("youtube")
    elif action=="verify":
        owner.verify("youtube","apply")
    else:
        owner.check(not Path("/run/pipeline-service-drain/drama-material-api.service.json").exists(),
                    "active API drain; keep current owner")
        owner.switch("youtube",action)
