"""One-purpose X callback listener. No admin routes, workers, or browser sessions."""
import contextlib
import os
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from features.x_accounts import enrollment, oauth_service as owner


class Callback(BaseHTTPRequestHandler):
    send_text = owner.Handler.send_text

    def log_message(self, *args):
        # Query strings can include authorization codes, even on malformed requests.
        pass

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/health":
            self.send_text(200, "ok\n")
            return
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        states = params.get("state", [])
        if (parsed.path != "/callback" or len(states) != 1
                or not enrollment.is_enrollment(states[0])
                or len(params.get("code", [])) > 1):
            self.send_text(404, "not found\n")
            return
        owner.Handler.do_GET(self)

    def do_POST(self):
        self.send_text(404, "not found\n")


def main():
    owner.require_oauth_config()
    if not hasattr(socket, "SO_PEERCRED") or os.geteuid() == 0:
        raise RuntimeError("Run as the unprivileged X account service")
    if not owner.DB_PATH.is_file() or not owner.TOKENS_DIR.is_dir():
        raise RuntimeError("Owner storage unavailable")
    owner.EXISTING_STORAGE_ONLY = True
    with contextlib.closing(owner.db_connect()) as db:
        db.execute("SELECT id, owner_tenant_key, publish_approved FROM x_authorized_account LIMIT 0")
    with ThreadingHTTPServer(("127.0.0.1", 18882), Callback) as server:
        issuer = enrollment.start_local_issuer(owner)
        try:
            server.serve_forever()
        finally:
            issuer.shutdown()
            issuer.server_close()


if __name__ == "__main__":
    main()
