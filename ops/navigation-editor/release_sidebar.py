"""Update only the shared sidebar script and its active cache references."""
import sys
from pathlib import Path

from deploy import RELEASE, ROOTS, STATIC, digest, require
from restore_browser import run_plan


PLAN = RELEASE / "sidebar.json"
OLD = "d8dbd874288358169db69f41299126e2d46707a8266458c797f15a53ea01c59b"
LIBRARY = Path("/opt/drama-copy-library/current/static/index.html")


def changes():
    script = (STATIC / "quick-nav.js").read_bytes()
    old_pin = f'src="/quick-nav.js?v={OLD[:12]}"'.encode()
    new_pin = f'src="/quick-nav.js?v={digest(script)[:12]}"'.encode()
    require(old_pin != new_pin and new_pin in (STATIC / "navigation.html").read_bytes(), STATIC)
    for root in ROOTS:
        nav = root / "quick-nav.js"
        previous = nav.read_bytes()
        require(not nav.is_symlink() and digest(previous) == OLD, nav)
        yield nav, previous, script
    # Independent releases own the HTML. Preserve their contents and old symlink targets.
    for root in ROOTS:
        updated = set()
        for page in sorted(root.glob("*.html")):
            original = page.read_bytes()
            if old_pin not in original:
                continue
            require(original.count(old_pin) == 1, page)
            updated.add(page.name)
            yield page, original, original.replace(old_pin, new_pin)
        require({"index.html", "drama-synthesis.html", "navigation.html"} <= updated, root)
        print("Script references:", root, len(updated))

    # The authenticated copy library serves its own HTML from a separate GitHub release.
    page = LIBRARY.resolve(strict=True)
    original = page.read_bytes()
    updated = (RELEASE / "copy" / "library" / "static" / "index.html").read_bytes()
    pin = b'src="/quick-nav.js?v=92100f741404"'
    require(original.count(pin) == 1 and updated == original.replace(pin, new_pin), page)
    yield page, original, updated


if __name__ == "__main__":
    run_plan(sys.argv[1], PLAN, changes)
