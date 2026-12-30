"""Loopback-only service. No publishing, scheduler startup or real writes on GET."""

import fcntl
import logging
import os
import re
import signal
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from ai_video_editing.http_api import Handler as EditorHandler, platform
from ai_video_editing.catalog import Catalog
from ai_video_editing.cloud_uploads import CloudUploads
from ai_video_editing.runtime import Runtime, check, Fault
from .api import api
from . import extra_render, media_bridge
from .processing import Coordinator, editor_actor
from .sources import Sources
from .store import Store

BASE = "/api/clip-batches"
LOG = logging.getLogger("clip-batches")


class Handler(EditorHandler):
    def dispatch(self):
        self._request_start = time.monotonic()
        try:
            parsed = urlsplit(self.path)
            if parsed.path.startswith('/n/'):
                from .netshort_redirect import redirect
                return redirect(self, parsed.path)
            if parsed.path == "/local-health" and self.command == "GET":
                ready = all(t.is_alive() for t in self.server.coordinator.threads)
                return self.reply(200 if ready else 503, dict(ready=ready, version=self.server.version))
            check(parsed.path.startswith(BASE + "/"), "not_found", "接口不存在", 404)
            if parsed.path.startswith(BASE + "/batch-render/"):
                return extra_render.dispatch(self, parsed.path[len(BASE + "/batch-render"):])
            if parsed.path == BASE + "/internal-media" and self.command == "POST":
                node = media_bridge.authenticate(self.headers)
                try:
                    result = media_bridge.dispatch(self.server.coordinator, node, self.payload())
                except Fault:
                    raise
                except Exception as exc:
                    LOG.warning("Media request %s failed %s", node, type(exc).__name__)
                    return self.reply(503, dict(error="节点处理暂不可用"))
                return self.reply(200, result)
            if not self._require_cookie_module("video_editing"):
                return
            session = self._session() or {}
            actor = {k: str(session.get(k) or "") for k in ("user_id", "tenant_key", "name", "email")}
            actor["admin"] = platform.session_is_admin(session)
            actor["netshort_library"] = platform.has_module_permission(session, "netshort_library")
            check(actor["user_id"], "identity", "请重新登录", 401)
            store = self.server.coordinator.store
            path = parsed.path[len(BASE) :]
            media = re.fullmatch(r"/media/(at_[0-9a-f]{32})", path)
            if media and self.command in ("GET", "HEAD"):
                private = editor_actor(store.media(actor, media[1]))
                return self.user_route("/tasks/" + media[1] + "/media", parse_qs(parsed.query), private)
            body = {}
            if self.command == "POST":
                if not self._require_same_origin_json():
                    return
                body = self.payload()
            if path.startswith('/netshort/') and self.command == 'POST':
                from . import netshort_social
                return self.reply(200, netshort_social.api(store, actor, path.split('/',2)[2], body,
                                  self.headers.get("Cookie","")))
            return self.reply(200, api(store, actor, self.command, path, body))
        except (ConnectionError, BrokenPipeError):
            return
        except Exception as exc:
            status = getattr(exc, "status", None)
            if isinstance(exc, Fault) or (
                type(status) is int and 400 <= status <= 599 and hasattr(exc, "message")
            ):
                self.reply(status, dict(error=exc.message, code=getattr(exc, "code", "invalid")))
            elif isinstance(exc, (TypeError, ValueError)):
                self.reply(400, dict(error="请检查任务参数"))
            else:
                LOG.exception("Batch API unavailable")
                self.reply(503, dict(error="任务服务暂不可用，请稍后刷新"))

    do_GET = do_HEAD = do_POST = dispatch
    do_PATCH = EditorHandler.reject


def main():
    root = Path(os.getenv("CLIP_BATCH_ROOT", "/mnt/data-disk/clip-batches/state"))
    root.mkdir(parents=True, exist_ok=True)
    with (root / "owner.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rt = Runtime(os.getenv("AI_VIDEO_EDITING_ROOT", "/mnt/data-disk/ai-video-editing"))
        rt.cloud = CloudUploads(
            rt, platform.get_cos_client(timeout=20, retry=0), platform.COS_BUCKET, platform.COS_REGION
        )
        sources = Sources(Catalog(platform, browse_cache_path=rt.root / "catalog-browse.sqlite3"))
        store = Store(root / "batches.sqlite3", sources)
        coordinator = Coordinator(store, rt)
        with ThreadingHTTPServer(("127.0.0.1", 18973), Handler) as http:
            http.runtime = rt
            http.coordinator = coordinator
            http.render_batch = os.getenv("CLIP_EXTRA_RENDER_BATCH", "")
            key = os.getenv("CLIP_EXTRA_RENDER_KEY", "")
            http.worker_token = Path(key).read_text().strip() if key and Path(key).is_file() else ""
            http.version = Path("VERSION").read_text().strip()

            def drain(*_):
                coordinator.stop.set()
                def finish_active():
                    # Continue serving readbacks, uploads and worker pulses while
                    # the active batch/model steps finish. New claims stop first.
                    for thread in getattr(coordinator, "threads", ()):
                        if thread.ident is not None:
                            thread.join()
                    http.shutdown()
                threading.Thread(target=finish_active, daemon=True).start()

            signal.signal(signal.SIGTERM, drain)
            coordinator.start()
            try:
                http.serve_forever()
            finally:
                coordinator.stop.set()
                for thread in coordinator.threads:
                    thread.join()


if __name__ == "__main__":
    main()
