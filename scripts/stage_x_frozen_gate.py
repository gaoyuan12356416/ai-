"""Stage only the timing reader and gate onto an exact production snapshot."""
from hashlib import sha256
from pathlib import Path
import shutil
import sys


def stage(live, target):
    expected = {
        'hit_timing.py': 'fa177eb47c47d25b86d88a0b3a13c930efc0a835de209c3980ad8e33a19b1c9f',
        'gateway.py': '95ccd71822dfcbf58265d64b46ea09ac82365d9e6d0c0fab4b566f4e1cb5494a',
    }
    source = Path(__file__).resolve().parents[1]
    package = Path('features/x_tag_publish')
    for file, digest in expected.items():
        if sha256((live/package/file).read_bytes()).hexdigest() != digest:
            raise SystemExit('Rebase required for '+file)
    shutil.copytree(live, target, symlinks=True, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for file in expected:
        path = target/package/file
        replacement = (source/package/file).read_text(encoding='utf8')
        if file == 'gateway.py':
            # Preserve unrelated independently released gateway routes.
            current = path.read_text(encoding='utf8')
            start = 'def read_hit_origin(task_id):'
            end = '\n\n\n'
            a, b = current.index(start), replacement.index(start)
            replacement = current[:a] + replacement[b:replacement.index(end, b)] + current[current.index(end, a):]
        compile(replacement, str(path), 'exec')
        path.write_bytes(replacement.encode())
        print(file, sha256(path.read_bytes()).hexdigest())


if __name__ == '__main__':
    stage(Path(sys.argv[1]).resolve(strict=True), Path(sys.argv[2]))
