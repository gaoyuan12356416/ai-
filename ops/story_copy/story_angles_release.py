"""Stage the FB/X editorial planner on the verified caption-worker baseline."""
from . import x_diversity_release as release


if __name__ == "__main__":
    release.BASE = "5be0f7f8b0dd488be5433a48e17a531df16c4244"
    release.FILES = ["features/story_copy/" + name + ".py"
                     for name in ("generator", "store", "worker", "story_angles")]
    release.main()
