"""Install approved public preview bytes; never copy sample resolver links."""
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.request import urlopen

ORIGIN = 'https://ads-ai.yingliang.tech/codex-artifacts/html/20261214/tt-discovery-ae7c32df2c49e5a56e/detail-d2dad22a4e/'
ROOT = Path('/mnt/data-disk/tt-resource-discovery/assets')
HERE = Path(__file__).resolve().parents[2]


def main():
    if not os.path.ismount('/mnt/data-disk') or not ROOT.is_dir():
        raise RuntimeError('Data mount missing')
    for info in json.loads((HERE/'features/tt_discovery/previews.json').read_text('utf8')).values():
        digest = info['sha256']
        dest = ROOT/('preview.'+digest[:16]+'.mp4')
        if not dest.is_file():
            with urlopen(ORIGIN+info['name'], timeout=22) as src:
                data = src.read(5*1024*1024)
            if sha256(data).hexdigest() != digest:
                raise ValueError('Unexpected preview content')
            tmp = dest.with_suffix('.tmp')
            tmp.write_bytes(data)
            tmp.chmod(0o644)
            tmp.replace(dest)
        if sha256(dest.read_bytes()).hexdigest() != digest:
            raise ValueError('Asset name conflict')
        print(dest.name, dest.stat().st_size)


if __name__ == '__main__':
    main()
