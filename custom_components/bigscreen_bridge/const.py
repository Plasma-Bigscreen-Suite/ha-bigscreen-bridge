DOMAIN = "bigscreen_bridge"
DEFAULT_PORT = 8765

# Ambient's settings that take one of a set of values, with Ambient's own values (its
# src/core/settings.cpp): the options of the `configure_ambient` action and of the selects.
AMBIENT_CHOICES = {
    "source": ["scenic", "immich"],
    "style": ["kenburns", "pan", "crossfade", "still", "panorama"],
    "min_resolution": ["any", "hd", "4k", "screen"],
    "picture_shape": ["any", "panorama"],
    "people_match": ["any", "all"],
    "media": ["photos", "videos", "both"],
    "motion": ["full", "reduced", "none"],
    "burn_in_protection": ["off", "standard", "strong"],
    "clock_position": [
        "moving",
        "top_left",
        "top",
        "top_right",
        "right",
        "bottom_right",
        "bottom",
        "bottom_left",
        "left",
    ],
    "text_color": ["white", "shifting", "dim"],
    "scenery": ["photos", "motion"],
}
