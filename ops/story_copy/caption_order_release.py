"""Switch only the caption worker after active generations have finished."""
from . import x_diversity_release as release


if __name__ == "__main__":
    release.BASE = "b3c2c5afc85e3c4f50b2f04f367e1698e951ccb7"
    release.FILES = ["features/story_copy/" + name + ".py" for name in ("alerts", "sources", "store")]
    release.main()
