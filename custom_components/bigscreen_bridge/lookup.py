"""Looking media up for an assistant: bounded results, each with a short-lived reference.

Films, series and episodes come from the library stored in Stremio, videos from the search
VacuumTube shows (opening it is the one lookup that changes the screen). Nothing here plays
anything: `playback.py` does, for a reference handed out here.
"""

import asyncio
import re
import unicodedata
from dataclasses import replace

from .client import ERRORS, BridgeClientError, code_of, status_of
from .context import IMDB, application, clean
from .references import TTL, Target, store

PAGE, PAGES = 50, 4  # how much of a library is read: its first 200 entries
DEADLINE = 45.0  # seconds a lookup may take in all: somebody is waiting for the spoken answer
READS, READ_PAUSE = 3, 1.5  # reads of a search's results, and the seconds between them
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
    result_set, refs = store(hass).issue(coordinator.entry.entry_id, user_id, targets)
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


async def lookup(hass, coordinator, user_id, kind, query, limit, season=None, episode=None):
    """The `lookup_media` answer for one television."""
    app = application(coordinator.data, "vacuumtube" if kind == "youtube" else "stremio")
    if not app.get("installed"):
        return nothing("unavailable", "app_not_installed")
    if kind == "youtube" and "youtube_search" not in app.get("content_types", []):
        return nothing("unavailable", "unsupported")
    if kind != "youtube" and not app.get("browse"):
        return nothing("unavailable", "no_library")
    deadline, late = asyncio.timeout(DEADLINE), "error"
    try:
        async with deadline:
            if kind == "youtube":
                search = {"content_type": "search", "content_id": query}
                await coordinator.client.command("open", app="vacuumtube", **search)
                late = "search_opened"  # which stays true when its results take too long
                return await _youtube(hass, coordinator, user_id, query, limit)
            targets = await _stremio(coordinator, kind, query, limit, season, episode)
    except ERRORS as exc:
        if deadline.expired():
            return nothing(late, "lookup_timeout")
        return nothing(status_of(code_of(exc)), code_of(exc))
    return _found(hass, coordinator, user_id, targets)
