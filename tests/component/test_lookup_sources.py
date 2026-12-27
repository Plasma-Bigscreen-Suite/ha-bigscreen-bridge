"""`lookup_media` and `play_reference` for Flimmer's channels and for Music Assistant."""

import asyncio
import copy
from datetime import timedelta

import pytest
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceNotFound
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry

from custom_components.bigscreen_bridge import lookup, playback
from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.references import store

from ..fake_bridge import Failure
from ..snapshots import MUSIC_SEARCH, SENDSPIN, app, cards_state, channels, snapshot
from . import music_assistant, setup, unload

ARTE = f"channel-{1:064x}"
TRACK = {
    "media_type": "track",
    "uri": "library://track/7",
    "name": "Giorgio by Moroder",
    "version": "",
    "image": None,
    "artists": [{"name": "Daft Punk"}, {"name": "Giorgio Moroder"}, {"nonsense": 1}],
}


def channel_tv(**flimmer):
    flimmer = {"content_types": ["flimmer_channel"], **flimmer}
    couchside = app("couchside", content_types=["couchside_now_playing"])
    return cards_state(snapshot(apps=[couchside, app("flimmer", **flimmer)], sendspin=SENDSPIN))


@pytest.fixture
async def tv(hass, fake_bridge, entry, monkeypatch):
    monkeypatch.setattr(playback, "EVIDENCE_TIMEOUT", 0.05)
    fake_bridge.state = channel_tv()
    fake_bridge.results["browse"] = channels("ARTE HD", "News One HD", "News One", "Sport")
    fake_bridge.results["open"] = {}
    await setup(hass, entry)
    fake_bridge.commands.clear()
    yield entry
    await unload(hass, entry)


async def act(hass, action, user=None, **data):
    return await hass.services.async_call(
        DOMAIN, action, data, blocking=True, return_response=True, context=Context(user_id=user)
    )


async def find(hass, query, kind="channel", **data):
    return await act(hass, "lookup_media", kind=kind, query=query, **data)


async def refresh(entry, bridge, state):
    bridge.state = state
    await entry.runtime_data.async_refresh()
    bridge.commands.clear()


async def alias(hass, entry, bridge, **aliases):
    hass.config_entries.async_update_entry(entry, options={"channel_aliases": aliases})
    await hass.async_block_till_done()
    bridge.commands.clear()


# Channels


async def test_channel_by_exact_name(hass, fake_bridge, tv):
    found = await find(hass, "news one")
    assert (found["status"], found["selectable"]) == ("selection_required", True)
    (row,) = found["results"]
    assert (row["title"], row["kind"], row["channel"]) == ("News One", "channel", "3")
    ((_, target),) = store(hass).listing(found["result_set"], tv.entry_id)
    assert (target.app, target.content_type, target.content_id) == ("flimmer", "channel", f"channel-{3:064x}")
    assert (await find(hass, "?!"))["status"] == "no_match"
    assert fake_bridge.commands == [{"command": "browse", "app": "flimmer", "offset": 0, "limit": 50}]


async def test_channel_scan_follows_next_offset_to_the_end(hass, fake_bridge, tv):
    fake_bridge.results["browse"] = channels(*(f"Channel {n}" for n in range(1, 131)))
    assert [r["title"] for r in (await find(hass, "Channel 130"))["results"]] == ["Channel 130"]
    assert [c["offset"] for c in fake_bridge.commands] == [0, 50, 100]


async def test_at_most_twenty_pages_of_channels_are_read(hass, fake_bridge, tv):
    fake_bridge.results["browse"] = channels(*(f"Channel {n}" for n in range(1, 1101)))
    assert (await find(hass, "Channel 1001"))["status"] == "no_match"
    assert len(fake_bridge.commands) == 20


async def test_channel_alias_from_options(hass, fake_bridge, tv):
    await alias(hass, tv, fake_bridge, **{"The News!": "news one hd", "Sport": "ARTE HD"})
    assert [r["title"] for r in (await find(hass, "the news"))["results"]] == ["News One HD"]
    # A channel's own name comes before an alias.
    assert [r["title"] for r in (await find(hass, "sport"))["results"]] == ["Sport"]


async def test_alias_never_guesses(hass, fake_bridge, tv):
    await alias(hass, tv, fake_bridge, **{"the news": "News On", "again": "the news"})
    for query in ("the news", "again", "news", "arte"):
        found = await find(hass, query)
        assert (found["status"], found["results"]) == ("no_match", [])


async def test_two_channels_with_one_name_ask(hass, fake_bridge, tv):
    fake_bridge.results["browse"] = channels("ARTE", "Sport", "arte")
    found = await find(hass, "Arte")
    assert found["status"] == "selection_required"
    assert [(r["title"], r["channel"]) for r in found["results"]] == [("ARTE", "1"), ("arte", "3")]


async def test_flimmer_without_control_is_unavailable(hass, fake_bridge, tv):
    refused = ({"content_types": []}, "flimmer_no_control"), ({"installed": False}, "app_not_installed")
    for flimmer, code in refused:
        await refresh(tv, fake_bridge, channel_tv(**flimmer))
        found = await find(hass, "ARTE HD")
        assert (found["status"], found["code"]) == ("unavailable", code)
    assert fake_bridge.commands == []


async def test_channel_list_is_cached_five_minutes(hass, fake_bridge, tv, monkeypatch):
    now = 1000.0
    monkeypatch.setattr(lookup, "monotonic", lambda: now)
    await find(hass, "Sport")
    now += 299
    await find(hass, "ARTE HD")
    assert len(fake_bridge.commands) == 1
    now += 1
    await find(hass, "ARTE HD")
    assert len(fake_bridge.commands) == 2
    # It belongs to the connection: a reload reads the channels again.
    assert await hass.config_entries.async_reload(tv.entry_id)
    await hass.async_block_till_done()
    fake_bridge.commands.clear()
    await find(hass, "ARTE HD")
    assert len(fake_bridge.commands) == 1


async def test_a_list_that_is_still_loading_is_not_called_complete(hass, fake_bridge, tv):
    fake_bridge.results["browse"] = channels("ARTE HD", loading=True)
    found = await find(hass, "Sport")
    assert (found["status"], found["code"]) == ("unavailable", "not_ready")
    assert (await find(hass, "ARTE HD"))["results"][0]["title"] == "ARTE HD"
    fake_bridge.results["browse"] = channels("ARTE HD", "Sport")
    assert (await find(hass, "Sport"))["status"] == "selection_required"  # nothing was kept


@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        (Failure("not_ready"), "unavailable", "not_ready"),
        ("nonsense", "error", "invalid_response"),
        ({"items": [{"name": "ARTE HD"}], "next_offset": None}, "error", "invalid_response"),
        ({"items": [{"name": "ARTE HD", "id": 5}], "next_offset": None}, "error", "invalid_response"),
        ({"items": [], "next_offset": "1"}, "error", "invalid_response"),
    ],
)
async def test_a_failed_channel_read_carries_its_code(hass, fake_bridge, tv, answer, status, code):
    fake_bridge.results["browse"] = answer
    found = await find(hass, "ARTE HD")
    assert (found["status"], found["code"]) == (status, code)


async def test_a_channel_plays_only_on_evidence(hass, fake_bridge, tv):
    async def opened(request):
        channel = {"id": request["content_id"], "name": "ARTE HD"}
        media = {"state": "playing", "channel": channel}
        await fake_bridge.push(apps=channel_tv(media=media)["apps"])
        return {}

    (row,) = (await find(hass, "ARTE HD"))["results"]
    fake_bridge.commands.clear()
    found = await act(hass, "play_reference", ref=row["ref"])
    assert (found["status"], found["kind"]) == ("requested", "channel")
    sent = {"command": "open", "app": "flimmer", "content_type": "channel", "content_id": ARTE}
    assert fake_bridge.commands == [sent]
    (row,) = (await find(hass, "ARTE HD"))["results"]
    fake_bridge.results["open"] = opened
    assert (await act(hass, "play_reference", ref=row["ref"]))["status"] == "playing"


async def test_a_channel_is_not_played_without_control(hass, fake_bridge, tv):
    (row,) = (await find(hass, "ARTE HD"))["results"]
    await refresh(tv, fake_bridge, channel_tv(content_types=[]))
    found = await act(hass, "play_reference", ref=row["ref"])
    assert (found["status"], found["code"]) == ("unavailable", "unsupported")
    assert fake_bridge.commands == []


# Music


@pytest.fixture
def music(hass, tv):
    """Music Assistant with the television's player: what is asked of it, and what it answers."""

    class Music:
        reply = copy.deepcopy(MUSIC_SEARCH)
        starts = None  # the media_content_id the player then plays

    found = Music()
    found.searches, found.plays, found.asked = [], [], asyncio.Event()
    entry = MockConfigEntry(domain="music_assistant")
    entry.add_to_hass(hass)
    found.config_entry, found.player = entry, music_assistant(hass)
    er.async_get(hass).async_update_entity(found.player, config_entry_id=entry.entry_id)
    hass.states.async_set(found.player, "idle")

    async def search(service_call):
        found.searches.append(service_call)
        if isinstance(found.reply, Exception):
            raise found.reply
        return found.reply

    async def play_media(service_call):
        found.plays.append(service_call)
        found.asked.set()
        if isinstance(found.starts, BaseException):
            raise found.starts
        if found.starts:
            hass.states.async_set(found.player, "playing", {"media_content_id": found.starts})

    hass.services.async_register("music_assistant", "search", search, supports_response=SupportsResponse.ONLY)
    hass.services.async_register("media_player", "play_media", play_media)
    return found


async def test_music_search_uses_the_tvs_player(hass, hass_admin_user, fake_bridge, music):
    user = hass_admin_user.id
    await find(hass, "synth", "album", user=user, limit=3)
    (asked,) = music.searches
    assert dict(asked.data) == {
        "config_entry_id": music.config_entry.entry_id,
        "name": "synth",
        "media_type": ["album"],
        "limit": 3,
    }
    assert asked.context.user_id == user
    assert fake_bridge.commands == [] and music.plays == []


async def test_music_results_keep_the_artist(hass, tv, music):
    found = await find(hass, "synth", "album")
    assert found["status"] == "selection_required"
    assert [(r["title"], r["artist"], r["kind"]) for r in found["results"]] == [
        ("Synth Punk EP", "A Space Love Adventure", "album"),
        ("Synthwave (The 80S Revival)", "Various Artists", "album"),
    ]
    music.reply["tracks"] = [
        TRACK,
        {**TRACK, "version": "Live"},
        {"name": "No address"},
        "x",
        {**TRACK, "uri": 1},
    ]
    found = await find(hass, "giorgio", "track")
    assert [(r["title"], r["artist"]) for r in found["results"]] == [
        ("Giorgio by Moroder", "Daft Punk, Giorgio Moroder"),
        ("Giorgio by Moroder (Live)", "Daft Punk, Giorgio Moroder"),
    ]
    targets = [target for _, target in store(hass).listing(found["result_set"], tv.entry_id)]
    assert [target.content_id for target in targets] == ["library://track/7"] * 2
    for kind in ("artist", "playlist"):
        assert (await find(hass, "synth", kind))["status"] == "no_match"


async def test_music_results_can_be_shown(hass, fake_bridge, tv, music):
    fake_bridge.results["glance_show"] = {"overlay_id": "o-1"}
    for kind, key in (("track", "tracks"), ("artist", "artists"), ("playlist", "playlists")):
        music.reply[key] = [TRACK]
        found = await find(hass, "x", kind)
        shown = await act(hass, "show_card", builtin="media_results", result_set=found["result_set"])
        assert shown["status"] == "shown"
        (item,) = fake_bridge.commands[-1]["content"]["items"]
        assert item["label"] == "1. Giorgio by Moroder"
        assert item["detail"].endswith({"track": "Song", "artist": "Artist", "playlist": "Playlist"}[kind])


@pytest.mark.parametrize("without", ["entity", "entry", "state", "action"])
async def test_music_assistant_absent_is_unavailable(hass, fake_bridge, tv, music, without):
    if without == "entity":
        er.async_get(hass).async_remove(music.player)
    elif without == "entry":
        er.async_get(hass).async_update_entity(music.player, config_entry_id=None)
    elif without == "state":
        hass.states.async_set(music.player, "unavailable")
    else:
        hass.services.async_remove("music_assistant", "search")
    found = await find(hass, "synth", "track")
    assert (found["status"], found["code"]) == ("unavailable", "music_assistant_absent")
    assert fake_bridge.commands == []


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (HomeAssistantError("no"), "music_search_failed"),
        (RuntimeError("client library"), "music_search_failed"),
        (TimeoutError(), "music_search_failed"),
        ({}, "invalid_response"),
        ({"albums": 1}, "invalid_response"),
    ],
)
async def test_a_failed_music_search_carries_its_code(hass, tv, music, reply, code):
    music.reply = reply
    found = await find(hass, "synth", "album")
    assert (found["status"], found["code"]) == ("error", code)


async def test_track_plays_through_music_assistant(hass, hass_admin_user, fake_bridge, tv, music):
    user = hass_admin_user.id
    music.reply["tracks"], music.starts = [TRACK], TRACK["uri"]
    (row,) = (await find(hass, "giorgio", "track", user=user))["results"]
    found = await act(hass, "play_reference", user=user, ref=row["ref"])
    assert (found["status"], found["title"], found["kind"]) == ("playing", "Giorgio by Moroder", "track")
    (played,) = music.plays
    assert played.context.user_id == user
    assert played.data["entity_id"] == music.player
    assert (played.data["media_content_id"], played.data["media_content_type"]) == (TRACK["uri"], "music")
    # The television only shows what plays; the music is Music Assistant's.
    assert fake_bridge.commands == [
        {"command": "open", "app": "couchside", "content_type": "now_playing", "content_id": ""}
    ]


async def test_music_that_starts_later_or_not_at_all(hass, fake_bridge, tv, music, monkeypatch):
    music.reply["tracks"] = [TRACK]
    playing = {"media_content_id": TRACK["uri"]}
    hass.states.async_set(music.player, "playing", playing)  # from before: no evidence
    fake_bridge.results["open"] = Failure("not_ready")  # showing it fails: the music goes on
    (row,) = (await find(hass, "giorgio", "track"))["results"]
    assert (await act(hass, "play_reference", ref=row["ref"]))["status"] == "requested"
    monkeypatch.setattr(playback, "EVIDENCE_TIMEOUT", 5)
    music.asked.clear()
    (row,) = (await find(hass, "giorgio", "track"))["results"]
    asking = hass.async_create_task(act(hass, "play_reference", ref=row["ref"]))
    async with asyncio.timeout(5):
        await music.asked.wait()
    hass.states.async_set(music.player, "playing", {"media_content_id": "library://track/8"})
    await asyncio.sleep(0.05)
    assert not asking.done()
    hass.states.async_set(music.player, "playing", playing)
    assert (await asking)["status"] == "playing"


@pytest.mark.parametrize(
    ("before", "after", "status"),
    [
        ({"media_position": 100}, [("playing", {"media_position": 110})], "requested"),
        ({"media_position": 100}, [("playing", {"media_position": 99.5})], "requested"),
        ({"media_position": 100}, [("playing", {"media_position": 60})], "requested"),
        ({"media_position": 100}, [("playing", {"volume_level": 0.5})], "requested"),
        ({}, [("playing", {"media_position": 0})], "requested"),
        ({"media_position": 100}, [("playing", {"media_position": 0})], "playing"),
        (
            {"media_position": 0, "media_position_updated_at": dt_util.utcnow() - timedelta(seconds=100)},
            [("playing", {"media_position": 0})],  # reported once, at the song's start
            "playing",
        ),
        ({"media_position": 100}, [("idle", {}), ("playing", {"media_position": 100})], "playing"),
    ],
)
async def test_a_song_that_was_already_playing_must_start_again(
    hass, fake_bridge, tv, music, monkeypatch, before, after, status
):
    """Any later report of the same song, such as another volume, does not say that it started."""
    song = {"media_content_id": TRACK["uri"]}
    music.reply["tracks"] = [TRACK]
    hass.states.async_set(music.player, "playing", {**song, **before})
    monkeypatch.setattr(playback, "EVIDENCE_TIMEOUT", 0.3)
    (row,) = (await find(hass, "giorgio", "track"))["results"]
    asking = hass.async_create_task(act(hass, "play_reference", ref=row["ref"]))
    async with asyncio.timeout(5):
        await music.asked.wait()
    await asyncio.sleep(0.05)
    for state, attributes in after:
        hass.states.async_set(music.player, state, {**song, **attributes})
        await asyncio.sleep(0)
    assert (await asking)["status"] == status


@pytest.mark.parametrize("error", [RuntimeError("client library"), ServiceNotFound("a", "b")])
async def test_music_that_fails_in_any_way_is_a_result(hass, fake_bridge, tv, music, error):
    music.reply["tracks"], music.starts = [TRACK], error
    (row,) = (await find(hass, "giorgio", "track"))["results"]
    found = await act(hass, "play_reference", ref=row["ref"])
    assert (found["status"], found["code"]) == ("error", "music_failed")
    assert len(music.plays) == 1 and fake_bridge.commands == []


async def test_music_that_does_not_answer_in_time_may_play(hass, fake_bridge, tv, music):
    """It was sent, and nobody knows what became of it."""
    music.reply["tracks"], music.starts = [TRACK], TimeoutError()
    (row,) = (await find(hass, "giorgio", "track"))["results"]
    found = await act(hass, "play_reference", ref=row["ref"])
    assert (found["status"], found["code"]) == ("requested", "unconfirmed")
    assert len(music.plays) == 1 and fake_bridge.commands == []


async def test_music_that_is_given_up_is_not_called_failed(hass, fake_bridge, tv, music):
    music.reply["tracks"], music.starts = [TRACK], asyncio.CancelledError()
    (row,) = (await find(hass, "giorgio", "track"))["results"]
    with pytest.raises(asyncio.CancelledError):
        await act(hass, "play_reference", ref=row["ref"])


async def test_music_that_is_refused_or_gone(hass, fake_bridge, tv, music):
    music.reply["tracks"], music.starts = [TRACK, TRACK], HomeAssistantError("no")
    first, second = (await find(hass, "giorgio", "track"))["results"]
    found = await act(hass, "play_reference", ref=first["ref"])
    assert (found["status"], found["code"]) == ("error", "music_failed")
    hass.states.async_set(music.player, "unavailable")
    found = await act(hass, "play_reference", ref=second["ref"])
    assert (found["status"], found["code"]) == ("unavailable", "music_assistant_absent")
    assert len(music.plays) == 1 and fake_bridge.commands == []


async def test_couchside_that_cannot_show_music_is_not_asked(hass, fake_bridge, tv, music):
    state = channel_tv()
    state["apps"][0]["content_types"] = []
    await refresh(tv, fake_bridge, state)
    music.reply["tracks"], music.starts = [TRACK], TRACK["uri"]
    (row,) = (await find(hass, "giorgio", "track"))["results"]
    assert (await act(hass, "play_reference", ref=row["ref"]))["status"] == "playing"
    assert fake_bridge.commands == []
