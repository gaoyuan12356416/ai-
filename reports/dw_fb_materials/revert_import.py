"""Roll back ONLY the B import after later, unrelated FB owner releases.

check reads metadata only. prepare produces an inverse candidate. apply drains
and switches. Does not restore any database, remove COS media or replay work.
"""
import json
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

RELEASE='2706d09ef767865780d5bd7f7ac5f77d6cb28049'
ROOT=Path('/mnt/data-disk/dw-fb-material-board')
sys.path.insert(0,str(ROOT/'releases'/RELEASE))
import deploy_assets as release

d=release.deploy
original=json.loads((release.FOLDER/'manifest.json').read_text())
before=Path(original['previous'])
location=Path(__file__).resolve()
folder=release.BASE/('inverse-'+location.parent.name)
candidate=folder/'candidate'


def check():
    release.checked()
    assert location.parent.parent==ROOT/'releases' and d.run('git','hash-object',location)==d.run(
        'git','-C',ROOT/'git','rev-parse',location.parent.name+':reports/dw_fb_materials/revert_import.py')
    assert original['commit']==RELEASE and release.HERE==ROOT/'releases'/RELEASE
    assert (ROOT/'current').resolve()==release.HERE
    assert not folder.is_symlink() and not candidate.is_symlink()
    release.no_pending_imports()
    live=d.LINK.resolve()
    assert live.is_relative_to('/mnt/data-disk')
    for name,pair in original['files'].items():
        assert [d.sha(before/name),d.sha(live/name)]==pair,name
    for path,entry in original['assets'].items():
        assert str(Path(path).resolve())==entry['target']
        a,b=entry['hashes']
        assert d.sha(path)==d.sha(live/'static'/Path(path).name)==b and d.sha(entry['backup'])==a
    print('ready to prepare inverse overlay from',live,flush=True)
    return live


def prepare():
    live=check()
    folder.mkdir()
    folder.chmod(0o755)
    candidate.mkdir()
    d.run('cp','-a','--reflink=auto',str(live)+'/.',candidate,timeout=180)
    for name,pair in original['files'].items():
        path=candidate/name
        assert path.resolve().is_relative_to(candidate) and d.sha(path)==pair[1]
        if pair[0]:
            d.atomic(path,(before/name).read_bytes())
        else:
            assert name=='features/fb_video_publish/dw_assets.py' and not path.is_symlink()
            path.unlink()
        assert d.sha(path)==pair[0]
    for alias,entry in original['assets'].items():
        path=candidate/'static'/Path(alias).name
        assert path.resolve().is_relative_to(candidate)
        d.atomic(path,Path(entry['backup']).read_bytes())
        assert d.sha(path)==entry['hashes'][0]
    assert release.regressions(candidate)==release.regressions(live)
    d.save(folder/'manifest.json',dict(original,previous=str(candidate),candidate=str(live)))
    print('prepared',candidate)


def apply():
    info=json.loads((folder/'manifest.json').read_text())
    assert info==dict(original,previous=str(candidate),candidate=info['candidate'])
    if d.LINK.resolve()!=candidate:
        assert str(check())==info['candidate']
    else:
        assert (folder/'rollback-schedulers-before.json').exists()
    with patch.object(d,'no_open_candidates',release.no_pending_imports):
        d.switch(folder,True)
    release.board(release.HERE,release.PREVIOUS)


if __name__=='__main__':
    {'check':check,'prepare':prepare,'apply':apply}[sys.argv[1]]()
