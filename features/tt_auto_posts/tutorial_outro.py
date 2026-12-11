"""Source limits for the two promotion variants of the fixed tutorial outro."""

SOURCE_LIMITS = {"tutorial_outro_600s": 599, "tutorial_outro_180s": 180}

# The approved 11.766667-second outro overlaps the source by 0.9 seconds.
# Account duration limits and the catalog's source durations are whole seconds.
OUTRO_NET_SECONDS_CEIL = 11
