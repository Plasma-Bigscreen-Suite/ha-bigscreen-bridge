"""Cards for Glance (content type `card`, schema 1): the schema, the byte limit, built-in cards.

A card is data only: plain text, numbers, artwork addresses and opaque references. Any other key
is refused here, by the bridge and by Glance, so a card can carry no action, script or markup.
"""

import math

import voluptuous as vol
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .client import compact
from .context import build_context, clean, finite
from .entity import APP_NAMES
from .references import Refused
from .validation import number, pattern, text, url

LIMIT = 12000  # bytes of a card as compact UTF-8 JSON
SCHEMA = 1
SHORTEST = 5  # seconds: the least a card with references may live
FEATURE = "cards"  # in the snapshot's `features`: the bridge forwards cards
UNAVAILABLE = ("glance_absent", "cards_unsupported", "layout_unsupported", "nothing_playing")
UNKNOWN = "Unknown"


def _sendable(value):
    """Half a surrogate pair has no UTF-8 form, so it could not be sent to the television."""
    if any("\ud800" <= c <= "\udfff" for c in value):
        raise vol.Invalid("not valid Unicode text: it has half of a surrogate pair")
    return value


def _text(high, low=1):
    """Plain text; also without the control characters U+0080 to U+009F that `text` lets pass."""
    return vol.All(text(low, high), _sendable, vol.Match(r"^[^\x80-\x9f]*\Z"))


REF = pattern(r"[A-Za-z0-9_-]{22}")
IMAGE = vol.All(cv.string, _sendable, url, vol.Length(max=1024))
_LABEL, _DETAIL = vol.Required("label"), vol.Optional("detail")
# layout -> (one item, the most items, the default page size)
LAYOUTS = {
    "text": ({vol.Required("text"): _text(600)}, 24, 1),
    "key_value": (
        {_LABEL: _text(64), vol.Required("value"): _text(120), vol.Optional("unit"): _text(16)},
        24,
        6,
    ),
    "list": ({_LABEL: _text(120), _DETAIL: _text(160), vol.Optional("ref"): REF}, 24, 6),
    "poster_grid": (
        {_LABEL: _text(120), _DETAIL: _text(80), vol.Optional("image"): IMAGE, vol.Optional("ref"): REF},
        12,
        6,
    ),
    "chart": ({_LABEL: _text(32), vol.Required("value"): number(-1e308, 1e308)}, 24, 8),
    "comparison": ({_LABEL: _text(64), vol.Required("values"): [_text(64, 0)]}, 12, 6),
    "steps": ({vol.Required("text"): _text(400), _DETAIL: _text(160)}, 24, 6),
}
_BASE = vol.Schema(
    {
        vol.Optional("schema"): number(SCHEMA, SCHEMA, integer=True),
        vol.Required("layout"): vol.In(list(LAYOUTS)),
        vol.Required("title"): _text(200),
        vol.Optional("summary"): _text(500),
        vol.Optional("state"): vol.In(["ready", "empty", "offline", "error"]),
        vol.Optional("items"): list,
        vol.Optional("page_size"): number(1, 8, integer=True),
        vol.Optional("expires"): number(SHORTEST, 3600, integer=True),
        vol.Optional("actions"): vol.All(
            [{vol.Required("label"): _text(40), vol.Required("ref"): REF}], vol.Length(max=4)
        ),
        vol.Optional("columns"): vol.All([_text(64)], vol.Length(2, 4)),
        vol.Optional("unit"): _text(16),
    }
)


def _whole_card(card):
    """The rules between a card's keys, and its items by its layout."""
    layout = card["layout"]
    item, most, _ = LAYOUTS[layout]
    items = vol.Schema(vol.All([item], vol.Length(max=most)))(card.get("items", []))
    if card.get("state", "ready") == "ready":
        if not items:
            raise vol.Invalid("a card that is ready needs items")
    elif items or "summary" not in card:
        raise vol.Invalid("a card that is not ready has a summary and no items")
    if ("columns" in card) != (layout == "comparison"):
        raise vol.Invalid("columns belong to a comparison, which needs them")
    if any(len(row["values"]) != len(card["columns"]) for row in items if "values" in row):
        raise vol.Invalid("a comparison row has one value for each column")
    if "unit" in card and layout != "chart":
        raise vol.Invalid("unit belongs to a chart")
    if (card.get("actions") or any("ref" in row for row in items)) and "expires" not in card:
        raise vol.Invalid("a card with a ref needs expires")
    return {**card, "items": items} if "items" in card else card


CARD = vol.Schema(vol.All(_BASE, _whole_card))


def encode(card):
    """The content object Glance takes; Refused when it is too large."""
    content = {"type": "card", "schema": SCHEMA, **card}
    if len(compact(content).encode()) > LIMIT:
        raise Refused("card_too_large")
    return content


def pages(card):
    size = card.get("page_size") or LAYOUTS[card["layout"]][2]
    return max(1, math.ceil(len(card.get("items", [])) / size))


def supported(data, layout):
    """None when this television shows cards of `layout`, else the code that says why not."""
    glance = (data.get("components") or {}).get("glance")
    if not isinstance(glance, dict) or glance.get("ready") is False:
        return "glance_absent"
    schema = glance.get("card_schema")
    if FEATURE not in (data.get("features") or []) or type(schema) is not int or schema != SCHEMA:
        return "cards_unsupported"
    return None if layout in (glance.get("card_layouts") or []) else "layout_unsupported"


def _row(label, value):
    return {"label": label, "value": clean(value, 120) or UNKNOWN}


def _clock(seconds):
    """`2:35:00`, or `12:05` under an hour."""
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def _music(state):
    """What Music Assistant's player plays, in the keys of the context's `now_playing`."""
    get = state.attributes.get
    position, duration = finite(get("media_position")), finite(get("media_duration"))
    at = get("media_position_updated_at")
    if position is not None and at and state.state == "playing":
        # Music Assistant reports the position when it changes course, not as it goes on.
        position += max(0, (dt_util.utcnow() - at).total_seconds())
        position = position if duration is None else min(position, duration)
    return {
        "title": get("media_title"),
        "artist": get("media_artist"),
        "album": get("media_album_name"),
        "position": position,
        "duration": duration,
        "state": state.state,
    }


def now_playing_card(data, music_state):
    """What plays now, or None. `music_state`: Music Assistant's player for Couchside, if any."""
    playing = build_context(data)["now_playing"] or {}
    if music_state is not None and (playing.get("app") or data.get("active_app")) == "couchside":
        playing = _music(music_state)
    if playing.get("state") not in ("playing", "paused", "buffering"):
        return None
    items = [_row("Title", playing["title"])]
    items += [
        _row(label, playing[key])
        for label, key in (("Artist", "artist"), ("Album", "album"), ("Channel", "channel"))
        if playing.get(key)
    ]
    if playing.get("season") is not None and playing.get("episode") is not None:
        items.append(_row("Episode", f"S{playing['season']} E{playing['episode']}"))
    if playing["position"] is not None:
        length = f" of {_clock(playing['duration'])}" if playing["duration"] else ""
        items.append(_row("Position", _clock(playing["position"]) + length))
    items.append(_row("State", playing["state"].capitalize()))
    return {"layout": "key_value", "title": "Now playing", "items": items}


_KINDS = {"movie": "Film", "series": "Series", "episode": "Episode", "youtube": "YouTube"}


def results_card(rows, expires):
    """The results of a lookup to choose from, numbered as they were returned and said aloud."""
    items = []
    for number_, (ref, target) in enumerate(rows, 1):
        facts = target.facts
        details = [str(facts[key]) for key in ("year", "artist", "channel") if facts.get(key)]
        if facts.get("season") and facts.get("episode"):
            details.append(f"S{facts['season']} E{facts['episode']}")
        details.append(_KINDS[target.kind])
        items.append(
            {
                "label": clean(f"{facts.get('position', number_)}. {target.title}", 120),
                "detail": clean(" - ".join(details), 160),
                "ref": ref,
            }
        )
    return {"layout": "list", "title": "Choose one", "items": items, "expires": expires}


def _yes_no(value):
    return UNKNOWN if value is None else "Yes" if value else "No"


def _owner(value):
    """A readable name for who holds an interruption: `org.bigscreen.Assist`, `home_assistant`."""
    name = (value or UNKNOWN).rpartition(".")[2].replace("_", " ")
    return name.title() if name.islower() else name


def _player(value):
    """`app:stremio` as the application's name, any other player as the bridge names it."""
    name = str(value).partition(":")[2] or str(value)
    return APP_NAMES.get(name, name)


def audio_card(context):
    """Who has the TV's sound; "Unknown" for everything that is not measured."""
    audio = context["audio"]
    held = audio["interruptions"]
    if held is None:
        owners = released = UNKNOWN
    else:
        owners = ", ".join(dict.fromkeys(_owner(row["owner"]) for row in held)) or "Nobody"
        let_go = {}
        for row in held:
            let_go.update(row.get("released", {}))
        released = ", ".join(f"{_player(p)}: {'yes' if ok else 'no'}" for p, ok in let_go.items())
        released = released or "Not requested"
    return {
        "layout": "key_value",
        "title": "TV sound",
        "items": [
            _row("Sound output open", _yes_no(audio["audio_open"])),
            _row("Held by", owners),
            _row("Released", released),
            _row("Soundtrack format", audio["codec"]),
            _row("Passthrough configured", _yes_no(audio["passthrough_configured"])),
            _row("Receiver decoding", audio["receiver_decoding"]),
        ],
    }
