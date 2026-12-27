"""Realistic bridge data, shaped like what bigscreen-bridge sends (protocol 1)."""

import copy

DEVICE_ID = "11111111-2222-3333-4444-555555555555"
SECOND_DEVICE_ID = "66666666-7777-8888-9999-000000000000"


def app(app_id, **overrides):
    """One entry of `snapshot.apps`."""
    names = {
        "couchside": "Couchside",
        "stremio": "Stremio TV",
        "flimmer": "Flimmer",
        "vacuumtube": "VacuumTube",
    }
    entry = {
        "id": app_id,
        "name": names.get(app_id, app_id),
        "installed": True,
        "running": False,
        "hook_installed": True,
        "control_available": False,
        "capabilities": ["focus"],
        "content_types": [],
        "state": "off",
        "media": {},
    }
    entry.update(overrides)
    return entry


def snapshot(**overrides):
    """A `state` frame of a television with the four applications installed and nothing playing."""
    state = {
        "type": "state",
        "protocol": 1,
        "device_id": DEVICE_ID,
        "name": "Living room TV",
        "active_app": None,
        "available": True,
        "apps": [app(i) for i in ("couchside", "stremio", "flimmer", "vacuumtube")],
        "audio": {"available": True, "volume": 0.4, "muted": False, "capabilities": ["set_volume", "mute"]},
        "power": {"display": {"display_on": True}, "capabilities": ["screen_on", "screen_off"]},
        "now_playing": None,
    }
    state.update(copy.deepcopy(overrides))
    return state


def dune(**media):
    """The Stremio entry of `apps` while a film plays; `media` changes what it reports."""
    playing = {
        "state": "playing",
        "title": "Dune",
        "type": "movie",
        "imdb_id": "tt1160419",
        "content_id": "tt1160419",
        "video_id": None,
        "position": 725.0,
        "duration": 9300.0,
        "updated_at": "2026-12-26T18:00:00+00:00",
        "audio_open": True,
    }
    return app(
        "stremio",
        running=True,
        control_available=True,
        audio_open=True,
        browse=True,
        capabilities=["focus", "play", "pause", "stop", "seek"],
        content_types=["stremio_movie", "stremio_series", "stremio_episode"],
        media={**playing, **media},
    )


def playing(entry, **now_playing):
    """A snapshot of a television with `entry` (from `app` or `dune`) on screen and playing."""
    media = entry["media"]
    return snapshot(
        active_app=entry["id"],
        apps=[
            entry,
            *(app(i) for i in ("couchside", "stremio", "flimmer", "vacuumtube") if i != entry["id"]),
        ],
        now_playing={
            "app": entry["id"],
            "state": media.get("state"),
            "source": "app",
            "title": media.get("title"),
            "image_url": None,
            **{key: media[key] for key in ("position", "duration", "updated_at") if key in media},
            **now_playing,
        },
    )


CARD_LAYOUTS = ["text", "key_value", "list", "poster_grid", "chart", "comparison", "steps"]


def cards_state(state=None):
    """`state` (default: nothing playing) with a bridge and a Glance that show cards."""
    state = snapshot() if state is None else state
    glance = {
        "protocol": 1,
        "component": "glance",
        "version": "1.9.0",
        "ready": True,
        "state": "idle",
        "capabilities": ["show", "open", "expand", "minimize", "dismiss", "toggle", "get_state"],
        "features": ["cards", "card_select"],
        "card_schema": 1,
        "card_layouts": list(CARD_LAYOUTS),
        "active": None,
        "queued": 0,
    }
    state["components"] = {**(state.get("components") or {}), "glance": glance}
    state["features"] = ["cards", "components", "events", "interruptions", "overlay_lifecycle"]
    return state


def minimal_card(layout):
    """The smallest card of a layout, as `show_card` takes it."""
    item = {
        "text": {"text": "A paragraph."},
        "key_value": {"label": "Inside", "value": "21"},
        "list": {"label": "First"},
        "poster_grid": {"label": "Dune"},
        "chart": {"label": "Mon", "value": 1.5},
        "comparison": {"label": "Mode", "values": ["Heat", ""]},
        "steps": {"text": "Boil water."},
    }[layout]
    extra = {"columns": ["Upstairs", "Downstairs"]} if layout == "comparison" else {}
    return {"layout": layout, "title": "A title", "items": [item], **extra}


def library(*titles):
    """An answer to Stremio's `browse`: (name, id, kind) of each title, paged as the request asks."""
    items = [
        {"id": i, "name": name, "content_type": kind, "path": None, "media_content_type": f"stremio_{kind}"}
        for name, i, kind in titles
    ]

    def browse(request):
        start, end = request["offset"], request["offset"] + request["limit"]
        return {"items": items[start:end], "next_offset": end if end < len(items) else None}

    return browse


DUNES = (
    ("Dune: Part Two", "tt15239678", "movie"),
    ("Alien", "tt0078748", "movie"),
    ("Dune", "tt1160419", "movie"),
    ("Dune", "tt0142032", "series"),
)
VIDEOS = [
    {"video_id": "M7lc1UVf-VE", "title": "Cats one", "channel": "Cat channel"},
    {"video_id": "dQw4w9WgXcQ", "title": "Cats two", "channel": "Other channel"},
]


def channels(*names, **more):
    """An answer to Flimmer's `browse`: channels numbered from 1, paged as the request asks."""
    items = [{"id": f"channel-{n:064x}", "name": name, "number": str(n)} for n, name in enumerate(names, 1)]

    def browse(request):
        start, end = request["offset"], request["offset"] + request["limit"]
        return {
            "items": items[start:end],
            "total": len(items),
            "loading": False,
            "next_offset": end if end < len(items) else None,
            **more,
        }

    return browse


def _music(kind, uri, name, version="", **more):
    return {"media_type": kind, "uri": uri, "name": name, "version": version, "image": None, **more}


# The answer of Home Assistant's `music_assistant.search`, as its own tests have it (2026.12): every
# list is there, and `version` may repeat what the name says.
MUSIC_SEARCH = {
    "albums": [
        _music(
            "album",
            "library://album/396",
            "Synth Punk EP",
            artists=[_music("artist", "library://artist/289", "A Space Love Adventure")],
            discart_image=None,
            explicit=False,
            favorite=False,
        ),
        _music(
            "album",
            "library://album/95",
            "Synthwave (The 80S Revival)",
            "The 80S Revival",
            artists=[_music("artist", "library://artist/96", "Various Artists")],
            discart_image=None,
            explicit=False,
            favorite=None,
        ),
    ],
    "artists": [],
    "audiobooks": [],
    "playlists": [],
    "podcasts": [],
    "radio": [],
    "tracks": [],
}


# Attributes of the entities behind the live cards. The names were read in the source of feedreader,
# waze_travel_time and meteoalarm (Home Assistant) and of the add-on nws_alerts, and for TeamTracker in
# its README. Every value is made up: no state of a running integration was seen.
LIVE_FEED = {
    "title": "Bridge reopens",
    "link": "https://news.example/bridge",
    "description": "<p>Summary</p>",
    "content": "<p>Body</p>",
}
LIVE_ALERT = {  # meteoalarm: one alert as the entity's own attributes
    "event": "Orange wind warning",
    "headline": "Wind",
    "severity": "Severe",
    "expires": "2026-12-26T21:00:00+00:00",
}
LIVE_ALERTS = {  # nws_alerts: a list, its names in upper case
    "Alerts": [
        {
            "Event": "Winter Storm Warning",
            "Severity": "Severe",
            "Expires": "2026-12-26T20:00:00+00:00",
            "Ends": "2026-12-27T03:00:00+00:00",
            "Description": "Text",
        },
        {"Event": "Wind Advisory", "Severity": "Moderate", "Expires": "2026-12-26T18:00:00Z", "Ends": None},
    ],
}
LIVE_TEAM = {
    "team_abbr": "OWL",
    "team_name": "Owls",
    "team_score": 21,
    "opponent_abbr": "FOX",
    "opponent_name": "Foxes",
    "opponent_score": 14,
    "clock": "4:21",
    "date": "2026-12-26T13:00Z",
    "event_url": "https://sport.example/1",
}
LIVE_TRAVEL = {
    "friendly_name": "Commute",
    "unit_of_measurement": "min",
    "duration": 34.4,
    "distance": 21.7,
    "route": "A1",
    "origin": "1 Example Street",
    "destination": "2 Sample Road",
}


def media_tv(**vacuumtube):
    """A television with Stremio's library and VacuumTube open, nothing playing."""
    video = {"browse": False, "content_types": ["youtube_video", "youtube_playlist", "youtube_search"]}
    stremio = dune(state="idle", title=None, imdb_id=None, content_id=None)
    return snapshot(
        apps=[app("couchside"), stremio, app("flimmer"), app("vacuumtube", **{**video, **vacuumtube})]
    )


# A row of `snapshot.interruptions` (feature `interruption_list`): Assist listens, Stremio let go.
INTERRUPTION = {
    "id": "i-1",
    "owner": "org.bigscreen.Assist",
    "reason": "assistant",
    "players": ["app:stremio"],
    "release_audio": True,
    "released": {"app:stremio": True},
}

LIGHTS = {
    "ledfx": {
        "available": True,
        "reason": None,
        "service": "active",
        "version": "2.1.9",
        "paused": False,
        "virtuals": [
            {
                "id": "tv-backlight",
                "name": "TV backlight",
                "active": True,
                "effect": "pitchSpectrum",
                "effect_name": "Pitch Spectrum",
                "brightness": 0.8,
                "color": None,
            },
            {
                "id": "desk",
                "name": "Desk",
                "active": False,
                "effect": "singleColor",
                "effect_name": "Single Color",
                "brightness": 1.0,
                "color": "#ff8000",
            },
        ],
        "devices": {"total": 7, "online": 6, "offline": ["right-controller"]},
        "scenes": [{"id": "blade-scene", "name": "Blade Scene", "active": False}],
        "effects": [
            {"type": "fire", "name": "Fire"},
            {"type": "pitchSpectrum", "name": "Pitch Spectrum"},
            {"type": "singleColor", "name": "Single Color"},
        ],
    },
    "hyperhdr": {
        "available": True,
        "reason": None,
        "service": "active",
        "output": False,
        "grabber": "V4L2:USB capture",
        "last_error": "VIDIOC_QBUF error",
        "effects": ["Candle", "Rainbow swirl"],
        "instances": [
            {"id": 0, "name": "Tv backlight", "running": True},
            {"id": 1, "name": "Right wall", "running": False},
        ],
    },
}

SENDSPIN = {
    "status": "connected",
    "auto_pause": True,
    "music_assistant_connected": True,
    "stream_active": False,
    "port": 8928,
    "listening": True,
    "server_address": "192.0.2.10:8927",
    "server_name": "Music Assistant",
    "player_id": "local-ma-player",
    "pairing_code": None,
    "pairing_error": None,
    "supervisor": {"state": "running", "exit_code": None},
    "last_log": "connected",
}

DIAGNOSTICS = {
    "service": {"version": "0.4.0", "started_at": "2026-12-05T09:00:00+00:00", "health": "ok"},
    "websocket": {"clients": 1},
    "discovery": {"enabled": True, "announced": True},
    "mqtt": {"configured": False},
    "kwin": {"windows": 2},
    "warnings": [{"message": "w", "at": "2026-12-05T10:00:00+00:00"}],
}


# `snapshot.update` as bigscreen-bridge reports it (its update_control.describe()).
UPDATE = {
    "installed": "0.5.0",
    "latest": "0.5.1",
    "available": True,
    "release_url": "https://github.com/Plasma-Bigscreen-Suite/bigscreen-bridge/releases/tag/v0.5.1",
    "channel": "stable",
    "auto": True,
    "checked_at": "2026-12-06T09:00:00.000Z",
    "check_error": None,
    "running": False,
    "phase": "idle",
    "target": None,
    "last_result": None,
}
