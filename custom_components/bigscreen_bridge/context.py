"""What an assistant is told about a television, taken from the bridge's snapshot only.

Every key is always there; what the bridge did not say is None, never a guess. Text comes from
the applications, so it is plain, bounded and without control characters, and it stays data.
"""

import math
import re
import unicodedata

STATES = ("playing", "paused", "buffering", "idle")
TYPES = {"couchside": "music", "flimmer": "channel", "vacuumtube": "video"}
VIDEO_APPS = ("stremio", "flimmer", "vacuumtube")
INTERRUPTIONS = "interruption_list"  # in `features`: the snapshot lists who holds the sound
IMDB = re.compile(r"tt[0-9]{7,9}")
ROWS, PLAYERS = 16, 8  # the most interruptions, and players of each, that are passed on
EPISODE = re.compile(r"S(\d{1,4})E(\d{1,4})")


def visible(value):
    """`value` without the characters nobody sees, such as text direction, Unicode tags and
    the supplementary variation selectors.

    They can hide words that only a machine reads. The two joiners and the other variation
    selectors are parts of emoji and scripts.
    """
    return "".join(
        c
        for c in value
        if c in "\u200c\u200d" or (unicodedata.category(c) != "Cf" and not "\U000e0100" <= c <= "\U000e01ef")
    )


def clean(value, limit=200):
    """`value` as one line of plain text of at most `limit` characters; None when there is none."""
    if not isinstance(value, str):
        return None
    value = "".join(c for c in visible(value) if c.isspace() or unicodedata.category(c) not in ("Cc", "Cs"))
    value = re.sub(r"\s+", " ", value)
    return value.strip()[:limit].strip() or None


def finite(value):
    """A number of seconds, or None."""
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return value


def whole(value):
    return value if type(value) is int and value >= 0 else None


def section(value):
    """`value` when it is an object, else an empty one."""
    return value if isinstance(value, dict) else {}


def application(data, app_id):
    """The application's entry in the snapshot, or {}."""
    return next((a for a in data.get("apps") or [] if a.get("id") == app_id), {})


def _imdb_id(media):
    for value in (media.get("imdb_id"), media.get("content_id")):
        if isinstance(value, str) and IMDB.fullmatch(value):
            return value
    return None


def _episode(media):
    """(season, episode): numbers from the application, or read from an older one's `S1E2`."""
    season, episode = whole(media.get("season")), whole(media.get("episode_number"))
    label = EPISODE.match(str(media.get("episode") or ""))
    if season is None and episode is None and label:
        return int(label[1]), int(label[2])
    return season, episode


def _now_playing(app_id, playing, media):
    state = playing.get("state") or media.get("state")
    channel = section(media.get("channel"))
    names = (playing.get("title"), media.get("title"), section(channel.get("current")).get("title"))
    title = next((t for t in map(clean, (*names, channel.get("name"))) if t), None)
    if state not in STATES or (state == "idle" and not title):
        return None
    season, episode = _episode(media)
    position, duration = (
        finite(playing.get(key) if playing.get(key) is not None else media.get(key))
        for key in ("position", "duration")
    )
    return {
        "app": clean(app_id),
        "title": title,
        "type": clean(media.get("type")) or TYPES.get(app_id),
        "imdb_id": _imdb_id(media),
        "season": season,
        "episode": episode,
        "artist": None if app_id in VIDEO_APPS else clean(playing.get("artist") or media.get("artist")),
        "channel": clean(channel.get("name")),
        "position": position,
        "duration": duration,
        "state": state,
    }


def _interruption(row):
    """One interruption with the keys this version knows; each text cleaned."""
    players = row.get("players")
    found = {
        "id": clean(row.get("id")),
        "owner": clean(row.get("owner")),
        "reason": clean(row.get("reason")),
        "players": [clean(p) for p in players[:PLAYERS]] if isinstance(players, list) else [],
    }
    found.update({key: row[key] for key in ("resume", "release_audio") if type(row.get(key)) is bool})
    if isinstance(row.get("released"), dict):
        released = list(row["released"].items())[:PLAYERS]
        found["released"] = {clean(str(key)): value is True for key, value in released}
    return found


def _interruptions(data):
    rows = data.get("interruptions")
    if INTERRUPTIONS not in (data.get("features") or []) or not isinstance(rows, list):
        return None
    return [_interruption(row) for row in rows if isinstance(row, dict)][:ROWS]


def build_context(data):
    """The `get_context` answer for one snapshot."""
    playing = section(data.get("now_playing"))
    # A player the bridge cannot name has the app None: it is not the application on screen.
    app_id = playing.get("app") if playing else data.get("active_app")
    app = application(data, app_id)
    audio_open = app.get("audio_open")
    return {
        "status": "ok",
        "tv": clean(data.get("name")),
        "active_app": clean(data.get("active_app")),
        "now_playing": _now_playing(app_id, playing, section(app.get("media"))),
        "audio": {
            "audio_open": audio_open if type(audio_open) is bool else None,
            "interruptions": _interruptions(data),
            "codec": None,
            # The bridge reads the output with `wpctl`, which answers only on PipeWire.
            "backend": "pipewire" if section(data.get("audio")).get("available") is True else None,
            "output": None,
            "passthrough_configured": None,
            "receiver_decoding": None,
        },
    }
