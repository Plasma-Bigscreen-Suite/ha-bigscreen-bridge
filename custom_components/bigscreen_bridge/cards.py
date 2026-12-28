"""Cards for Glance (content type `card`, schema 1): the schema, the byte limit, built-in cards.

A card is data only: plain text, numbers, artwork addresses and opaque references. Any other key
is refused here, by the bridge and by Glance, so a card can carry no action, script or markup.

The built-in cards take their fixed text as `words`: the options of `selector.card_text` in the
translations, by key.
"""

import ipaddress
import math
import re

import voluptuous as vol
from homeassistant.util import dt as dt_util

from .context import build_context, clean, finite, visible
from .entity import APP_NAMES
from .references import Refused
from .validation import number, pattern, text

LIMIT = 12000  # bytes of a card as `card_size` counts them
SCHEMA = 1
SHORTEST = 5  # seconds: the least a card with references may live
FEATURE = "cards"  # in the `features` of the snapshot and of Glance: each of them takes cards
UNAVAILABLE = ("glance_absent", "cards_unsupported", "layout_unsupported", "nothing_playing")
LAYOUT = re.compile(r"[a-z0-9_]{1,64}")  # a layout's name, known here or not
# An image address: these ASCII characters, and `%` only as an escape. The rule is spelled out here
# and the same in the bridge and in Glance, whose URL libraries disagree about odd addresses.
URL_TEXT = re.compile(r"(?:[!#$&'()*+,\-./0-9:;=?@A-Z\[\]_a-z~]|%[0-9A-Fa-f]{2}){1,1024}")
URL_PARTS = re.compile(r"(?i:https?)://(\[[^][@/?#%]*\]|[^][@:/?#]+)(?::([0-9]*))?(?:[/?#].*)?")
HOST_LABEL = re.compile(r"(?!-)[A-Za-z0-9_-]{1,63}(?<!-)")  # one part of a host name


def _sendable(value):
    """Half a surrogate pair has no UTF-8 form, so it could not be sent to the television."""
    if any("\ud800" <= c <= "\udfff" for c in value):
        raise vol.Invalid("not valid Unicode text: it has half of a surrogate pair")
    return value


def _string(value):
    """Only what is text already: a number would be shown here and refused by the bridge."""
    if not isinstance(value, str):
        raise vol.Invalid("expected text")
    return value


def _text(high, low=1):
    """Plain text, less the characters nobody sees; U+0080 to U+009F, which `text` lets pass, are refused."""
    return vol.All(_string, visible, text(low, high), _sendable, vol.Match(r"^[^\x80-\x9f]*\Z"))


def _valid_host(host):
    """Whether `host` is a name (of 253 characters with its final dot) or an IP address.

    An IPv6 address is in brackets. It has no zone (`%eth0`): URL_PARTS lets no `%` in there.
    """
    labels = host.removesuffix(".").split(".")
    if not host.startswith("[") and not labels[-1].isdecimal():
        return len(host) <= 253 and all(map(HOST_LABEL.fullmatch, labels))
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return (address.version == 6) == host.startswith("[")


def _image(value):
    """The address of a picture, unchanged; it says nothing about whether the television trusts it."""
    parts = isinstance(value, str) and URL_TEXT.fullmatch(value) and URL_PARTS.fullmatch(value)
    if not parts or len(value) > 1024 or not _valid_host(parts[1]):
        raise vol.Invalid("expected an http(s) address without credentials, at most 1024 characters")
    if parts[2] and not 1 <= int(parts[2]) <= 65535:
        raise vol.Invalid("expected a port from 1 to 65535")
    return value


REF = vol.All(_string, pattern(r"[A-Za-z0-9_-]{22}"))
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
        {_LABEL: _text(120), _DETAIL: _text(80), vol.Optional("image"): _image, vol.Optional("ref"): REF},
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
        vol.Required("layout"): str,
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


def _content(card):
    return {"type": "card", "schema": SCHEMA, **card}


def card_size(value, sent=str):
    """The bytes of `value` as compact UTF-8 JSON, counted the same in every language.

    A number counts by its value and not by its spelling: the digits of a whole number below 2**53
    and its sign, 24 bytes for any other. Of text only `"` and `\\` count as escaped. A loop, so that
    no depth of nesting is too much. TypeError or UnicodeEncodeError for what is not JSON.

    `sent`: turns a text into what is sent of it.
    """
    size, rest = 0, [value]
    while rest:
        part = rest.pop()
        if isinstance(part, str):
            part = sent(part)
            size += 2 + len(part.encode()) + part.count('"') + part.count("\\")
        elif isinstance(part, dict) and all(isinstance(key, str) for key in part):
            size += 2 + max(0, 2 * len(part) - 1)  # braces, colons and commas
            rest += [*part, *part.values()]
        elif isinstance(part, list):
            size += 2 + max(0, len(part) - 1)
            rest += part
        elif part is None or isinstance(part, bool):
            size += 5 if part is False else 4
        elif isinstance(part, (int, float)):
            whole = abs(part) < 2**53 and part == int(part)
            size += len(str(int(part))) if whole else 24
        else:
            raise TypeError("not JSON")
    return size


def _judged(card):
    """`card` when it can be checked here, else a Refused with the code of the answer.

    In the contract's order: the schema, the layout, the size. The rest of a card of another version
    cannot be judged, so it must not be called malformed.
    """
    if not isinstance(card, dict):
        raise vol.Invalid("expected a card")
    if "schema" in card and number(-math.inf, math.inf, integer=True)(card["schema"]) != SCHEMA:
        return Refused("cards_unsupported")
    layout = card.get("layout")
    if not isinstance(layout, str) or not LAYOUT.fullmatch(layout):
        raise vol.Invalid("expected the name of a layout")
    if layout not in LAYOUTS:
        return Refused("layout_unsupported")
    try:
        size = card_size(_content(card), visible)  # what is dropped from a text is not sent
    except (TypeError, ValueError):
        return card  # it holds something that is not plain JSON, such as a date: the schema decides
    return Refused("card_too_large") if size > LIMIT else card


def _checked(card):
    return card if isinstance(card, Refused) else _WHOLE(card)


_WHOLE = vol.Schema(vol.All(_BASE, _whole_card))
# The card, or the Refused to answer with: this version cannot check it, or it is too large.
CARD = vol.Schema(vol.All(_judged, _checked))


def encode(card):
    """The content object Glance takes; Refused when it is too large."""
    content = _content(card)
    if card_size(content) > LIMIT:
        raise Refused("card_too_large")
    return content


def references(content):
    """The references on a card that is sent."""
    if not isinstance(content, dict) or content.get("type") != "card":
        return []
    rows = [*content.get("items", []), *content.get("actions", [])]
    return [row["ref"] for row in rows if "ref" in row]


def pages(card):
    size = card.get("page_size") or LAYOUTS[card["layout"]][2]
    return max(1, math.ceil(len(card.get("items", [])) / size))


def supported(data, layout):
    """None when this television shows cards of `layout`, else the code that says why not."""
    glance = (data.get("components") or {}).get("glance")
    if not isinstance(glance, dict) or glance.get("ready") is False:
        return "glance_absent"
    schema = glance.get("card_schema")
    offered = all(FEATURE in (source.get("features") or []) for source in (data, glance))
    if not offered or type(schema) is not int or schema != SCHEMA:
        return "cards_unsupported"
    return None if layout in (glance.get("card_layouts") or []) else "layout_unsupported"


def _row(label, value, words):
    return {"label": clean(label, 64), "value": clean(value, 120) or words["unknown"]}


def _clock(seconds):
    """`2:35:00`, or `12:05` under an hour."""
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def music_playing(state):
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


def now_playing_card(data, music_state, words):
    """What plays now, or None. `music_state`: Music Assistant's player for Couchside, if any."""
    playing = build_context(data)["now_playing"] or {}
    if music_state is not None and (playing.get("app") or data.get("active_app")) == "couchside":
        playing = music_playing(music_state)
    if playing.get("state") not in ("playing", "paused", "buffering"):
        return None
    rows = [("title", playing["title"])]
    rows += [(key, playing[key]) for key in ("artist", "album", "channel") if playing.get(key)]
    if playing.get("season") is not None and playing.get("episode") is not None:
        rows.append(("episode", _episode(playing, words)))
    if playing["position"] is not None:
        position = _clock(playing["position"])
        if playing["duration"]:
            position = words["position_of"].format(position=position, duration=_clock(playing["duration"]))
        rows.append(("position", position))
    rows.append(("state", words[playing["state"]]))
    items = [_row(words[key], value, words) for key, value in rows]
    return {"layout": "key_value", "title": words["now_playing"], "items": items}


def _episode(facts, words):
    return words["episode_number"].format(season=facts["season"], episode=facts["episode"])


def results_card(rows, expires, words):
    """The results of a lookup to choose from, numbered as they were returned and said aloud."""
    items = []
    for number_, (ref, target) in enumerate(rows, 1):
        facts = target.facts
        details = [str(facts[key]) for key in ("year", "artist", "channel") if facts.get(key)]
        if facts.get("season") and facts.get("episode"):
            details.append(_episode(facts, words))
        details.append(words[target.kind])
        items.append(
            {
                "label": clean(f"{facts.get('position', number_)}. {target.title}", 120),
                "detail": clean(" - ".join(details), 160),
                "ref": ref,
            }
        )
    return {"layout": "list", "title": words["choose_one"], "items": items, "expires": expires}


def _yes_no(value, words):
    return words["unknown" if value is None else "yes" if value else "no"]


def _owner(value, words):
    """A readable name for who holds an interruption: `org.bigscreen.Assist`, `home_assistant`."""
    if not value:
        return words["unknown"]
    name = value.rpartition(".")[2].replace("_", " ")
    return name.title() if name.islower() else name


def _player(value):
    """`app:stremio` as the application's name, any other player as the bridge names it."""
    name = str(value).partition(":")[2] or str(value)
    return APP_NAMES.get(name, name)


def audio_card(context, words):
    """Who has the TV's sound; "unknown" for everything that is not measured."""
    audio = context["audio"]
    held = audio["interruptions"]
    if held is None:
        owners = released = words["unknown"]
    else:
        owners = ", ".join(dict.fromkeys(_owner(row["owner"], words) for row in held)) or words["nobody"]
        let_go = {}
        for row in held:
            let_go.update(row.get("released", {}))
        said = {True: words["released_yes"], False: words["released_no"]}
        released = ", ".join(said[ok].format(player=_player(p)) for p, ok in let_go.items())
        released = released or words["not_requested"]
    rows = (
        ("sound_open", _yes_no(audio["audio_open"], words)),
        ("held_by", owners),
        ("released", released),
        ("codec", audio["codec"]),
        ("passthrough", _yes_no(audio["passthrough_configured"], words)),
        ("receiver_decoding", audio["receiver_decoding"]),
    )
    items = [_row(words[key], value, words) for key, value in rows]
    return {"layout": "key_value", "title": words["tv_sound"], "items": items}
