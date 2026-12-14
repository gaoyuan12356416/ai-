"""Fail deployment when the live YouTube publish route differs from the tested bridge."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import urllib.request

def check(unit):
    pid = int(subprocess.check_output(['systemctl','show','-p','MainPID','--value',unit]))
    return Path('/proc',str(pid),'cmdline').read_bytes().decode().split(chr(0))

if __name__ == '__main__':
    coordinator=check('pipeline-coordinator')
    config=json.loads(Path(coordinator[coordinator.index('--config')+1]).read_text())
    routes = [r for entries in config.values() if isinstance(entries,list) for r in entries
              if isinstance(r,dict) and r.get('channel')=='youtube' and 'publish' in r.get('families',[])]
    route, = routes
    cmd=check(sys.argv[1])
    port=int(cmd[cmd.index('--port')+1])
    if route['port'] != port:
        raise SystemExit('Wrong YouTube bridge')
    file=Path(cmd[cmd.index('--dispatch-root')+1])/'features/pipeline_dispatch/youtube_native.py'
    if file.resolve()!=Path(sys.argv[2]).resolve() or hashlib.sha256(file.read_bytes()).hexdigest()!=sys.argv[3]:
        raise SystemExit('Unexpected bridge revision')
    with urllib.request.urlopen(f'http://127.0.0.1:{port}/health',timeout=4) as response:
        if not json.load(response)['ok']:
            raise SystemExit('Bridge unhealthy')
    print('Active YouTube route verified',port)
