"""Rebuild the pinned UI from this checkout. The server is never a build input."""
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
STATIC = HERE.parents[1]/'static'


def build(out):
    out.mkdir(parents=True, exist_ok=True)
    records = json.loads((HERE/'assets.json').read_text())
    # Shared runtime files are packaged for offline checks. This release never installs them.
    dependencies = json.loads((HERE/'dependencies.json').read_text())
    if records.keys() & dependencies.keys():
        raise ValueError("asset listed twice")
    records.update({name:[None, sha] for name,sha in dependencies.items()})
    for name, (_, expected) in records.items():
        if Path(name).name != name or not name.endswith(('.js','.css','.html')):
            raise ValueError('invalid asset name')
        # Match the tracked LF content even on Windows checkouts with autocrlf.
        content = (STATIC/name).read_bytes().replace(b'\r\n', b'\n')
        actual = sha256(content).hexdigest()
        if actual != expected:
            raise ValueError('hash mismatch: '+name)
        (out/name).write_bytes(content)
    return records


if __name__ == '__main__':
    print(len(build(Path(sys.argv[1]))),'verified files')
