"""Import valid quick_check results from the initial supervised cleanup once."""
import sys
from pathlib import Path
from retention import ROOT, need, read, save, sig, sidecar


def seed(manifest, state):
    previous = read(manifest)
    plan = previous['plan']
    proofs = {}
    for k, result in plan['verified'].items():
        name = previous['files'][k]
        path = ROOT/name
        if result.get('status') != 'ok' or not path.is_file() or sidecar(path):
            continue
        if ROOT not in path.parents or path.resolve()!=path or path.stat().st_dev!=ROOT.stat().st_dev:
            continue
        current = sig(path)
        if (list(current)==plan['signatures'][k] and
                [result[v] for v in ('ino','mtime','ctime','size')]==[current[i] for i in (0,1,2,5)]):
            proofs[name]=list(current)
    need(not (state/'verified.json').exists(), 'already seeded')
    save(state/'verified.json',proofs)
    print('Imported verified backup identities',len(proofs))


if __name__=='__main__':
    seed(Path(sys.argv[1]),ROOT/'storage-maintenance/daily/state')
