"""Looking media up for an assistant: bounded results, each with a short-lived reference.

Films, series and episodes come from the library stored in Stremio, videos from the search
VacuumTube shows (opening it is the one lookup that changes the screen), channels from Flimmer,
and songs, artists, albums and playlists from Music Assistant, which owns the television's music.
Nothing here plays anything: `playback.py` does, for a reference handed out here.
"""

import asyncio
import logging
import re
import unicodedata
from dataclasses import replace
from time import monotonic

from homeassistant.exceptions import ServiceNotFound
from homeassistant.helpers import entity_registry as er

from .client import ERRORS, BridgeClientError, code_of, status_of
from .context import IMDB, application, clean, section
from .media_player import couchside_music
from .references import TTL, Target, close_cards, store

_LOGGER = logging.getLogger(__name__)
PAGE, PAGES = 50, 4  # how much of a library is read: its first 200 entries
DEADLINE = 45.0  # seconds a lookup may take in all: somebody is waiting for the spoken answer
READS, READ_PAUSE = 3, 1.5  # reads of a search's results, and the seconds between them
CHANNEL_PAGES = 20  # of PAGE channels each: Flimmer's first 1000
CHANNELS_LAST = 300.0  # seconds the channel list is kept
APPS = {"youtube": "vacuumtube", "channel": "flimmer"}  # where a kind is found, if not in Stremio
# kind -> the key of its list in Music Assistant's answer
MUSIC = {"track": "tracks", "artist": "artists", "album": "albums", "playlist": "playlists"}
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
FACTS = ("year", "artist", "channel", "season", "episode")
# What the bridge refuses a read of the search results with -> the answer's code.
NO_RESULTS = {"unsupported": "results_unsupported", "invalid_response": "results_invalid"}


def normalise(text):
    """Case, compatibility forms, punctuation and runs of spaces do not tell titles apart."""
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[\W_]+", " ", text).strip()


def match(items, query, limit):
    """The values of the (name, value) items: the exact names first, then those with every word."""
    wanted = normalise(query)
    words = set(wanted.split())
    names = [(normalise(name), value) for name, value in items]
    exact = [value for name, value in names if words and name == wanted]
    partial = [value for name, value in names if words and name != wanted and words <= set(name.split())]
    return (exact + partial)[:limit]


def nothing(status, code=None):
    """An answer without results."""
    return {
        "status": status,
        "code": code,
        "selectable": False,
        "result_set": None,
        "expires_in": int(TTL),
        "results": [],
    }


def _found(hass, coordinator, user_id, targets):
    """The answer with a reference for each target; the order is the one to show and to say."""
    if not targets:
        return nothing("no_match")
    # The number a person hears and sees stays with a result when others have been played.
    targets = [replace(t, facts={**t.facts, "position": n}) for n, t in enumerate(targets, 1)]
    entry_id = coordinator.entry.entry_id
    result_set, refs = store(hass).issue(entry_id, user_id, targets)
    close_cards(hass, coordinator, store(hass).dead_cards(entry_id))
    rows = [
        {
            "position": target.facts["position"],
            "ref": ref,
            "title": target.title,
            **{key: target.facts.get(key) for key in FACTS},
            "kind": target.kind,
        }
        for ref, target in zip(refs, targets, strict=True)
    ]
    return {
        **nothing("selection_required"),
        "selectable": True,
        "result_set": result_set,
        "results": rows,
    }


async def _library(coordinator):
    """(name, id, kind) of the films and series in Stremio's library, in its order.

    The second value is whether that is the whole library; it is not when it has more pages than are
    read.
    """
    found, offset = [], 0
    for _ in range(PAGES):
        page = await coordinator.client.command("browse", app="stremio", offset=offset, limit=PAGE)
        try:
            for item in page["items"]:
                kind = str(item.get("media_content_type")).removeprefix("stremio_")
                name = clean(item["name"])
                if kind in ("movie", "series") and name:
                    found.append((name, str(item["id"]), kind))
            offset = page["next_offset"]
            if offset is None:
                return found, True
            if type(offset) is not int:
                raise ValueError("Invalid page continuation")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise BridgeClientError("Invalid library page", "invalid_response") from exc
    return found, False


def _title(item):
    name, content_id, kind = item
    return Target("stremio", kind, content_id, name, kind, {})


def _episode(library, whole, query, limit, season, episode):
    """The episode of the one series that matches, else the series to choose from.

    In a library that was not read to its end, nobody knows that a series is the only one.
    """
    series = [(item[0], item) for item in library if item[2] == "series"]
    found = match(series, query, len(series))  # all of them: `limit` must not make one the only one
    exact = [item for item in found if normalise(item[0]) == normalise(query)]
    chosen = exact or found
    if len(chosen) != 1 or not whole:
        return [_title(item) for item in chosen[:limit]]
    name, series_id, _ = chosen[0]
    if not IMDB.fullmatch(series_id):
        return []  # only an IMDb series id says how its episodes are named
    content_id = {"series_id": series_id, "video_id": f"{series_id}:{season}:{episode}"}
    return [Target("stremio", "episode", content_id, name, "episode", {"season": season, "episode": episode})]


async def _stremio(coordinator, kind, query, limit, season, episode):
    library, whole = await _library(coordinator)
    if kind == "episode":
        return _episode(library, whole, query, limit, season, episode)
    return [_title(item) for item in match([(item[0], item) for item in library], query, limit)]


async def search_results(coordinator, query):
    """(videos, None) of the search for `query` on screen, or ([], the code that says why none).

    A video is (id, title, channel). One bad row drops the whole list: its order is what "the
    second one" means.
    """
    try:
        answer = await coordinator.client.command("search_results", app="vacuumtube")
    except ERRORS as exc:
        return [], NO_RESULTS.get(code_of(exc), "results_not_ready")
    try:
        videos = [(row["video_id"], clean(row["title"]), clean(row["channel"])) for row in answer["results"]]
        shown = normalise(answer["query"])
        if not all(VIDEO_ID.fullmatch(video_id) and title for video_id, title, _ in videos):
            raise ValueError("Invalid video")
    except (KeyError, TypeError, ValueError):
        return [], "results_invalid"
    wanted = normalise(query)  # "" for a query without a letter or digit: it says nothing
    if not videos or not wanted or shown != wanted:
        return [], "results_empty"
    return videos, None


async def _youtube(hass, coordinator, user_id, query, limit):
    """The answer from the results on screen, once the search has been opened."""
    for read in range(READS):
        if read:
            await asyncio.sleep(READ_PAUSE)
        videos, code = await search_results(coordinator, query)
        if code in (None, "results_invalid"):
            break
    if code:
        return nothing("search_opened", code)
    targets = [
        Target("vacuumtube", "video", video_id, title, "youtube", {"channel": channel, "query": query})
        for video_id, title, channel in videos[:limit]
    ]
    return _found(hass, coordinator, user_id, targets)


async def _read_channels(coordinator):
    """((name, id, number) of Flimmer's channels, whether its catalogue is still loading)."""
    found, offset, loading = [], 0, False
    for _ in range(CHANNEL_PAGES):
        page = await coordinator.client.command("browse", app="flimmer", offset=offset, limit=PAGE)
        try:
            loading = loading or page.get("loading") is True
            for item in page["items"]:
                if not isinstance(item["id"], str):
                    raise ValueError("Invalid channel")
                if name := clean(item["name"]):
                    found.append((name, item["id"], clean(str(item.get("number") or ""), 16)))
            offset = page["next_offset"]
            if offset is None:
                break
            if type(offset) is not int:
                raise ValueError("Invalid page continuation")
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise BridgeClientError("Invalid channel page", "invalid_response") from exc
    return found, loading


async def _channels(coordinator, query, limit):
    """The channels with exactly this name, or with the name the owner gave this alias.

    Nothing close is offered: a wrong channel is worse than a question.
    """
    now = monotonic()
    if coordinator.channels is None or now >= coordinator.channels[0]:
        channels, loading = await _read_channels(coordinator)
        coordinator.channels = None if loading else (now + CHANNELS_LAST, channels)
    else:
        (_, channels), loading = coordinator.channels, False
    aliases = coordinator.entry.options.get("channel_aliases", {})
    said = normalise(query)
    alias = next((normalise(name) for alias, name in aliases.items() if normalise(alias) == said), None)
    for wanted in filter(None, (said, alias)):
        chosen = [channel for channel in channels if normalise(channel[0]) == wanted]
        if chosen:
            return [
                Target("flimmer", "channel", channel_id, name, "channel", {"channel": number})
                for name, channel_id, number in chosen[:limit]
            ]
    if loading:
        raise BridgeClientError("Flimmer is loading its channels", "not_ready")
    return []


def _music_target(kind, item):
    """A row of Music Assistant's answer as a target, or None when it cannot be played or named."""
    item = section(item)
    uri, title, version = item.get("uri"), clean(item.get("name")), clean(item.get("version"))
    if not isinstance(uri, str) or not uri or not title:
        return None
    if version and normalise(version) not in normalise(title):
        title = clean(f"{title} ({version})")
    artists = item.get("artists")
    names = [clean(section(a).get("name")) for a in artists] if isinstance(artists, list) else []
    return Target("music", "music", uri, title, kind, {"artist": clean(", ".join(filter(None, names)))})


async def _music(hass, coordinator, kind, query, limit, context):
    """Music Assistant's own search, in its order: (targets, None), or ([], the refusal)."""
    player = couchside_music(hass, coordinator.data)
    registered = player and er.async_get(hass).async_get(player.entity_id)
    if not registered or not registered.config_entry_id:
        return [], ("unavailable", "music_assistant_absent")
    try:
        answer = await hass.services.async_call(
            "music_assistant",
            "search",
            {
                "config_entry_id": registered.config_entry_id,
                "name": query,
                "media_type": [kind],
                "limit": limit,
            },
            blocking=True,
            return_response=True,
            context=context,
        )
    except ServiceNotFound:
        return [], ("unavailable", "music_assistant_absent")
    except Exception as exc:  # also the errors of its client library, which it passes on
        _LOGGER.debug("Music Assistant's search failed: %s", type(exc).__name__)
        return [], ("error", "music_search_failed")
    items = section(answer).get(MUSIC[kind])
    if not isinstance(items, list):
        return [], ("error", "invalid_response")
    return [target for item in items if (target := _music_target(kind, item))][:limit], None


def _unable(coordinator, kind):
    """The code that says why this television has no such lookup, or None."""
    app = application(coordinator.data, APPS.get(kind, "stremio"))
    if not app.get("installed"):
        return "app_not_installed"
    if kind == "youtube" and "youtube_search" not in app.get("content_types", []):
        return "unsupported"
    if kind == "channel" and "flimmer_channel" not in app.get("content_types", []):
        return "flimmer_no_control"
    if kind not in APPS and not app.get("browse"):
        return "no_library"
    return None


async def lookup(hass, coordinator, user_id, kind, query, limit, season=None, episode=None, *, context=None):
    """The `lookup_media` answer for one television. `context`: of the call, for Music Assistant."""
    if kind not in MUSIC and (code := _unable(coordinator, kind)):
        return nothing("unavailable", code)
    deadline, late = asyncio.timeout(DEADLINE), "error"
    try:
        async with deadline:
            if kind == "youtube":
                search = {"content_type": "search", "content_id": query}
                await coordinator.client.command("open", app="vacuumtube", **search)
                late = "search_opened"  # which stays true when its results take too long
                # An older results card would lie over the search and keep the remote.
                shown = store(hass).cards_of(coordinator.entry.entry_id, user_id)
                close_cards(hass, coordinator, shown)
                return await _youtube(hass, coordinator, user_id, query, limit)
            if kind in MUSIC:
                targets, refusal = await _music(hass, coordinator, kind, query, limit, context)
                if refusal:
                    return nothing(*refusal)
            elif kind == "channel":
                targets = await _channels(coordinator, query, limit)
            else:
                targets = await _stremio(coordinator, kind, query, limit, season, episode)
    except ERRORS as exc:
        if deadline.expired():
            return nothing(late, "lookup_timeout")
        return nothing(status_of(code_of(exc)), code_of(exc))
    return _found(hass, coordinator, user_id, targets)
