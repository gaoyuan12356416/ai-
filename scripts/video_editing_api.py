#!/usr/bin/env python3
"""Serve the editor only, sharing the main application's session/ACL implementation."""
import sys
from pathlib import Path
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from features.video_editing.routes import handle
from features.video_editing.service import get_service


class EditorHandler(app.DramaMaterialHandler):
    def end_headers(self):
        self.send_header('X-Video-Editing', 'social-v1')
        super().end_headers()

    def dispatch(self):
        if not handle(self, self.command, app):
            self.send_error(404)

    do_GET = do_POST = do_PATCH = do_DELETE = dispatch


class EditorServer(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = False


if __name__ == '__main__':
    get_service(app)
    with EditorServer(('127.0.0.1', 18927), EditorHandler) as server:
        server.serve_forever()
