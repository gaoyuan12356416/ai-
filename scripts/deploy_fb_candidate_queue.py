"""Stage only the FB queue and published assets. Never roll back the live ledger."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
TOOLS = Path('/mnt/data-disk/fb-revenue-readiness-20261208/source')
sys.path.insert(0, str(TOOLS))
from scripts.deploy_fb_revenue_readiness import restart_current_fb, DB, LINK, UNIT
from scripts.deploy_social_top_percent import HEALTH, atomic, point, run, save, sha
from scripts import deploy_fb_skipped_recheck as drain

BASE = '59f1bc6a8b00899ab9ec6c494bfbd47390da0ac0'
FILES = ['features/fb_auto_posts/'+name+'.py' for name in ('core','service','candidate_pool','history')]
ROOTS = (Path('/usr/share/nginx/html'), Path('/root/drama_material_service/static'))
ASSETS = ('candidate-pool-publish.js', 'fb-auto-publish-runs.js',
          'fb-auto-publish-runs.html', 'fb-auto-publish-templates.html')


def digest(version, name):
    content = subprocess.check_output(['git','-C',str(SOURCE),'show',version+':'+name])
    return hashlib.sha256(content).hexdigest()


def prepare(folder):
    commit = run('git','-C',SOURCE,'rev-parse','HEAD')
    assert run('git','-C',SOURCE,'branch','-r','--contains',commit)
    assert not run('git','-C',SOURCE,'status','--porcelain','--untracked-files=no')
    assert shutil.disk_usage(folder.parent).free > Path(DB).stat().st_size * 2
    previous = LINK.resolve()
    folder.mkdir()
    candidate = folder/'candidate'
    backups = folder/'backup'
    backups.mkdir(mode=0o700)
    files, assets = {}, {}
    for name in FILES:
        tracked = run('git','-C',SOURCE,'ls-tree','--name-only',BASE,'--',name)
        assert not (previous/name).is_symlink()
        assert sha(previous/name) == (digest(BASE,name) if tracked else ''), name
        files[name] = [sha(previous/name),digest(commit,name)]
    for root in ROOTS:
        for name in ASSETS:
            target = (root/name).resolve(strict=True)
            assert target.name == name and sha(target) == digest(BASE,'static/'+name), str(target)
            backup = backups/('static-'+str(len(assets)))
            shutil.copy2(target,backup)
            assets[str(root/name)] = dict(target=str(target),backup=str(backup),
                                           hashes=[sha(backup),digest(commit,'static/'+name)])
    # Overlay only selected files. All other runtime dependencies stay byte-for-byte.
    candidate.mkdir()
    run('cp','-a','--reflink=auto',str(previous)+'/.',candidate,timeout=180)
    for name in [*FILES,'tests/test_fb_candidate_queue.py', *['static/'+n for n in ASSETS]]:
        assert (candidate/name).resolve().is_relative_to(candidate)
        atomic(candidate/name,(SOURCE/name).read_bytes())
        assert sha(candidate/name)==digest(commit,name)
    subprocess.run([sys.executable,'-B','-m','unittest','-q','tests.test_fb_candidate_queue',
                    'tests.test_fb_manual_plan_history','tests.test_fb_run_summary'],
                   cwd=candidate,check=True,timeout=100)
    print('Isolated candidate tests passed, making SQLite online backup', flush=True)
    ledger = backups/'ledger-before.sqlite3'
    with closing(sqlite3.connect('file:'+DB+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(ledger)) as dst:
        src.backup(dst)
        assert dst.execute("SELECT 1 FROM fb_auto_due_slot LIMIT 1").fetchone()
    ledger.chmod(0o600)
    save(folder/'manifest.json',dict(commit=commit, previous=str(previous), candidate=str(candidate),
                                    files=files, assets=assets))
    print('prepared',commit,'backup',ledger.stat().st_size,flush=True)


def no_open_candidates():
    # The old planner cannot distinguish a submitted pool from ordinary manual work.
    with closing(sqlite3.connect('file:'+DB+'?mode=ro',uri=True)) as conn:
        assert not conn.execute("""SELECT 1 FROM fb_auto_due_slot WHERE candidate_json IS NOT NULL
                                    AND status IN ('pending','preparing') LIMIT 1""").fetchone(), 'let accepted pools finish first'


def switch(folder, rollback):
    manifest = json.loads((folder/'manifest.json').read_text())
    roots = [Path(manifest['previous']),Path(manifest['candidate'])]
    i = int(rollback)
    old, new = roots[i], roots[1-i]
    action = 'rollback' if rollback else 'apply'
    assert LINK.resolve() in roots
    for name, pair in manifest['files'].items():
        assert [sha(p/name) for p in roots]==pair, name
    for alias, asset in manifest['assets'].items():
        assert str(Path(alias).resolve())==asset['target']
        assert sha(alias) in asset['hashes'] and sha(asset['backup'])==asset['hashes'][0]
        assert sha(roots[1]/'static'/Path(alias).name)==asset['hashes'][1]
    before = folder/(action+'-schedulers-before.json')
    after = folder/(action+'-schedulers-after.json')
    if LINK.resolve()==old:
        assert all(sha(alias)==a['hashes'][i] for alias,a in manifest['assets'].items())
        if rollback:
            no_open_candidates()
        run(sys.executable,HEALTH,'snapshot','--lane','fb','--output',before)
        pid = run('systemctl','show',UNIT,'-p','MainPID','--value')
        assert Path('/proc',pid,'cwd').resolve()==old
        original = drain.drained

        def check(pid):
            proof = original(pid)
            if rollback and not proof['sockets'] and not proof['accept_queue']:
                no_open_candidates()  # admission is closed here
            return proof

        point(LINK,new)
        try:
            with patch.object(drain,'drained',check):
                restart_current_fb(folder,action)
        except Exception:
            if run('systemctl','show',UNIT,'-p','MainPID','--value')==pid and LINK.resolve()==new:
                point(LINK,old)
            raise
        finally:
            run(sys.executable,HEALTH,'restore','--baseline',before,'--wait-seconds','25','--output',after)
    else:
        assert before.is_file()
        run(sys.executable,HEALTH,'restore','--baseline',before,'--wait-seconds','25','--output',after)
    assert json.loads(after.read_text())['ok']
    assert json.loads(run('curl','-fsS','--retry','15','--retry-connrefused','--retry-delay','1',
                          '--max-time','5','http://127.0.0.1:18835/health',timeout=110))['ok']
    pid = run('systemctl','show',UNIT,'-p','MainPID','--value')
    assert LINK.resolve()==new and Path('/proc',pid,'cwd').resolve()==new
    for alias, asset in manifest['assets'].items():
        assert str(Path(alias).resolve())==asset['target'] and sha(alias) in asset['hashes']
        source = Path(asset['backup']) if rollback else new/'static'/Path(alias).name
        atomic(asset['target'],source.read_bytes())
        assert sha(alias)==asset['hashes'][1-i]
    print(action,manifest['commit'],pid,new,flush=True)


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action',choices=['prepare','apply','rollback'])
    parser.add_argument('folder',type=Path)
    args = parser.parse_args()
    folder = args.folder.resolve()
    assert folder.is_relative_to('/mnt/data-disk') and run('findmnt','-rn','-o','UUID','--mountpoint',
        '/mnt/data-disk')=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    if args.action=='prepare':
        prepare(folder)
    else:
        switch(folder,args.action=='rollback')
