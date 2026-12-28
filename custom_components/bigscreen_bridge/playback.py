"""Playing a looked-up result by its reference, once, and saying only what was seen to happen.

The reference is used up before anything is sent, so no repeat of a call can send twice. Then the
result is checked against the television as it is now, and one command goes out. "playing" is
reported only when the television shows that very content start to play after the command was sent.
"""

import asyncio
import contextlib
import logging

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event

from .cards import music_playing
from .client import ERRORS, BridgeClientError, code_of, status_of
from .context import application, finite, section
from .lookup import search_results
from .media_player import couchside_music
from .references import Refused, close_cards, store

_LOGGER = logging.getLogger(__name__)
DEADLINE = 45.0  # seconds playing may take in all: somebody waits for the answer
EVIDENCE_TIMEOUT = 10.0  # seconds for the television to show that it plays
# A song or video starts again when its position goes from later than DRIFT seconds after it to at most
# BEGINNING. Reports of a position differ by a second or two.
BEGINNING, DRIFT = 15.0, 3.0
# The answers after which something is on the way to the screen, where the results card would cover it.
# With `selection_required` it is the film's page, where the person chooses a stream with the remote.
OPENED = ("playing", "requested", "details_opened", "selection_required")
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


class _Start:
    """Watches from before a command is sent until the content is seen to start playing.

    What was already playing has started only when something else was seen in between, or when its
    position went back to the beginning. Any later report of it says no more than the one before.
    """

    def __init__(self, look, listen, over=lambda: False):
        """`look`: (whether the content plays, its position), or None while nobody can tell.

        `listen`: calls the function it is given at every change, and returns what ends that.
        """
        self._look, self._over = look, over
        self._already, self._position = look() or (True, None)
        self._started, self._done = False, asyncio.Event()
        self.close = listen(self._changed)

    @callback
    def _changed(self, *_):
        seen = self._look()
        if seen is None:
            self._started = False
        else:
            playing, position = seen
            self._already = self._already and playing
            again = None not in (position, self._position) and (
                position <= BEGINNING and self._position - position > DRIFT
            )
            self._started = playing and (self._started or not self._already or again)
        if self._started or self._over():
            self._done.set()
        else:
            self._done.clear()

    async def seen(self):
        """Wait for it, for EVIDENCE_TIMEOUT at most; whether it was seen."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(EVIDENCE_TIMEOUT):
                await self._done.wait()
        return self._started


def _on_bridge(coordinator, target):
    """The start of `target` in the snapshots the bridge pushes; nothing is asked of the television."""

    def look():
        if not coordinator.last_update_success:  # the last snapshot of a lost connection
            return None
        media = section(application(coordinator.data, target.app).get("media"))
        return evidence(coordinator.data, target), finite(media.get("position"))

    return _Start(look, coordinator.async_add_listener, lambda: coordinator.closing)


def _on_music(hass, entity_id, target):
    """The start of `target` in what Music Assistant's player reports."""

    def look():
        state = hass.states.get(entity_id)
        if state is None or state.state != "playing":
            return False, None
        same = state.attributes.get("media_content_id") == target.content_id
        return same, music_playing(state)["position"]

    return _Start(look, lambda changed: async_track_state_change_event(hass, entity_id, changed))


async def _open_music(hass, coordinator, target, context, opened):
    """Play it on Music Assistant's player of this television, then show it there.

    `opened` is called once it was taken, before its start is awaited.
    """
    entity_id = couchside_music(hass, coordinator.data).entity_id
    start = _on_music(hass, entity_id, target)
    try:
        try:
            await hass.services.async_call(
                "media_player",
                "play_media",
                {
                    "entity_id": entity_id,
                    "media_content_id": target.content_id,
                    "media_content_type": "music",
                },
                blocking=True,
                context=context,
            )
        except TimeoutError:  # sent, and nobody knows what became of it
            return _answer("requested", "unconfirmed", target)
        except Exception as exc:  # also the errors of Music Assistant's client library
            _LOGGER.debug("Music Assistant could not play: %s", type(exc).__name__)
            return _answer("error", "music_failed", target)
        opened()
        if "couchside_now_playing" in application(coordinator.data, "couchside").get("content_types", []):
            with contextlib.suppress(*ERRORS):  # the music plays, seen or not
                shown = {"content_type": "now_playing", "content_id": ""}
                await coordinator.client.command("open", app="couchside", **shown)
        return _answer("playing" if await start.seen() else "requested", None, target)
    finally:
        start.close()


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


async def _open(coordinator, target, resume, opened):
    """Send the one command; the answer of `play_reference` for it.

    `opened` is called once it was taken, before its start is awaited.
    """
    options = {"resume": resume} if target.app == "stremio" else {}
    start = _on_bridge(coordinator, target)
    try:
        result = await coordinator.client.command(
            "open",
            app=target.app,
            content_type=target.content_type,
            content_id=target.content_id,
            **options,
        )
        if target.kind == "series":
            return _answer("details_opened", None, target)
        chooses = section(result).get("delivery") in ("detail", "stream_selection")
        if target.app == "stremio" and (chooses or not resume):
            return _answer("selection_required", None, target)
        opened()  # an application may start only once it has the remote
        return _answer("playing" if await start.seen() else "requested", None, target)
    except ERRORS as exc:
        code = exc.code if isinstance(exc, BridgeClientError) else None
        if code in (None, "command_timeout"):  # sent, and nobody knows what became of it
            return _answer("requested", "unconfirmed", target)
        return _answer(status_of(code), code_of(exc), target)
    finally:
        start.close()


async def play(hass, coordinator, user_id, ref, resume=False, *, from_tv=False, context=None):
    """The `play_reference` answer. `from_tv`: chosen with that television's own remote.

    `context`: of the call, for Music Assistant.
    """
    if not coordinator.client.connected:
        return _answer("unavailable", "tv_offline")
    references, entry_id = store(hass), coordinator.entry.entry_id
    try:
        target = references.redeem(ref, entry_id, user_id, from_tv=from_tv)
    except Refused as exc:
        return _answer("error", exc.code, clarify=True)
    if from_tv:  # Glance closed the card when the choice was delivered
        references.cards_with(entry_id, ref)

    def opened():
        close_cards(hass, coordinator, references.cards_with(entry_id, ref))

    answer = await _carry_out(hass, coordinator, target, resume, context, opened)
    if answer["status"] in OPENED:
        opened()
    return answer


async def _carry_out(hass, coordinator, target, resume, context, opened):
    """Play what a reference stands for, within the DEADLINE; the answer of `play_reference`."""
    late = _answer("error", "play_timeout", target)
    try:
        async with asyncio.timeout(DEADLINE):
            if refusal := await _refusal(hass, coordinator, target):
                status, code = refusal
                return _answer(status, code, target, **({"clarify": True} if code == "stale" else {}))
            late = _answer("requested", "unconfirmed", target)  # from here on it may have been sent
            if target.app == "music":
                return await _open_music(hass, coordinator, target, context, opened)
            return await _open(coordinator, target, resume, opened)
    except TimeoutError:
        return late
