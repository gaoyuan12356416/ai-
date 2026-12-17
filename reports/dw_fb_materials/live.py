"""Reuse a gated read connection during interaction. Never reuse an ACL decision."""
from concurrent.futures import ThreadPoolExecutor
import logging
import os
import re
import select
import subprocess
import threading
import time

from access import GROUP_QUERY
from source import cli


class LiveGroup:
    def __init__(self):
        # The SQL gate uses PR_SET_PDEATHSIG, which follows the launching
        # thread on Linux. A short-lived HTTP handler cannot own a shared CLI.
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='dw-fb-membership')
        self.lock = threading.Lock()
        self.proc = None
        self.timer = None
        self.started = 0

    def close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.proc is not None:
            proc, self.proc = self.proc,None
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=4)
            proc.stdout.close()

    def expire(self):
        with self.lock:
            if self.timer is threading.current_thread():
                self.close()

    def __call__(self):
        # An interrupted gate may close its pipe without a result. Rejoin the
        # FIFO once with a new read. Never retry a decision or invalid response.
        try:
            return self._worker.submit(self._read).result()
        except (EOFError, BrokenPipeError):
            return self._worker.submit(self._read).result()

    def _read(self):
        with self.lock:
            try:
                if self.proc is None or self.proc.poll() is not None or time.monotonic()-self.started > 85:
                    self.close()
                    args,env = cli(auth=True)
                    args.insert(1,'--unbuffered')
                    self.proc = subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                                 stderr=subprocess.DEVNULL,env=env,bufsize=0)
                    self.started = time.monotonic()
                p = self.proc
                data = b''
                sql = ('SELECT @@read_only; SET SESSION max_execution_time=3500; '
                       'START TRANSACTION READ ONLY; '+GROUP_QUERY+';ROLLBACK; SELECT 90987021;\n')
                p.stdin.write(sql.encode())
                deadline = time.monotonic()+15
                while not data.endswith(b'90987021\n'):
                    if not select.select([p.stdout],[],[],max(0,deadline-time.monotonic()))[0]:
                        raise TimeoutError('permission query timed out')
                    chunk = os.read(p.stdout.fileno(),16384)
                    if not chunk:
                        raise EOFError('incomplete membership response')
                    if len(data)+len(chunk)>1024*1024:
                        raise RuntimeError('oversized membership response')
                    data += chunk
                if not data.startswith(b'1\n'):
                    raise RuntimeError('expected read-only server')
                values = set(data[2:-9].decode().splitlines())
                if any(not re.fullmatch('[a-f0-9]{64}',v) for v in values):
                    raise RuntimeError('invalid membership response')
                if self.timer:
                    self.timer.cancel()
                self.timer = threading.Timer(20,self.expire)
                self.timer.daemon = True
                self.timer.start()
                return values
            except Exception as exc:
                logging.getLogger('dw-fb').warning('Group membership check failed: %s', type(exc).__name__)
                self.close()
                raise
