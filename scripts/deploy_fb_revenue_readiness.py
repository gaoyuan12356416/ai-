"""Overlay only the FB selector; preserve live ledgers and unrelated runtime edits."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from unittest.mock import patch

SOURCE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SOURCE))
from scripts.deploy_social_top_percent import run,sha,save,atomic,point,config_digest,HEALTH
from scripts.deploy_hit_drama_launch_window import restart_fb

LINK=Path('/opt/fb-auto-post/current')
UNIT='fb-auto-post-service.service'
DB='/mnt/data-disk/fb-auto-post-publisher/fb-auto-post.sqlite3'
FILE='features/social_material_effects/selection.py'
BASE='62bf8562061cada054ea8cbc5e2da0c0dee017812dc032a1cb4da034c72462a1'
TESTS=['tests.test_fb_revenue_readiness','tests.test_fb_catalog_plan']
# The FB runtime intentionally omits the X collector and report service. Test
# its window reader without installing unrelated services into the release.
TESTS += ['tests.test_social_effect_window.WindowTest.'+name for name in (
    'test_old_post_increments_and_income_are_windowed',
    'test_new_post_zero_unknown_stale_reset_and_today',
    'test_channel_sum_coverage_and_missing_income_day',
    'test_fb_filters_sort_and_audit_change_with_days',
    'test_per_metric_time_and_beijing_boundary')]


def idle_excel(thread):
    frames=thread.get('frames',[])
    return (str(thread.get('thread_name','')).startswith('excel-preview_')
            and bool(frames) and frames[0].get('name')=='_worker'
            and str(frames[0].get('filename','')).endswith('/concurrent/futures/thread.py'))


def restart_current_fb(folder,action):
    # Newer FB runtimes retain a preview executor after its request completes.
    # Ignore only a stack-proven idle executor, never an executing preview.
    from scripts import deploy_fb_skipped_recheck as drain
    original=drain.drained
    def current_drained(pid):
        proof=original(pid)
        threads=json.loads(run('/mnt/data-disk/fb-video-publish/maintenance/inspect-tools/bin/py-spy',
                               'dump','--pid',pid,'--json',timeout=10))
        if len(threads)==proof['threads']:
            proof['idle_readbacks']+=sum(bool(idle_excel(t)) for t in threads)
        return proof
    with patch.object(drain,'drained',current_drained):
        restart_fb(folder,action)


def stage(folder):
    assert folder.is_relative_to('/mnt/data-disk')
    assert run('findmnt','-rn','-o','UUID','--mountpoint','/mnt/data-disk')=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert shutil.disk_usage('/mnt/data-disk').free>3*1024**3
    assert not run('git','-C',SOURCE,'status','--porcelain','--untracked-files=no')
    commit=run('git','-C',SOURCE,'rev-parse','HEAD')
    assert run('git','-C',SOURCE,'branch','-r','--contains',commit)
    old=LINK.resolve();assert sha(old/FILE)==BASE,'selector_changed'
    folder.mkdir(mode=0o755,parents=True,exist_ok=False)
    candidate=folder/'candidate';candidate.mkdir()
    run('cp','-a','--reflink=auto',str(old)+'/.',candidate,timeout=180)
    assert (candidate/FILE).resolve().is_relative_to(candidate)
    atomic(candidate/FILE,(SOURCE/FILE).read_bytes())
    for module in ('tests.test_fb_revenue_readiness','tests.test_fb_catalog_plan','tests.test_social_effect_window'):
        name=module.replace('.','/')+'.py'
        atomic(candidate/name,(SOURCE/name).read_bytes())
    result=subprocess.run([sys.executable,'-B','-m','unittest',*TESTS,'-q'],cwd=candidate,
                          capture_output=True,text=True,timeout=180)
    (folder/'tests.txt').write_text(result.stdout+result.stderr)
    assert result.returncode==0,'candidate_tests_failed'
    with closing(sqlite3.connect('file:'+DB+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(folder/'ledger-before.sqlite3')) as dst:
        src.backup(dst)
    (folder/'ledger-before.sqlite3').chmod(0o600)
    save(folder/'manifest.json',dict(commit=commit,previous=str(old),candidate=str(candidate),
        before=BASE,after=sha(candidate/FILE),config_before=config_digest(DB,'fb'),status='prepared'))
    print(json.dumps(dict(status='prepared',commit=commit,tests='passed')),flush=True)


def switch(folder,rollback=False):
    info=json.loads((folder/'manifest.json').read_text())
    expected=info['candidate' if rollback else 'previous']
    assert str(LINK.resolve())==expected,'later_release_present'
    assert sha(LINK/FILE)==info['after' if rollback else 'before'],'selector_changed'
    action='rollback' if rollback else 'apply'
    before=folder/(action+'-schedulers-before.json')
    run(sys.executable,HEALTH,'snapshot','--lane','fb','--output',before)
    pid=run('systemctl','show',UNIT,'-p','MainPID','--value')
    target=info['previous' if rollback else 'candidate']
    point(LINK,target)
    try:
        restart_current_fb(folder,action)
    except Exception:
        if run('systemctl','show',UNIT,'-p','MainPID','--value')==pid:
            point(LINK,expected)
        raise
    finally:
        run(sys.executable,HEALTH,'restore','--baseline',before,'--wait-seconds','25',
            '--output',folder/(action+'-schedulers-after.json'),timeout=60)
    assert run('systemctl','show',UNIT,'-p','ActiveState','--value')=='active'
    assert sha(LINK/FILE)==info['before' if rollback else 'after']
    assert config_digest(DB,'fb')==info['config_before'],'template_changed'
    health=json.loads(run('curl','--max-time','5','-fsS','http://127.0.0.1:18835/health'))
    info.update(status='rolled_back' if rollback else 'active',old_pid=pid,
                new_pid=run('systemctl','show',UNIT,'-p','MainPID','--value'),health=health)
    save(folder/'manifest.json',info)
    print(json.dumps(dict(status=info['status'],commit=info['commit'],old_pid=pid,new_pid=info['new_pid'],
        templates_unchanged=True,historical_replays=0)),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['stage','apply','rollback'])
    parser.add_argument('--folder',type=Path,required=True)
    args=parser.parse_args();folder=args.folder.resolve()
    if args.action=='stage':stage(folder)
    else:switch(folder,args.action=='rollback')
