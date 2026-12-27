"""Playing a looked-up result by its reference, once, and saying only what was seen to happen.

The reference is used up before anything is sent, so no repeat of a call can send twice. Then the
result is checked against the television as it is now, and one command goes out. "playing" is
reported only when the television shows that very content playing after the command was sent.
"""

import asyncio
import contextlib

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event

from .client import ERRORS, BridgeClientError, code_of, status_of
from .context import application, section
from .lookup import search_results
from .media_player import couchside_music
from .references import Refused, store

DEADLINE = 45.0  # seconds playing may take in all: somebody waits for the answer
EVIDENCE_TIMEOUT = 10.0  # seconds for the television to show that it plays
# Of the snapshot's `content_types`, by application.
PREFIXES = {"stremio": "stremio_", "vacuumtube": "youtube_", "flimmer": "flimmer_"}


def _answer(status, code=None, target=None, **more):
    return {
        "status": status,
        "code": code,
        "title": target and target.title,
        "kind": target and target.kind,
        **more,
    }


def evidence(data, target):
    """Whether the snapshot shows this content with the state "playing"."""
    media = section(application(data, target.app).get("media"))
    if target.app == "flimmer":
        media = {**media, "content_id": section(media.get("channel")).get("id")}
    wanted, key = target.content_id, "content_id"
    if isinstance(wanted, dict):  # an episode: its series is the application's content id
        wanted, key = wanted["video_id"], "video_id"
    return media.get("state") == "playing" and media.get(key) == wanted


async def _until(seen, listen, over=lambda: False):
    """Wait until `seen()`, for EVIDENCE_TIMEOUT at most or until `over()`; whether it was seen.

    `listen`: calls the function it is given at every change, and returns what ends that.
    """
    if seen():
        return True
    done = asyncio.Event()

    @callback
    def changed(*_):
        if over() or seen():
            done.set()

    remove = listen(changed)
    try:
        async with asyncio.timeout(EVIDENCE_TIMEOUT):
            await done.wait()
    except TimeoutError:
        return False
    finally:
        remove()
    return seen()


async def _confirmed(coordinator, target, before):
    """Wait for the evidence in the snapshots the bridge pushes; nothing is asked of the television.

    `before`: the snapshot from before the command. It is no evidence, and neither is the last one
    of a connection that is lost.
    """

    def seen():
        current = coordinator.last_update_success and coordinator.data is not before
        return current and evidence(coordinator.data, target)

    return await _until(seen, coordinator.async_add_listener, lambda: coordinator.closing)


async def _open_music(hass, coordinator, target, context):
    """Play it on Music Assistant's player of this television, then show it there."""
    before = couchside_music(hass, coordinator.data)
    entity_id = before.entity_id
    try:
        await hass.services.async_call(
            "media_player",
            "play_media",
            {"entity_id": entity_id, "media_content_id": target.content_id, "media_content_type": "music"},
            blocking=True,
            context=context,
        )
    except HomeAssistantError:
        return _answer("error", "music_failed", target)
    if "couchside_now_playing" in application(coordinator.data, "couchside").get("content_types", []):
        with contextlib.suppress(*ERRORS):  # the music plays, seen or not
            shown = {"content_type": "now_playing", "content_id": ""}
            await coordinator.client.command("open", app="couchside", **shown)

    def seen():
        state = hass.states.get(entity_id)
        current = state is not None and state is not before and state.state == "playing"
        return current and state.attributes.get("media_content_id") == target.content_id

    playing = await _until(seen, lambda changed: async_track_state_change_event(hass, entity_id, changed))
    return _answer("playing" if playing else "requested", None, target)


async def _refusal(hass, coordinator, target):
    """Why the television cannot play this now, as (status, code); None when it can."""
    if target.app == "music":
        absent = couchside_music(hass, coordinator.data) is None
        return ("unavailable", "music_assistant_absent") if absent else None
    app = application(coordinator.data, target.app)
    if not app.get("installed"):
        return "unavailable", "app_not_installed"
    if PREFIXES[target.app] + target.content_type not in app.get("content_types", []):
        return "unavailable", "unsupported"
    if target.app == "vacuumtube":
        videos, _ = await search_results(coordinator, target.facts["query"])
        if target.content_id not in [video_id for video_id, *_ in videos]:
            return "error", "stale"
    return None


async def _open(coordinator, target, resume):
    """Send the one command; the answer of `play_reference` for it."""
    options = {"resume": resume} if target.app == "stremio" else {}
    before = coordinator.data
    try:
        result = await coordinator.client.command(
            "open",
            app=target.app,
            content_type=target.content_type,
            content_id=target.content_id,
            **options,
        )
    except ERRORS as exc:
        code = exc.code if isinstance(exc, BridgeClientError) else None
        if code in (None, "command_timeout"):  # sent, and nobody knows what became of it
            return _answer("requested", "unconfirmed", target)
        return _answer(status_of(code), code_of(exc), target)
    if target.kind == "series":
        return _answer("details_opened", None, target)
    chooses = section(result).get("delivery") in ("detail", "stream_selection")
    if target.app == "stremio" and (chooses or not resume):
        return _answer("selection_required", None, target)
    playing = await _confirmed(coordinator, target, before)
    return _answer("playing" if playing else "requested", None, target)


async def play(hass, coordinator, user_id, ref, resume=False, *, from_tv=False, context=None):
    """The `play_reference` answer. `from_tv`: chosen with that television's own remote.

    `context`: of the call, for Music Assistant.
    """
    if not coordinator.client.connected:
        return _answer("unavailable", "tv_offline")
    try:
        target = store(hass).redeem(ref, coordinator.entry.entry_id, user_id, from_tv=from_tv)
    except Refused as exc:
        return _answer("error", exc.code, clarify=True)
    late = _answer("error", "play_timeout", target)
    try:
        async with asyncio.timeout(DEADLINE):
            if refusal := await _refusal(hass, coordinator, target):
                status, code = refusal
                return _answer(status, code, target, **({"clarify": True} if code == "stale" else {}))
            late = _answer("requested", "unconfirmed", target)  # from here on it may have been sent
            if target.app == "music":
                return await _open_music(hass, coordinator, target, context)
            return await _open(coordinator, target, resume)
    except TimeoutError:
        return late
