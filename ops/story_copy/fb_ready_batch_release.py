"""Stage the FB dispatch-tail fix with the existing code-only worker switch.

The staged release.py uses the manifest for activation/rollback and preserves
all current ledgers. Only staging needs this release-specific baseline/scope.
"""

from . import x_diversity_release as release


if __name__ == "__main__":
    release.BASE = "37e8c78bbfa702bbf76dc9b26f7a14fa34e2b54b"
    release.FILES = ["features/story_copy/store.py"]
    release.main()
