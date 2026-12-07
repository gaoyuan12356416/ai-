"""Stage persistent 429 model retries using the existing scoped worker switch."""

from . import x_diversity_release as release


if __name__ == "__main__":
    release.BASE = "86ab6384f3b52aa5642588419dddc5bd09d37d65"
    release.FILES = ["features/story_copy/" + name + ".py" for name in ("generator", "store", "worker")]
    release.main()
