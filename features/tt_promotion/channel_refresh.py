"""Run the same account, homepage and portrait collectors as their hourly timers."""
import json
import os
from pathlib import Path
import subprocess

UNIT = "tt-promotion-channel-refresh.service"
RECEIPT = Path("/run/tt-promotion-channel-refresh/status.json")
STEPS = (
    ("账号状态", "socialkit-tiktok-account-sync.service"),
    ("主页资料与粉丝数", "tt-promotion-homepage-bios.service"),
    ("收入画像", "tt-promotion-profile.service"),
)


def systemctl(*args, **kwargs):
    return subprocess.run(["/usr/bin/systemctl", "--no-ask-password", *args], **kwargs)


def status():
    result = systemctl("show", UNIT, "-p", "ActiveState", "-p", "InvocationID", "-p", "Job",
                       check=True, capture_output=True, text=True, timeout=5)
    unit = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    try:
        receipt = json.loads(RECEIPT.read_text(encoding="utf-8"))
    except FileNotFoundError:
        receipt = {}
    active = unit["ActiveState"]
    if active in ("activating", "active", "deactivating") or unit.get("Job") not in (None, "", "0"):
        current = receipt if receipt.get("id") == unit.get("InvocationID") else {}
        return {"state": "running", "step": current.get("step") or "准备刷新"}
    failures = list(receipt.get("failed", []))
    if receipt.get("step"):
        failures.append(receipt["step"])
    if active == "failed" or failures:
        return {"state": "failed", "failed": failures or ["刷新任务"]}
    return {"state": "complete" if receipt else "idle", "failed": []}


def start():
    # systemd joins concurrent start requests, including starts from different tabs.
    systemctl("start", "--no-block", UNIT, check=True, capture_output=True, timeout=8)
    return {"state": "running", "step": "准备刷新"}


def collect():
    receipt = {"id": os.environ["INVOCATION_ID"], "failed": []}

    def save(step):
        receipt["step"] = step
        temp = RECEIPT.with_suffix(".tmp")
        temp.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        temp.replace(RECEIPT)

    for label, unit in STEPS:
        save(label)
        if systemctl("start", unit).returncode:
            receipt["failed"].append(label)
    save("")
    return int(bool(receipt["failed"]))


if __name__ == "__main__":
    raise SystemExit(collect())
