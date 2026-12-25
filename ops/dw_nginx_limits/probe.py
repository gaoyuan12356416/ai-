"""Exercise a single isolated worker over a disposable Unix socket with no application upstream."""
from contextlib import ExitStack
import os
from pathlib import Path
import resource
import signal
import socket
import subprocess
import tempfile
import time

from limits import BIN, CANDIDATE, ROOT, LIMIT, CONNECTIONS, workers


def response(conn):
    conn.sendall(b'GET /check HTTP/1.1\r\nHost: localhost\r\n\r\n')
    data = b''
    while b'\r\n\r\n' not in data:
        block = conn.recv(2048)
        if not block or len(data) > 8192:
            raise RuntimeError('incomplete reply')
        data += block
    if not data.startswith(b'HTTP/1.1 204 '):
        raise RuntimeError('unexpected reply')


def run(n=1280):
    os.umask(0o077)
    source = CANDIDATE.read_text().splitlines()
    limits = [s.strip() for s in source if s.strip().startswith(('worker_connections ', 'worker_rlimit_nofile '))]
    if limits != ['worker_rlimit_nofile %d;' % LIMIT, 'worker_connections %d;' % CONNECTIONS]:
        raise RuntimeError('candidate directives differ')
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, n+64), hard))
    with tempfile.TemporaryDirectory(prefix='test-', dir=ROOT) as folder:
        work = Path(folder)
        sock = str(work / 'nginx.sock')
        cfg = work / 'check.conf'
        cfg.write_text('user nginx;\ndaemon off;\nworker_processes 1;\n' + limits[0] +
            '\npid ' + str(work / 'probe.pid') + ';\nerror_log ' + str(work / 'error.log') + ' error;\n'
            'events { ' + limits[1] + ' }\nhttp { access_log off; keepalive_timeout 30s;\n'
            'server { listen unix:' + sock + '; location = /check { return 204; } } }\n')
        def baseline():
            resource.setrlimit(resource.RLIMIT_NOFILE, (1024, hard))
        proc = subprocess.Popen([BIN, '-p', folder+'/', '-c', str(cfg)], preexec_fn=baseline)
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError('isolated master exited')
                ids = workers(str(proc.pid))
                if list(ids.values()) == [LIMIT] and Path(sock).exists():
                    break
                time.sleep(.05)
            else:
                raise RuntimeError('worker limit inactive')
            worker = next(iter(ids))
            with ExitStack() as stack:
                connections = []
                for _ in range(n):
                    conn = stack.enter_context(socket.socket(socket.AF_UNIX))
                    conn.settimeout(3)
                    conn.connect(sock)
                    response(conn)
                    connections.append(conn)
                fds = len(list(Path('/proc', worker, 'fd').iterdir()))
                if fds < n:
                    raise RuntimeError('connections not simultaneous')
                for conn in connections:
                    response(conn)
                if workers(str(proc.pid)) != ids or (work / 'error.log').stat().st_size:
                    raise RuntimeError('isolated worker error')
                print('unix only, worker soft limit', LIMIT, 'peak fds', fds,
                      'held open', n, '204 replies', 2*n)
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGQUIT)
            proc.wait(timeout=20)


if __name__ == '__main__':
    run()
