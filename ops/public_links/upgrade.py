"""Rebuild one previously deployed adapter from its untouched baseline."""
from pathlib import Path
from integrate import content,ROOTS,sha
import json
import shutil
import sys


def stage(base,target,tag,name):
    earlier=json.loads((base/tag/'manifest.json').read_text())
    root=Path(ROOTS[tag]).resolve()
    rel='features/'+name+'.py'
    source=(base/tag/'old'/rel).read_bytes()
    installed=(root/rel).read_bytes()
    if earlier['root']!=str(root) or earlier['files'][rel]!=[sha(source),sha(installed)]:
        raise RuntimeError('source drift')
    body=content(tag,name,source)
    folder=target/tag
    folder.mkdir(parents=True,exist_ok=False)
    for role,data in [('old',installed),('new',body)]:
        dest=folder/role/rel
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(data)
    (folder/'manifest.json').write_text(json.dumps(dict(root=str(root),files={rel:[sha(installed),sha(body)]})))


if __name__=='__main__':
    stage(Path(sys.argv[1]),Path(sys.argv[2]),'day','social_daily_report/billing')
