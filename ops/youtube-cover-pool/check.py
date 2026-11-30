"""Check the deployed cover executor and its private dependencies before starting workers."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from features.pipeline_dispatch.executors import NodeExecutors
from features.pipeline_dispatch.worker import configuration
from features.pipeline_dispatch.youtube_cover import generate_cover
from features.x_posts.media_repair import CosObjectStore, WorkerConfig
from features.youtube_auto_publish.runtime import generate_cover_factory


def main():
    config = configuration()
    if config["node_id"] != "cpu-youtube-covers":
        raise RuntimeError("Unexpected cover worker identity")
    if set(NodeExecutors(config).capabilities()) != {"backend:cpu", "prepare:youtube", "youtube_prepare"}:
        raise RuntimeError("Cover pool must advertise only YouTube preparation")
    CosObjectStore(WorkerConfig.from_env())
    auth = Path(os.environ["CODEX_HOME"]) / "auth.json"
    if not auth.is_file() or not os.access(auth, os.R_OK):
        raise RuntimeError("Cover generator login is unavailable")
    if not os.access(os.environ["YOUTUBE_AUTO_CODEX_BIN"], os.X_OK):
        raise RuntimeError("Cover generator executable is unavailable")
    print("YouTube cover executor ready", flush=True)


if __name__ == "__main__":
    main()
