"""Fetch a verified TT catalog using the existing restricted HK-to-CPU reader."""

import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

ROOT = Path("/data/tt-assignment")
SSH = [
    "ssh",
    "-T",
    "-n",
    "-o",
    "BatchMode=yes",
    "-o",
    "IdentitiesOnly=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ConnectTimeout=5",
    "-o",
    "UserKnownHostsFile=/etc/ai-backend-offload/known_hosts",
    "-i",
    "/etc/fb-page-assignment-v2/catalog_ed25519",
    "root@43.166.187.96",
]


def main():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = ROOT / "accounts.json.gz"
    for attempt in range(2):
        try:
            digest = subprocess.check_output(SSH + ["tt-assignment-sha"], timeout=20).decode().strip()
            break
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
            if attempt:
                raise
            print("tt_digest_retry", flush=True)
            time.sleep(2)
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid_generation")
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
        return
    raw = subprocess.check_output(SSH + ["tt-assignment-data"], timeout=90)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("snapshot_changed_during_transfer")
    from features.tt_assignment.service import Generation

    Generation(raw)
    with tempfile.NamedTemporaryFile(dir=ROOT, delete=False) as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, target)
    print("tt_catalog_received", digest, flush=True)


if __name__ == "__main__":
    main()
