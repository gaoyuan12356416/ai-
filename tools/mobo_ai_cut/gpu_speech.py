"""Optional HK speech worker. Send mono PCM only, verify the pinned host and response."""

import hashlib
import json
import re
import subprocess
import time
import wave

from common import ROOT, require

CONFIG = ROOT / "speech"
LIMIT = 32000 * 600


def validate_response(result, digest, seconds, lang):
    require(result.get("digest") == digest and result.get("engine") == "hk-large-v3", "ASR reply")
    require(
        re.fullmatch("[a-z]{2,3}", result["language"]) and (not lang or result["language"] == lang),
        "ASR language",
    )
    require(isinstance(result["lines"], list) and len(result["lines"]) < 4000, "ASR result size")
    for start, stop, text, words in result["lines"]:
        require(
            0 <= start <= stop <= seconds + 1 and isinstance(text, str) and isinstance(words, list),
            "ASR times",
        )
        for a, b, w in words:
            require(0 <= a <= b <= seconds + 1 and isinstance(w, str), "ASR words")
    return result


def offload(wav, lang):
    # One GPU decoder. Other processes should use CPU immediately instead of
    # transferring a whole episode and waiting for a busy device.
    import fcntl

    if not (CONFIG / "enabled").is_file():
        return
    try:
        with (CONFIG / "device.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return _send(wav, lang)
    except OSError:
        return


def _send(wav, lang):
    if not (CONFIG / "enabled").is_file() or not 0 < wav.stat().st_size < LIMIT:
        return
    try:
        with wave.open(str(wav), "rb") as stream:
            require(stream.getparams()[:3] == (1, 2, 16000), "speech format")
            pcm = stream.readframes(stream.getnframes())
        digest = hashlib.sha256(pcm).hexdigest()
        hdr = json.dumps(dict(lang=lang, size=len(pcm), digest=digest)).encode() + b"\n"
        args = [
            "/usr/bin/ssh",
            "-F",
            "/dev/null",
            "-T",
            "-i",
            str(CONFIG / "worker"),
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "UserKnownHostsFile=" + str(CONFIG / "known_hosts"),
            "mobo-asr@43.154.250.89",
            "transcribe",
        ]
        start = time.monotonic()
        proc = subprocess.run(args, input=hdr + pcm, capture_output=True, timeout=65, check=True)
        require(len(proc.stdout) < 2**21, "ASR size")
        result = json.loads(proc.stdout)
        if result.get("busy"):
            print("speech CPU fallback: HK busy", flush=True)
            return
        result = validate_response(result, digest, len(pcm) / 32000, lang)
        print(
            "speech HK",
            digest[:10],
            round(len(pcm) / 32000, 1),
            round(time.monotonic() - start, 2),
            flush=True,
        )
        return result
    except Exception as exc:
        print("speech CPU fallback", type(exc).__name__, flush=True)
