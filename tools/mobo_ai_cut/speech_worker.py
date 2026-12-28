"""Local, single-inference GPU service. Accept bounded PCM buffers over a private Unix socket."""
import gc
import hashlib
import json
import os
import re
import socket
import socketserver
import subprocess
import sys
import time

SOCKET = "/run/mobo-asr/worker.sock"
MODEL = "/data/gaoyuan-studio/models/faster-whisper-large-v3"
LIMIT = 600 * 32000
engine = None
last_active = 0


def packet(reader):
    line = reader.readline(300)
    hdr = json.loads(line)
    size, lang = hdr["size"], hdr["lang"]
    if type(size) is not int or not 0 < size < LIMIT or size % 2:
        raise ValueError("size")
    if lang is not None and not re.fullmatch("[a-z]{2,3}", lang):
        raise ValueError("language")
    pcm = reader.read(size)
    if len(pcm) != size or hashlib.sha256(pcm).hexdigest() != hdr["digest"]:
        raise ValueError("short or mismatched audio")
    return line, hdr, pcm


def relay():
    if os.environ.get("SSH_ORIGINAL_COMMAND") != "transcribe":
        sys.exit(2)
    line, _, pcm = packet(sys.stdin.buffer)
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(58)
        client.connect(SOCKET)
        client.sendall(line)
        client.sendall(pcm)
        sys.stdout.buffer.write(client.makefile("rb").read(2**21))


def infer(hdr, pcm):
    global engine, last_active
    stats = subprocess.check_output(
        ["/usr/bin/nvidia-smi", "--query-gpu=memory.free,utilization.gpu",
         "--format=csv,noheader,nounits", "-i", "0"], timeout=5)
    free, util = [int(i) for i in stats.split(b",")]
    # Other GPU users no longer displace an editing request to CPU. Keep the
    # separate loading and resident-model memory floors and single decoder.
    if free < (5800 if engine is None else 3000):
        if free < 3000:
            engine = None
            gc.collect()
        return {"busy": True}
    from faster_whisper import WhisperModel
    import numpy as np
    if engine is None:
        engine = WhisperModel(MODEL, device="cuda", device_index=0, compute_type="int8_float16",
                              local_files_only=True, cpu_threads=2, num_workers=1)
    last_active = time.monotonic()
    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    segments, info = engine.transcribe(audio, language=hdr["lang"], beam_size=1, word_timestamps=True,
                                       vad_filter=True, condition_on_previous_text=False)
    lines = []
    for s in segments:
        if not s.text.strip() or s.no_speech_prob > 0.84:
            continue
        words = [[round(float(w.start), 2), round(float(w.end), 2), w.word]
                 for w in s.words if w.probability > 0.20]
        lines.append([round(float(s.start), 2), round(float(s.end), 2), s.text.strip(), words])
    print("hk-large-v3", hdr["digest"][:10], len(lines), round(len(audio)/16000, 1),
          round(time.monotonic() - last_active, 2), free, util, flush=True)
    last_active = time.monotonic()
    return dict(engine="hk-large-v3", digest=hdr["digest"], lines=lines, language=info.language)


class Handler(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        try:
            _, hdr, pcm = packet(self.rfile)
            result = infer(hdr, pcm)
            self.wfile.write(json.dumps(result, allow_nan=False, ensure_ascii=False).encode())
        except Exception as exc:
            print("ASR fallback", type(exc).__name__, flush=True)


def serve():
    global engine
    os.umask(0o077)
    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    with socketserver.UnixStreamServer(SOCKET, Handler) as server:
        server.timeout = 15
        while True:
            server.handle_request()
            if engine is not None and time.monotonic() - last_active > 180:
                engine = None
                gc.collect()
                print("ASR idle release", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        serve()
    elif sys.argv[1:] == ["relay"]:
        relay()
    else:
        sys.exit(2)
