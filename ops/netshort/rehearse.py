"""Rehearse file changes and exact rollback using temporary copies on the target host."""
from pathlib import Path
import tempfile
from unittest.mock import patch
import deploy as d


def exercise(root):
    # Operate only on copies; never call a real service-control command from here.
    original_files = (d.APP / "app.py", *(r / "navigation.json" for r in d.ROOTS))
    app = root / "app"
    static = (app / "static", root / "www")
    for r in static:
        r.mkdir(parents=True)
    for original, copy in zip(original_files, (app / "app.py", *(r / "navigation.json" for r in static))):
        copy.write_bytes(original.read_bytes())
    with patch.multiple(d, APP=app, ROOTS=static, BACKUP=root/"backup", UNIT=root/d.UNIT.name,
                        PROXY=root/d.PROXY.name, main_ready=lambda: True, account=lambda: None,
                        run=lambda *args: None, activate=lambda install: None,
                        get_json=lambda port, path: dict(ready=True, modules=dict((m[0],m[1]) for m in d.MODULES))):
        files = d.plan()
        d.install()
        d.rollback()
        for path, (old, _) in files.items():
            if d.read(path) != old:
                raise RuntimeError("rollback mismatch: " + str(path))
        print("PASS isolated installation and rollback of", len(files), "paths")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=d.BASE) as tmp:
        exercise(Path(tmp))
