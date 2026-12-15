"""Install the board and narrowly scoped FB manual publishing overlay from a Git archive."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch
from overlay import build

HERE=Path(__file__).resolve().parent
BOARD=Path('/mnt/data-disk/dw-fb-material-board')
PREVIOUS=BOARD/'releases/38a49f99fcceae7b939173fcc69fd2f33521b4fd'
BASE=Path('/mnt/data-disk/dw-fb-material-post-20261215')
TOOLS=Path('/mnt/data-disk/fb-mobo-social-20261215/source/scripts')
assert hashlib.sha256((TOOLS/'deploy_fb_candidate_queue.py').read_bytes()).hexdigest()=='c79fd0ab9b030c1930d71f5f13e3899a9b32f9a2e1cba824c8641c046ea25da9'
sys.path.insert(0,str(TOOLS))
import deploy_fb_candidate_queue as deploy
from deploy_fb_candidate_queue import LINK, DB, ROOTS, atomic, point, run, sha, save

WEB='dw-fb-materials-web.service'
FOLDER=BASE/HERE.name
CANDIDATE=FOLDER/'candidate'
CHECKS=['tests.test_fb_manual_material_search','tests.test_fb_manual_plan_history',
        'tests.test_fb_shared_manual_pages','tests.test_fb_candidate_queue']


def checked():
    assert run('findmnt','-rn','-o','UUID','--mountpoint','/mnt/data-disk')=='3e8ac4e8-7770-456d-9e89-2ec5dd405fa8'
    assert HERE.parent==BOARD/'releases' and len(HERE.name)==40
    assert run('git','-C',BOARD/'git','rev-parse',HERE.name)==HERE.name
    for p in HERE.rglob('*'):
        if p.is_file() and '__pycache__' not in p.parts:
            assert run('git','hash-object',p)==run('git','-C',BOARD/'git','rev-parse',
                                                 HERE.name+':reports/dw_fb_materials/'+str(p.relative_to(HERE)))
    assert BASE.resolve()==BASE and not FOLDER.is_symlink()


def regressions(root):
    command = """import unittest,io,json,hashlib
suite=unittest.defaultTestLoader.loadTestsFromNames(%r)
r=unittest.TextTestRunner(stream=io.StringIO()).run(suite)
assert not r.errors and not r.skipped and r.testsRun>=22
failures={t.id():hashlib.sha256(trace.split('AssertionError: ')[-1].encode()).hexdigest() for t,trace in r.failures}
assert all(k.startswith('tests.test_fb_manual_material_search.') for k in failures)
print(json.dumps([r.testsRun,failures]))""" % CHECKS
    return json.loads(subprocess.check_output([sys.executable,'-B','-c',command],cwd=root,timeout=180))


def test(previous,root):
    subprocess.run([sys.executable,'-B',HERE/'overlay/check.py'],cwd=root,check=True,timeout=75)
    before,after=regressions(previous),regressions(root)
    assert before==after, 'FB regression changed'
    save(FOLDER/'regression.json',dict(baseline=before,candidate=after))
    print('identical FB regression results',after[0],'tests, existing search failures',len(after[1]))


def stage():
    assert (BOARD/'current').resolve()==PREVIOUS
    assert shutil.disk_usage(BOARD).free>3*Path(DB).stat().st_size
    previous=LINK.resolve()
    assert sha(previous/build.PREFIX/'sources.py')=='d9453ae37f90b18bc62c290005c247c89113e1c118d0e55def1ee1b286080351'
    BASE.mkdir(exist_ok=True)
    BASE.chmod(0o755)
    FOLDER.mkdir()
    FOLDER.chmod(0o755)
    backup=FOLDER/'backup'
    backup.mkdir(mode=0o700)
    files,assets={},{}
    CANDIDATE.mkdir()
    run('cp','-a','--reflink=auto',str(previous)+'/.',CANDIDATE,timeout=180)
    for name in [k for k in build.BASE if k.startswith(build.PREFIX)]+[build.PREFIX+'dw_assets.py']:
        output=CANDIDATE/name
        assert output.resolve().is_relative_to(CANDIDATE)
        body=build.edit(name,output.read_bytes() if output.exists() else b'')
        atomic(output,body)
        assert sha(output)==hashlib.sha256(body).hexdigest()
        files[name]=[sha(previous/name),sha(output)]
    for root in ROOTS:
        for name in build.ASSETS:
            target=(root/name).resolve(strict=True)
            assert target.name==name
            data=build.edit('static/'+name,target.read_bytes())
            copy=backup/('asset-'+str(len(assets)))
            shutil.copy2(target,copy)
            new=CANDIDATE/'static'/name
            assert new.resolve().is_relative_to(CANDIDATE)
            atomic(new,data)
            assets[str(root/name)]=dict(target=str(target),backup=str(copy),hashes=[sha(copy),sha(new)])
    test(previous,CANDIDATE)
    with closing(sqlite3.connect('file:'+DB+'?mode=ro',uri=True)) as conn:
        assert not conn.execute("SELECT 1 FROM fb_video_task WHERE material_id GLOB '814??????????' LIMIT 1").fetchone()
    save(FOLDER/'manifest.json',dict(previous=str(previous),candidate=str(CANDIDATE),files=files,
                                     assets=assets,commit=HERE.name))
    print('staged',previous,'=>',CANDIDATE,flush=True)


def backup_ledger():
    assert (FOLDER/'manifest.json').is_file() and LINK.resolve()==Path(json.loads((FOLDER/'manifest.json').read_text())['previous'])
    ledger=FOLDER/'backup/ledger-before.sqlite3'
    if not (FOLDER/'backup/complete').exists():
        with closing(sqlite3.connect('file:'+DB+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(ledger)) as dst:
            src.backup(dst)
            assert dst.execute("SELECT 1 FROM fb_video_task LIMIT 1").fetchone()
        ledger.chmod(0o600)
        (FOLDER/'backup/complete').touch()
    print('publish ledger backup verified',ledger.stat().st_size,flush=True)


def no_pending_imports():
    with closing(sqlite3.connect('file:'+DB+'?mode=ro',uri=True)) as conn:
        assert not conn.execute("""SELECT 1 FROM fb_video_task WHERE material_id GLOB '814??????????'
                                AND status NOT IN ('published','failed','cancelled') LIMIT 1""").fetchone(), 'wait for B group work to finish'


def board(old,new):
    link=BOARD/'current'
    assert link.resolve() in (old,new)
    if link.resolve()==new:
        return
    point(link,new)
    try:
        run('systemctl','restart',WEB,timeout=60)
        for _ in range(35):
            try:
                pid=run('systemctl','show',WEB,'-p','MainPID','--value')
                if (Path('/proc',pid,'cwd').resolve()==new and run('curl','-s','--max-time','2','-o','/dev/null',
                        '-w','%{http_code}','http://127.0.0.1:19372/reports/dw-fb-materials/data')=='401'):
                    if new==HERE:
                        assert Path('/run/dw-fb-materials/publish.sock').is_socket()
                    return
            except Exception:
                pass
            time.sleep(.4)
        raise RuntimeError('board health')
    except Exception:
        point(link,old)
        run('systemctl','restart',WEB)
        raise


def switch(rollback):
    assert (FOLDER/'backup/complete').exists()
    assert (BOARD/'current').resolve() in (HERE,PREVIOUS)
    manifest=json.loads((FOLDER/'manifest.json').read_text())
    assert manifest['commit']==HERE.name and manifest['candidate']==str(CANDIDATE)
    if rollback:
        with patch.object(deploy,'no_open_candidates',no_pending_imports):
            deploy.switch(FOLDER,True)
        board(HERE,PREVIOUS)
    else:
        deploy.switch(FOLDER,False)
        board(PREVIOUS,HERE)
    print('owner and report verified',LINK.resolve(),(BOARD/'current').resolve())


if __name__=='__main__':
    checked()
    command=sys.argv[1]
    if command=='stage':
        stage()
    elif command=='backup':
        backup_ledger()
    elif command in ('apply','rollback'):
        switch(command=='rollback')
    else:
        raise SystemExit('stage | backup | apply | rollback')
