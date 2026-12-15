"""Private publisher handoff. Only allow the local FB service account via Unix socket."""
import json
import os
from pathlib import Path
import pwd
import socket
import socketserver
import struct
import threading

import assets
from access import active_actor
from transfer import ORIGIN, signed

SOCK = Path('/run/dw-fb-materials/publish.sock')


def resolve(request, membership):
    actor = request['actor']
    if not active_actor(actor,membership):
        raise assets.AssetError('无权使用该素材',403)
    row = assets.ready(str(request['id']),actor)
    source = assets.metadata(row)
    source.update(video_duration=source['duration_seconds'],media_url=ORIGIN+row['cos_key'],
                  source_app_id=1479,source_product='dramawave')
    # A stable, unsigned private URL identifies the source in the publish ledger.
    reply = dict(source=source)
    if request.get('execute') is True:
        reply['delivery'] = signed(row['cos_key'],3600)
    return reply


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(20)
        _,uid,_ = struct.unpack('3i',self.connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        if uid!=self.server.owner:
            return
        try:
            payload = self.rfile.readline(4097)
            if len(payload)>4096 or not payload.endswith(b'\n'):
                return
            out = resolve(json.loads(payload),self.server.membership)
        except assets.AssetError as exc:
            out = dict(error=exc.status)
        except Exception:
            out = dict(error=503)
        try:
            self.wfile.write(json.dumps(out).encode()+b'\n')
        except OSError:
            pass


def start(membership):
    account = pwd.getpwnam('fb-auto-post')
    SOCK.parent.mkdir(mode=0o750,exist_ok=True)
    os.chown(SOCK.parent,0,account.pw_gid)
    SOCK.parent.chmod(0o750)
    if SOCK.is_socket():
        SOCK.unlink()
    server = socketserver.ThreadingUnixStreamServer(str(SOCK),Handler)
    server.daemon_threads=True
    server.owner = account.pw_uid
    server.membership = membership
    os.chown(SOCK,0,account.pw_gid)
    SOCK.chmod(0o660)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    return server
