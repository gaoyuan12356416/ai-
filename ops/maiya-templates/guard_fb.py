"""Switch the legacy Page service only between native requests."""
from pathlib import Path
import sqlite3
import subprocess
import time

def readonly(path):
    return sqlite3.connect(Path(path).as_uri()+'?mode=ro',uri=True,timeout=4,isolation_level=None)

def pid():
    return subprocess.check_output(['systemctl','show','-p','MainPID','--value','fb-auto-post-service'],text=True).strip()

def busy():
    if dispatcher.execute("""SELECT 1 FROM pipeline_job WHERE channel='fb'
            AND status IN ('running','legacy_running') LIMIT 1""").fetchone():
        return 'dispatch'
    if page.execute("SELECT 1 FROM fb_auto_task WHERE status IN ('preparing','running') LIMIT 1").fetchone():
        return 'task'
    if page.execute("SELECT 1 FROM fb_auto_due_slot WHERE status='planning' LIMIT 1").fetchone():
        return 'plan'
    if ('pid='+original+',') in subprocess.check_output(['ss','-Hntp'],text=True):
        return 'request'
    return ''

dispatcher=readonly('/mnt/data-disk/pipeline-dispatch/dispatch.sqlite3')
page=readonly('/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3')
original=pid()
assert original!='0'
last=''
while True:
    reason=busy()
    if not reason and pid()==original and not busy():
        break
    if reason!=last:
        print('waiting for FB',reason,flush=True)
        last=reason
    if pid()!=original:
        raise RuntimeError('Page service independently restarted')
    time.sleep(1)
subprocess.run(['systemctl','restart','fb-auto-post-service'],check=True)
print('FB switch',original,pid())
