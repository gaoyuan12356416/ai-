"""Pinned incremental rollout. Shared drain/health/rollback procedures live with the YouTube owner."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('guide',ROOT/'ops/youtube-comment-guide/activate.py')
guide = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide)
guide.BASE = 'fdb744c956e492d3804ac49b8c2c600e400fad7b'
deploy = guide.deploy
sha, run = deploy.sha, deploy.run
DB = deploy.MAIN/'data/drama_material_jobs.sqlite3'
NEW = ['features/youtube_auto_publish/shorts_'+name+'.py' for name in
       ('metrics','source','store','copy','plan','worker','routes')]
NEW += ['static/youtube-shorts.'+s for s in ('css','js','html')]
FILES = NEW+['features/drama_synthesis/core.py','features/youtube_auto_publish/pool_history.py',
     'features/youtube_auto_publish/service.py','scripts/youtube_auto_publish_worker.py',
     'static/youtube-publish.js','static/youtube-publish.html','static/youtube-channels.js',
     'static/youtube-channels.html','static/quick-nav.js','app.py']


def entries():
    records = []
    for name in FILES:
        src = ROOT/name
        if run('git','hash-object',src)!=run('git','-C',ROOT,'rev-parse','HEAD:'+name):
            raise RuntimeError('Invalid release file '+name)
        if name.endswith('.py'):
            compile(src.read_bytes(),str(src),'exec')
        old = None if name in NEW else run('git','-C',ROOT,'rev-parse',guide.BASE+':'+name)
        for target in [deploy.MAIN/name]+([deploy.WEB/src.name] if name.startswith('static/') else []):
            if target.is_symlink() or (run('git','hash-object',target) if target.exists() else None)!=old:
                raise RuntimeError('Reconcile live changes at '+str(target))
            records.append(dict(source=name,target=str(target),before=sha(target),after=sha(src)))
    return records


def prior(ids):
    """Explicitly verified Shorts only. Do not guess from a legacy video's duration."""
    sys.path.insert(0,str(ROOT))
    from features.youtube_auto_publish.shorts_store import SCHEMA
    if not ids or not all(n.isdigit() for n in ids):
        raise ValueError('Use a verified list of ledger ids')
    backup=ROOT.parent/'prior.sqlite3'
    if not backup.is_file():
        raise RuntimeError('Missing pre-migration snapshot')
    with sqlite3.connect('file:'+str(backup)+'?mode=ro',uri=True) as snap:
        if not snap.execute("SELECT 1 FROM drama_youtube_publish LIMIT 1").fetchone():
            raise RuntimeError('Invalid pre-migration snapshot')
    with sqlite3.connect('file:'+str(DB)+'?mode=rw',uri=True,timeout=10) as db:
        db.executescript('BEGIN IMMEDIATE;\n'+SCHEMA)
        for pk in ids:
            row=db.execute("""SELECT source_material_id,channel_id,content_id,COALESCE(NULLIF(video_published_at_utc,''),updated_at_utc)
                    FROM drama_youtube_publish WHERE id=? AND video_id<>'' AND source_material_id<>''
                    AND video_state='published' AND public_status='succeeded'""",(pk,)).fetchone()
            if not row:
                raise RuntimeError('Review changed historical receipt')
            db.execute('INSERT OR IGNORE INTO youtube_shorts_prior VALUES(?,?,?,?)',row)
        print('Historical Shorts',db.execute('SELECT count(*) FROM youtube_shorts_prior').fetchone()[0])


def verify():
    folder = ROOT.parent/'backup'
    record = json.loads((folder/'manifest.json').read_text())
    assert record['phase']=='apply_verified' and record['commit']==run('git','-C',ROOT,'rev-parse','HEAD')
    for e in record['entries']:
        assert sha(Path(e['target']))==e['after'],e['target']
    assert sha(guide.CANON/guide.BRIDGE)==sha(ROOT/guide.BRIDGE)
    for unit in (guide.unit, deploy.API, deploy.WORKER):
        print(unit,run('systemctl','is-active',unit))
    print('Verified',len(record['entries']),'files + canonical',record['commit'])


if __name__=='__main__':
    deploy.verified_entries=entries
    args=sys.argv[1:]
    if not args:
        raise SystemExit('check, prior ID..., apply, canonical, verify, rollback, undo-canonical')
    if args[0]=='prior':
        entries()
        prior(args[1:])
    elif args[0]=='verify':
        verify()
    elif args[0] in ('canonical','undo-canonical'):
        with sqlite3.connect('file:'+str(DB)+'?mode=ro',uri=True) as c:
            active=c.execute("""SELECT count(*) FROM drama_youtube_publish
                 WHERE lease_owner<>'' AND lease_expires_at_utc > strftime('%Y-%m-%dT%H:%M:%SZ','now')
                 AND status NOT IN ('scheduled','published','failed','cancelled','unknown')""").fetchone()[0]
            if active:
                raise SystemExit('Wait for active YouTube leases: '+str(active))
        guide.canonical(args[0]=='undo-canonical')
    else:
        if args[0]=='check':
            assert run('git','hash-object',guide.CANON/guide.BRIDGE)==run('git','-C',ROOT,'rev-parse',guide.BASE+':'+guide.BRIDGE)
        deploy.main()
