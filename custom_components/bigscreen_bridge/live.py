"""Weather alerts, radar, headlines, scores and travel times from the owner's own entities.

Only the entities chosen in the integration's options (Live sources) are read; nothing is fetched
from anywhere else and nothing is filled in. Every answer says how old it is, and a source past the
age limit of its kind is left out. Text comes from feeds and services: it is cut, cleaned and shown
as plain text. Addresses, page bodies, origins and destinations are never passed on.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import DurationConverter

from .camera_sources import lifetime, television_url
from .cards import CARD
from .context import clean
from .references import Refused

KINDS = ("alerts", "radar", "news", "scores", "traffic")
OPTION = {kind: f"live_{kind}" for kind in KINDS}
# How old a source may be. A headline is as old as its entry; any other source is as old as the last
# report of its entity, which Home Assistant's polling integrations renew every 1 to 10 minutes.
MAX_AGE = {
    "alerts": timedelta(minutes=30),
    "radar": timedelta(minutes=30),
    "news": timedelta(hours=24),
    "scores": timedelta(minutes=30),
    "traffic": timedelta(minutes=30),
}
ROWS = 24  # the most a card takes
SHOWN = 30  # seconds a live card stays
UPDATED = ("last_update", "last_updated")  # attributes with the data's own time
AHEAD = timedelta(minutes=5)  # how far a picture's time may be ahead of this clock
YEARS = range(2000, 2100)  # another year is how services write that there is no date
DATE = re.compile(r"\d{4}-\d\d")  # how a written-out date starts
LONGEST = 7 * 24 * 60  # minutes: a longer travel time is a mistake
FARTHEST, HIGHEST = 1e6, 10**6  # the same for a distance and a score


class Unusable(Exception):
    """A source that has nothing to show, with the code that says why."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Source:
    """One chosen entity: its state, its attributes by lower-case name, and the time of its data."""

    state: Any
    attributes: Mapping[str, Any]
    at: datetime


def pick(source, names, limit):
    """The first of the values `names` that is usable text, or None."""
    return next((found for name in names if (found := clean(source.get(name), limit))), None)


def number(source, names):
    """The first of the values `names` that is a finite number, also when it is written as text."""
    for name in names:
        value = source.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            continue
        try:
            value = float(value)
        except (ValueError, OverflowError):
            continue
        if math.isfinite(value):
            return value
    return None


def _time(value):
    """A date and time, also one that is written out; None when it is none or an impossible one."""
    try:
        found = dt_util.parse_datetime(value) if isinstance(value, str) else value
        found = dt_util.as_utc(found) if isinstance(found, datetime) else None
    except (ValueError, OverflowError):
        return None
    return found if found and found.year in YEARS else None


def _name(state, limit=120):
    return clean(state.name, limit) or state.entity_id


def _when(at, now):
    """`14:05`, with the date when that is another day; in Home Assistant's time zone."""
    at, now = dt_util.as_local(at), dt_util.as_local(now)
    return at.strftime("%H:%M" if at.date() == now.date() else "%Y-%m-%d %H:%M")


def _source(hass, kind, entity_id, now):
    """The entity as a Source; Unusable when it is gone, offline or too old."""
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        raise Unusable("source_offline")
    if kind == "radar" and state.domain != "image":
        # A camera does not say when its picture was made; one that froze would look new for ever.
        raise Unusable("source_unreadable")
    attributes = {str(key).lower(): value for key, value in state.attributes.items()}
    at = state.last_reported
    if state.domain in ("event", "image"):  # their state is the time of the headline or picture
        own = _time(state.state)
        # Home Assistant writes an image's state every five minutes: its last report never gets old.
        if own is None or (state.domain == "image" and own - now > AHEAD):
            raise Unusable("source_unreadable")
    else:
        own = next((time for name in UPDATED if (time := _time(attributes.get(name)))), at)
    at = min(own, at)  # a time in the future says nothing
    if now - at > MAX_AGE[kind]:
        raise Unusable("stale")
    return Source(state, attributes, at)


def _until(value, now):
    """The end of an alert as text; None when it is no date, but looks like one."""
    if time := _time(value):
        return _when(time, now)
    text = clean(value, 40)
    return None if text and DATE.match(text) else text


def _ended(row, now):
    time = next((time for key in ("ends", "end") if (time := _time(row.get(key)))), now)
    return time < now


def _alert(found, name, words, now):
    """The row of one active alert; `found`: what is known of it."""
    # `ends` is when the event ends, `expires` often only when the message is renewed.
    ends = (_until(found.get(key), now) for key in ("ends", "end", "expires"))
    until = next(filter(None, ends), None)
    details = [pick(found, ("severity",), 40), until and words["until"].format(time=until)]
    return {
        "label": pick(found, ("event", "headline", "title"), 120) or name,
        "detail": ", ".join(filter(None, details)) or None,
    }


def _alerts(source, words, now):
    lists = [source.attributes.get(key) for key in ("alerts", "entries", "warnings")]
    if found := next((value for value in lists if isinstance(value, list) and value), None):
        rows = [
            {str(key).lower(): v for key, v in row.items()} if isinstance(row, dict) else {} for row in found
        ]
        return [_alert(row, _name(source.state), words, now) for row in rows if not _ended(row, now)]
    count = number({"state": source.state.state}, ("state",))
    if source.state.state == "on" or (count is not None and count > 0):
        if _ended(source.attributes, now):
            return []
        return [_alert(source.attributes, _name(source.state), words, now)]
    if source.state.state == "off" or count == 0:
        return []
    raise Unusable("source_unreadable")  # a state nobody can call "no alert"


def _news(source, words, now):
    title = pick(source.attributes, ("title",), 120)
    if title is None:
        raise Unusable("source_unreadable")
    return [{"label": title, "detail": clean(f"{_name(source.state, 160)}, {_when(source.at, now)}", 160)}]


def _score(value):
    """A score as text: a number, or a short text such as `6-4`."""
    if type(value) is int:
        return str(value) if abs(value) < HIGHEST else None
    return clean(value, 16)


def _scores(source, words, now):
    get = source.attributes.get
    team = pick(source.attributes, ("team_abbr", "team_name"), 40)
    other = pick(source.attributes, ("opponent_abbr", "opponent_name"), 40)
    game = str(source.state.state).upper()
    if team and game == "BYE":
        return [{"label": team, "detail": words["game_bye"]}]
    if not team or not other:  # also when the service finds no game
        raise Unusable("source_unreadable")
    mine, theirs = _score(get("team_score")), _score(get("opponent_score"))
    label = f"{team} {mine} - {theirs} {other}" if mine and theirs else f"{team} - {other}"
    date = _time(get("date"))
    at = clean(get("clock"), 40) if game == "IN" else date and _when(date, now)
    said = {"PRE": words["game_pre"], "IN": words["game_in"], "POST": words["game_post"]}
    details = [said.get(game) or clean(source.state.state, 40), at]
    return [{"label": label, "detail": ", ".join(filter(None, details))}]


def _traffic(source, words, now):
    time = number({"state": source.state.state}, ("state",))
    unit = source.attributes.get("unit_of_measurement")
    if time is None or unit not in DurationConverter.VALID_UNITS:
        raise Unusable("source_unreadable")
    minutes = DurationConverter.convert(time, unit, "min")
    if not 0 <= minutes <= LONGEST:
        raise Unusable("source_unreadable")
    name = _name(source.state)
    rows = [{"label": clean(name, 64), "value": str(round(minutes)), "unit": "min"}]
    distance = number(source.attributes, ("distance",))
    if distance is not None and 0 <= distance <= FARTHEST:
        # Its unit is not among the attributes, so none is given.
        rows.append({"label": clean(f"{words['distance']}: {name}", 64), "value": f"{distance:.10g}"})
    return rows


def _radar(source, words, now):
    return [{"label": _name(source.state), "detail": _when(source.at, now)}]


ROWS_OF = {"alerts": _alerts, "radar": _radar, "news": _news, "scores": _scores, "traffic": _traffic}


def _updated(times, now, words):
    """`Updated 14:05`, or the two ends when the sources are not of the same minute."""
    first, last = _when(min(times), now), _when(max(times), now)
    if first == last:
        return words["updated"].format(time=last)
    return words["updated_between"].format(first=first, last=last)


def _card(kind, rows, summary, words):
    """The checked card, or the Refused when it is too large; vol.Invalid for a row no card takes."""
    items = [{k: v for k, v in row.items() if v} for row in rows]
    return CARD(
        {
            "layout": "key_value" if kind == "traffic" else "list",
            "title": words[OPTION[kind]],
            "summary": summary,
            **({"items": items} if items else {"state": "empty"}),
        }
    )


def _read(hass, kind, entity_id, words, now):
    """(time, rows) of one source; Unusable for whatever is wrong with it, foreseen or not."""
    try:
        source = _source(hass, kind, entity_id, now)
        rows = ROWS_OF[kind](source, words, now)
        _card(kind, rows[:ROWS], "-", words)
    except (ValueError, OverflowError, TypeError, vol.Invalid) as exc:
        raise Unusable("source_unreadable") from exc
    return source.at, rows


def summary(hass, options, kind, words, now=None):
    """(the `live_summary` answer, the card or None): what the chosen sources of this kind say now.

    With no source that can be used there is no card, and never an answer that nothing is going on.
    """
    now = now or dt_util.utcnow()
    chosen = options.get(OPTION[kind]) or []
    chosen = [chosen] if isinstance(chosen, str) else chosen
    answer = {
        "status": "unavailable",
        "code": "not_configured",
        "configure": None,
        "kind": kind,
        "items": [],
        "as_of": None,
        "truncated": False,
        "shown": False,
        "show_code": None,
    }
    if not chosen:
        return answer, None
    read, problems = [], []
    for entity_id in chosen:
        try:
            read.append(_read(hass, kind, entity_id, words, now))
        except Unusable as exc:
            problems.append(exc.code)
    if kind == "news":
        read.sort(key=lambda found: found[0], reverse=True)
    rows = [row for _, found in read for row in found]
    # "No active alerts" is only true when every source has said so.
    if not read or (problems and not rows):
        return {**answer, "code": problems[0]}, None
    times = [at for at, _ in read]
    said = [_updated(times, now, words)] + [words["partial"]] * bool(problems)
    if not rows:
        said.insert(0, words["no_alerts"])
    fitting = rows[:ROWS]
    while True:
        truncated = len(fitting) < len(rows)
        card = _card(kind, fitting, ". ".join(said + [words["truncated"]] * truncated), words)
        if not isinstance(card, Refused):
            break
        fitting = fitting[:-1]  # too large
    items = [
        {"label": row["label"], "detail": row["detail"]}
        if "detail" in row
        else {"label": row["label"], "detail": " ".join(filter(None, (row["value"], row.get("unit"))))}
        for row in fitting
    ]
    answer.update(
        status="ok",
        code="partial" if problems else None,
        items=items,
        as_of=max(times).isoformat(),
        truncated=truncated,
    )
    return answer, card


def radar_picture(hass, entry, answer, words):
    """Glance's content for the chosen radar: a picture at a signed address of Home Assistant."""
    # Imported here: this module must load without the http component set up.
    from homeassistant.components.http.auth import async_sign_path

    entity_id = entry.options[OPTION["radar"]]
    path = async_sign_path(hass, f"/api/image_proxy/{entity_id}", lifetime(SHOWN), use_content_user=True)
    (row,) = answer["items"]
    return {
        "type": "image",
        "url": television_url(hass, entry) + path,
        "title": f"{words[OPTION['radar']]}. {words['updated'].format(time=row['detail'])}",
    }
