"""`play_reference`, the results card, and a result chosen with the television's own remote."""

import asyncio
import json
import logging

import pytest
import voluptuous as vol
from homeassistant.core import Context
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from custom_components.bigscreen_bridge import client, coordinator, lookup, playback
from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.diagnostics import async_get_config_entry_diagnostics
from custom_components.bigscreen_bridge.references import TTL, References, Target, store

from ..fake_bridge import TOKEN, Failure
from ..snapshots import DUNES, SECOND_DEVICE_ID, VIDEOS, app, cards_state, dune, library, media_tv
from . import push, setup, unload
from .test_assist_tools import SCRIPTS, assist_api, call

SECOND = VIDEOS[1]["video_id"]


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(hass):
    """The reference store with a clock the test moves."""
    clock = Clock()
    hass.data[f"{DOMAIN}_references"] = References(clock=clock)
    return clock


def answers(bridge):
    """What a television that does as it is told answers."""
    bridge.results["browse"] = library(*DUNES)
    bridge.results["search_results"] = {"app": "vacuumtube", "query": "cats", "results": VIDEOS}
    bridge.results["glance_show"] = {"overlay_id": "o-1"}

    def opened(request):
        return {
            "delivery": "detail" if request["app"] == "stremio" else request["content_type"] + "_selected"
        }

    bridge.results["open"] = opened


@pytest.fixture
async def tv(hass, fake_bridge, entry, clock, monkeypatch):
    monkeypatch.setattr(lookup, "READ_PAUSE", 0)
    monkeypatch.setattr(playback, "EVIDENCE_TIMEOUT", 0.05)
    fake_bridge.state = cards_state(media_tv())
    answers(fake_bridge)
    await setup(hass, entry)
    fake_bridge.commands.clear()
    yield entry
    await unload(hass, entry)


async def act(hass, action, user=None, **data):
    return await hass.services.async_call(
        DOMAIN, action, data, blocking=True, return_response=True, context=Context(user_id=user)
    )


async def find(hass, bridge, kind="youtube", query="cats", **data):
    """The references of a lookup, whose own commands are then forgotten."""
    found = await act(hass, "lookup_media", kind=kind, query=query, **data)
    bridge.commands.clear()
    return found, [row["ref"] for row in found["results"]]


def opens(bridge):
    return [c for c in bridge.commands if c["command"] == "open"]


def watching(video_id, state="playing"):
    """The applications while VacuumTube plays a video."""
    video = {"state": state, "video_id": video_id, "content_id": video_id, "title": "Cats"}
    return [app("vacuumtube", content_types=["youtube_video", "youtube_search"], media=video)]


async def test_second_youtube_result_plays_that_video(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge)

    async def opened(request):
        await fake_bridge.push(apps=watching(request["content_id"]))
        return {"delivery": "video_selected"}

    fake_bridge.results["open"] = opened
    assert await act(hass, "play_reference", ref=refs[1]) == {
        "status": "playing",
        "code": None,
        "title": "Cats two",
        "kind": "youtube",
    }
    assert opens(fake_bridge) == [
        {"command": "open", "app": "vacuumtube", "content_type": "video", "content_id": SECOND}
    ]


async def test_evidence_that_arrives_after_the_answer_counts(hass, fake_bridge, tv, monkeypatch):
    monkeypatch.setattr(playback, "EVIDENCE_TIMEOUT", 5)
    _, refs = await find(hass, fake_bridge)
    playing = hass.async_create_task(act(hass, "play_reference", ref=refs[1]))
    await until(lambda: opens(fake_bridge))
    await fake_bridge.push(apps=watching(SECOND, "buffering"))
    await fake_bridge.push(apps=watching(SECOND))
    assert (await playing)["status"] == "playing"


@pytest.mark.parametrize(
    ("silent", "answer"),
    [("search_results", ("error", "play_timeout")), ("open", ("requested", "unconfirmed"))],
)
async def test_playing_gives_up_after_its_deadline_and_is_not_repeated(
    hass, fake_bridge, tv, monkeypatch, silent, answer
):
    """Before the command nothing was sent; after it nobody knows what became of it."""
    assert playback.DEADLINE == 45
    _, refs = await find(hass, fake_bridge)
    monkeypatch.setattr(playback, "DEADLINE", 0.2)
    fake_bridge.results[silent] = lambda _: None  # never answered
    found = await act(hass, "play_reference", ref=refs[1])
    assert (found["status"], found["code"], found["title"]) == (*answer, "Cats two")
    sent = len(opens(fake_bridge))
    assert sent == (silent == "open")
    again = await act(hass, "play_reference", ref=refs[1])
    assert (again["status"], again["code"], len(opens(fake_bridge))) == ("error", "used", sent)


async def test_the_deadline_also_ends_the_wait_for_evidence(hass, fake_bridge, tv, monkeypatch):
    _, refs = await find(hass, fake_bridge)
    monkeypatch.setattr(playback, "EVIDENCE_TIMEOUT", 60)
    monkeypatch.setattr(playback, "DEADLINE", 0.2)
    found = await act(hass, "play_reference", ref=refs[1])
    assert (found["status"], found["code"]) == ("requested", "unconfirmed")


async def test_playing_needs_matching_evidence(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge)
    await push(hass, fake_bridge, tv, apps=watching(VIDEOS[0]["video_id"]))
    found = await act(hass, "play_reference", ref=refs[1])
    assert (found["status"], found["code"]) == ("requested", None)


async def test_what_played_before_the_command_is_no_evidence(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge)
    await push(hass, fake_bridge, tv, apps=watching(SECOND))
    found = await act(hass, "play_reference", ref=refs[1])
    assert (found["status"], len(opens(fake_bridge))) == ("requested", 1)


@pytest.mark.parametrize(
    ("position", "later", "status"),
    [(100, 101, "requested"), (100, None, "requested"), (None, 0, "requested"), (100, 1, "playing")],
)
async def test_a_video_that_was_already_playing_must_start_again(
    hass, fake_bridge, tv, position, later, status
):
    def at(seconds):
        apps = watching(SECOND)
        apps[0]["media"]["position"] = seconds
        return apps

    async def opened(request):
        await fake_bridge.push(apps=at(later))
        return {}

    _, refs = await find(hass, fake_bridge)
    await push(hass, fake_bridge, tv, apps=at(position))
    fake_bridge.results["open"] = opened
    assert (await act(hass, "play_reference", ref=refs[1]))["status"] == status


async def test_the_last_snapshot_of_a_lost_connection_is_no_evidence(hass, fake_bridge, tv, monkeypatch):
    """The television says that it plays, then the connection drops before the wait begins."""
    _, refs = await find(hass, fake_bridge)
    seen = playback._Start.seen

    async def lost(start):
        await push(hass, fake_bridge, tv, apps=watching(SECOND))
        await fake_bridge.drop()
        await until(lambda: not tv.runtime_data.last_update_success)
        return await seen(start)

    monkeypatch.setattr(playback._Start, "seen", lost)
    assert (await act(hass, "play_reference", ref=refs[1]))["status"] == "requested"


async def test_unloading_ends_the_wait_for_evidence(hass, fake_bridge, entry, clock, monkeypatch):
    monkeypatch.setattr(lookup, "READ_PAUSE", 0)
    fake_bridge.state = media_tv()
    answers(fake_bridge)
    await setup(hass, entry)
    _, refs = await find(hass, fake_bridge)
    playing = hass.async_create_task(act(hass, "play_reference", ref=refs[1]))
    await until(lambda: opens(fake_bridge))
    await asyncio.sleep(0.05)
    async with asyncio.timeout(3):
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert (await playing)["status"] == "requested"


async def refused(hass, bridge, ref, code, user=None, **data):
    bridge.commands.clear()
    found = await act(hass, "play_reference", user, ref=ref, **data)
    assert (found["status"], found["code"], found["clarify"]) == ("error", code, True)
    assert bridge.commands == []


async def test_expired_reference(hass, fake_bridge, tv, clock):
    _, refs = await find(hass, fake_bridge)
    clock.now += TTL
    await refused(hass, fake_bridge, refs[0], "expired")


async def test_reused_reference(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge)
    await act(hass, "play_reference", ref=refs[0])
    assert len(opens(fake_bridge)) == 1
    await refused(hass, fake_bridge, refs[0], "used")


async def test_reference_from_another_tv(hass, fake_bridge, clock, setup_entry, second_bridge, second_entry):
    target = Target("stremio", "movie", "tt1160419", "Dune", "movie", {})
    _, (ref,) = store(hass).issue(second_entry.entry_id, None, [target])
    device = hass.states.async_entity_ids("media_player")[0]
    await refused(hass, fake_bridge, ref, "wrong_tv", entity_id=device)
    assert not opens(second_bridge)


async def test_reference_from_another_user(hass, hass_admin_user, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge)
    await refused(hass, fake_bridge, refs[0], "wrong_user", user=hass_admin_user.id)


async def test_an_unknown_or_superseded_reference(hass, fake_bridge, tv):
    await refused(hass, fake_bridge, "x" * 22, "unknown_reference")
    _, refs = await find(hass, fake_bridge)
    await find(hass, fake_bridge, "movie", "Dune")
    await refused(hass, fake_bridge, refs[0], "superseded")
    with pytest.raises(vol.Invalid):
        await act(hass, "play_reference", ref="the second one")


@pytest.mark.parametrize(
    "answer",
    [
        {"query": "cats", "results": VIDEOS[:1]},
        {"query": "dogs", "results": VIDEOS},
        Failure("unsupported"),
        Failure("not_ready"),
        Failure("invalid_response"),
    ],
)
async def test_stale_youtube_listing_is_refused_before_sending(hass, fake_bridge, tv, answer):
    _, refs = await find(hass, fake_bridge)
    fake_bridge.results["search_results"] = answer
    found = await act(hass, "play_reference", ref=refs[1])
    assert (found["status"], found["code"], found["clarify"]) == ("error", "stale", True)
    assert opens(fake_bridge) == []


async def test_an_application_that_no_longer_takes_it_gets_nothing(hass, fake_bridge, tv):
    for changes, code in (({"installed": False}, "app_not_installed"), ({}, "unsupported")):
        _, refs = await find(hass, fake_bridge, "movie", "Dune")
        await push(hass, fake_bridge, tv, apps=[app("stremio", **changes)])
        found = await act(hass, "play_reference", ref=refs[0])
        assert (found["status"], found["code"]) == ("unavailable", code)
        assert opens(fake_bridge) == []
        await push(hass, fake_bridge, tv, apps=media_tv()["apps"])


async def test_stremio_movie_ends_at_selection_required(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge, "movie", "Dune")
    playing = dune()  # even with this very film playing: the television shows its page now
    await push(hass, fake_bridge, tv, apps=[playing])
    found = await act(hass, "play_reference", ref=refs[0])
    assert (found["status"], found["title"], found["kind"]) == ("selection_required", "Dune", "movie")
    assert opens(fake_bridge) == [
        {
            "command": "open",
            "app": "stremio",
            "content_type": "movie",
            "content_id": "tt1160419",
            "resume": False,
        }
    ]


async def test_stremio_resume_reports_stream_selection_as_selection_required(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge, "movie", "Dune")
    fake_bridge.results["open"] = {"delivery": "stream_selection"}
    found = await act(hass, "play_reference", ref=refs[0], resume=True)
    assert found["status"] == "selection_required"
    assert opens(fake_bridge)[0]["resume"] is True


async def test_stremio_resume_is_playing_only_with_evidence(hass, fake_bridge, tv):
    fake_bridge.results["open"] = {"delivery": "playing_requested"}
    _, refs = await find(hass, fake_bridge, "movie", "Dune")
    assert (await act(hass, "play_reference", ref=refs[0], resume=True))["status"] == "requested"
    _, refs = await find(hass, fake_bridge, "episode", "Dune", season=1, episode=2)
    episode = dune(type="series", content_id="tt0142032", video_id="tt0142032:1:2")

    async def resumed(request):
        await fake_bridge.push(apps=[episode])
        return {"delivery": "playing_requested"}

    fake_bridge.results["open"] = resumed
    assert (await act(hass, "play_reference", ref=refs[0], resume=True))["status"] == "playing"
    sent = opens(fake_bridge)[0]
    assert sent["content_id"] == {"series_id": "tt0142032", "video_id": "tt0142032:1:2"}


async def test_nothing_to_resume_is_an_error_and_opens_nothing_else(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge, "movie", "Dune")
    fake_bridge.results["open"] = Failure("resume_unavailable")
    found = await act(hass, "play_reference", ref=refs[0], resume=True)
    assert (found["status"], found["code"]) == ("error", "resume_unavailable")
    assert len(opens(fake_bridge)) == 1


async def test_series_opens_details(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge, "series", "Dune")
    found = await act(hass, "play_reference", ref=refs[1])
    assert (found["status"], found["kind"]) == ("details_opened", "series")


async def test_transport_failure_after_sending_is_requested_not_retried(hass, fake_bridge, tv, monkeypatch):
    _, refs = await find(hass, fake_bridge)
    fake_bridge.results["open"] = lambda _: None  # never answered
    with monkeypatch.context() as patched:
        patched.setattr(client, "COMMAND_TIMEOUT", 0.2)
        found = await act(hass, "play_reference", ref=refs[1])
    assert (found["status"], found["code"]) == ("requested", "unconfirmed")
    assert len(opens(fake_bridge)) == 1
    # The bridge gave up waiting for the application: it may have done it all the same.
    answers(fake_bridge)
    _, refs = await find(hass, fake_bridge)
    fake_bridge.results["open"] = Failure("command_timeout")
    found = await act(hass, "play_reference", ref=refs[1])
    assert (found["status"], found["code"]) == ("requested", "unconfirmed")
    assert len(opens(fake_bridge)) == 1


async def test_a_lost_connection_before_sending_is_not_called_requested(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge, "movie", "Dune")
    found = store(hass)
    await tv.runtime_data.client.ws.close()
    answer = await playback.play(hass, tv.runtime_data, None, refs[0])
    assert (answer["status"], answer["code"]) == ("unavailable", "tv_offline")
    assert found.redeem(refs[0], tv.entry_id, None).title == "Dune"  # nothing was used up


async def test_results_card_matches_the_spoken_order(hass, fake_bridge, tv, clock):
    found, refs = await find(hass, fake_bridge, "movie", "Dune")
    clock.now += 100
    shown = await act(hass, "show_card", builtin="media_results", result_set=found["result_set"])
    assert (shown["status"], shown["items"]) == ("shown", 3)
    sent = fake_bridge.commands[-1]
    assert sent["presentation"] == "interactive"
    card = sent["content"]
    assert [i["label"] for i in card["items"]] == [
        f"{row['position']}. {row['title']}" for row in found["results"]
    ]
    assert [i["ref"] for i in card["items"]] == refs
    assert [i["detail"] for i in card["items"]] == ["Film", "Series", "Film"]
    assert card["expires"] == 200


async def test_results_card_keeps_the_numbers_after_one_was_played(hass, fake_bridge, tv):
    found, refs = await find(hass, fake_bridge)
    await act(hass, "play_reference", ref=refs[0])
    await act(hass, "show_card", builtin="media_results", result_set=found["result_set"])
    (item,) = fake_bridge.commands[-1]["content"]["items"]
    assert item == {"label": "2. Cats two", "detail": "Other channel - YouTube", "ref": refs[1]}


async def test_results_card_names_the_episode(hass, fake_bridge, tv):
    found, _ = await find(hass, fake_bridge, "episode", "Dune", season=1, episode=2)
    await act(hass, "show_card", builtin="media_results", result_set=found["result_set"])
    assert fake_bridge.commands[-1]["content"]["items"][0]["detail"] == "S1 E2 - Episode"


async def test_results_card_of_a_retired_set_is_refused(hass, fake_bridge, tv, clock):
    older, _ = await find(hass, fake_bridge)
    newer, _ = await find(hass, fake_bridge)

    async def code(result_set):
        found = await act(hass, "show_card", builtin="media_results", result_set=result_set)
        assert (found["status"], fake_bridge.commands) == ("error", [])
        return found["code"]

    assert await code(older["result_set"]) == "unknown_reference"
    clock.now += TTL - 4  # less than the shortest life a card can have
    assert await code(newer["result_set"]) == "unknown_reference"
    for data in ({"builtin": "media_results"}, {"builtin": "now_playing", "result_set": "x" * 22}):
        with pytest.raises(vol.Invalid):
            await act(hass, "show_card", **data)


def closed(bridge):
    """The overlays the bridge was told to dismiss."""
    return [c for c in bridge.commands if c["command"] == "glance_dismiss"]


CLOSED = [{"command": "glance_dismiss", "overlay_id": "o-1"}]


async def card(hass, bridge, found, user=None, **data):
    """The results card of a lookup, on the television."""
    bridge.results["glance_dismiss"] = {}
    data = {"builtin": "media_results", "result_set": found["result_set"], **data}
    assert (await act(hass, "show_card", user, **data))["status"] == "shown"
    bridge.commands.clear()


async def done(hass):
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize("key", [{}, {"key": "films"}])
@pytest.mark.parametrize(
    ("kind", "status"), [("youtube", "requested"), ("series", "details_opened"), ("movie", "requested")]
)
async def test_a_choice_by_voice_closes_the_results_card(hass, fake_bridge, tv, kind, status, key):
    """It would lie over what was opened and keep the remote."""
    fake_bridge.results["open"] = {"delivery": "started"}
    found, refs = await find(hass, fake_bridge, kind, "cats" if kind == "youtube" else "Dune")
    await card(hass, fake_bridge, found, **key)
    if kind == "series":  # the film of the same name comes first
        refs = refs[1::-1]
    assert (await act(hass, "play_reference", ref=refs[0], resume=kind == "movie"))["status"] == status
    await done(hass)
    assert closed(fake_bridge) == CLOSED
    assert [c["command"] for c in fake_bridge.commands][-2:] == ["open", "glance_dismiss"]
    await act(hass, "play_reference", ref=refs[1], resume=kind == "movie")  # the others still work
    await done(hass)
    assert len(opens(fake_bridge)) == 2 and closed(fake_bridge) == CLOSED


@pytest.mark.parametrize(("resume", "delivery"), [(False, "detail"), (True, "stream_selection")])
async def test_a_film_whose_stream_has_to_be_chosen_closes_the_card(hass, fake_bridge, tv, resume, delivery):
    """Its page is open, and the person goes on there with the remote."""
    found, refs = await find(hass, fake_bridge, "movie", "Dune")
    await card(hass, fake_bridge, found)
    fake_bridge.results["open"] = {"delivery": delivery}
    assert (await act(hass, "play_reference", ref=refs[0], resume=resume))["status"] == "selection_required"
    await done(hass)
    assert closed(fake_bridge) == CLOSED


async def test_the_card_is_closed_before_the_start_is_seen(hass, fake_bridge, tv, monkeypatch):
    """An application may start only once it has the remote."""
    monkeypatch.setattr(playback, "EVIDENCE_TIMEOUT", 5)
    found, refs = await find(hass, fake_bridge)
    await card(hass, fake_bridge, found)

    async def dismissed(_):
        await fake_bridge.push(apps=watching(SECOND))
        return {}

    fake_bridge.results["glance_dismiss"] = dismissed
    assert (await act(hass, "play_reference", ref=refs[1]))["status"] == "playing"
    assert closed(fake_bridge) == CLOSED


async def test_an_unconfirmed_start_closes_the_card(hass, fake_bridge, tv):
    found, refs = await find(hass, fake_bridge)
    await card(hass, fake_bridge, found)
    fake_bridge.results["open"] = Failure("command_timeout")
    answer = await act(hass, "play_reference", ref=refs[0])
    assert (answer["status"], answer["code"]) == ("requested", "unconfirmed")
    await done(hass)
    assert closed(fake_bridge) == CLOSED


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (Failure("unavailable"), "unavailable"),
        (Failure("invalid_request"), "error"),
    ],
)
async def test_a_choice_that_starts_nothing_leaves_the_card(hass, fake_bridge, tv, failure, status):
    found, refs = await find(hass, fake_bridge, "movie", "Dune")
    await card(hass, fake_bridge, found)
    fake_bridge.results["open"] = failure
    assert (await act(hass, "play_reference", ref=refs[0]))["status"] == status
    assert (await act(hass, "play_reference", ref=refs[0]))["code"] == "used"
    assert (await act(hass, "play_reference", ref="x" * 22))["code"] == "unknown_reference"
    await done(hass)
    assert closed(fake_bridge) == []


async def test_a_newer_lookup_closes_the_card_of_the_older_one(hass, fake_bridge, tv):
    """Nothing on it could be chosen any more."""
    found, _ = await find(hass, fake_bridge, "movie", "Dune")
    await card(hass, fake_bridge, found)
    newer, _ = await find(hass, fake_bridge, "movie", "nothing like it")
    await done(hass)
    assert (newer["status"], closed(fake_bridge)) == ("no_match", [])  # the older results still work
    newer = await act(hass, "lookup_media", kind="series", query="Dune")
    await done(hass)
    assert newer["selectable"] and closed(fake_bridge) == CLOSED
    # The new card is only closed for its own results.
    await card(hass, fake_bridge, newer)
    await done(hass)
    assert closed(fake_bridge) == []


async def test_the_dismiss_goes_out_before_the_new_card(hass, fake_bridge, tv):
    """A card shown in the place of another has its id, so a late dismiss would close the new one."""
    found, _ = await find(hass, fake_bridge, "movie", "Dune")
    await card(hass, fake_bridge, found)
    newer = await act(hass, "lookup_media", kind="series", query="Dune")
    await act(hass, "show_card", builtin="media_results", result_set=newer["result_set"])
    await done(hass)
    overlays = [c["command"] for c in fake_bridge.commands if c["command"].startswith("glance_")]
    assert overlays == ["glance_dismiss", "glance_show"]


async def test_a_search_opened_on_the_television_closes_the_card(hass, fake_bridge, tv):
    found, _ = await find(hass, fake_bridge, "movie", "Dune")
    await card(hass, fake_bridge, found)
    fake_bridge.results["search_results"] = Failure("unsupported")
    answer = await act(hass, "lookup_media", kind="youtube", query="cats")
    await done(hass)
    assert (answer["status"], closed(fake_bridge)) == ("search_opened", CLOSED)


async def test_the_card_of_another_user_stays(hass, hass_admin_user, fake_bridge, tv):
    found, _ = await find(hass, fake_bridge)
    await card(hass, fake_bridge, found)
    other = await act(hass, "lookup_media", hass_admin_user.id, kind="youtube", query="cats")
    await act(hass, "play_reference", hass_admin_user.id, ref=other["results"][0]["ref"])
    await done(hass)
    assert closed(fake_bridge) == []


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("show_card", {"card": {"layout": "text", "title": "T", "items": [{"text": "x"}]}}),
        ("show_overlay", {"image_url": "https://example.com/a.jpg", "key": "couchloom"}),
    ],
)
async def test_what_took_the_place_of_the_card_is_not_closed(hass, fake_bridge, tv, action, data):
    """Glance gives an overlay that replaces one with its key the same id."""
    found, refs = await find(hass, fake_bridge)
    await card(hass, fake_bridge, found)
    await act(hass, action, **data)
    await act(hass, "play_reference", ref=refs[0])
    await done(hass)
    assert closed(fake_bridge) == []


@pytest.mark.parametrize(
    ("failure", "expected"), [(Failure("locked"), CLOSED), (Failure("command_timeout"), [])]
)
async def test_a_refused_overlay_took_no_place(hass, fake_bridge, tv, failure, expected):
    """Without an answer it may have, and then what is there is not touched."""
    found, refs = await find(hass, fake_bridge)
    await card(hass, fake_bridge, found)
    fake_bridge.results["glance_show"] = failure
    await act(hass, "show_card", builtin="audio_diagnostics")
    await act(hass, "play_reference", ref=refs[0])
    await done(hass)
    assert closed(fake_bridge) == expected


@pytest.mark.parametrize("failure", [Failure("not_found"), Failure("unavailable"), None])
async def test_a_card_that_cannot_be_closed_changes_no_answer(hass, fake_bridge, tv, failure, caplog):
    found, refs = await find(hass, fake_bridge)
    await card(hass, fake_bridge, found)
    fake_bridge.results["glance_dismiss"] = failure or (lambda _: None)  # never answered
    async with asyncio.timeout(5):
        assert (await act(hass, "play_reference", ref=refs[0]))["status"] == "requested"
    await until(lambda: closed(fake_bridge))
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING and DOMAIN in r.name]


async def test_a_card_of_ones_own_with_references_is_closed_too(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge)
    own = {"layout": "text", "title": "T", "items": [{"text": "x"}], "expires": 60}
    fake_bridge.results["glance_dismiss"] = {}
    await act(hass, "show_card", card={**own, "actions": [{"label": "Play", "ref": refs[0]}]})
    await act(hass, "play_reference", ref=refs[1])
    await done(hass)
    assert closed(fake_bridge) == CLOSED


async def test_a_choice_with_the_remote_dismisses_nothing(hass, fake_bridge, tv):
    """Glance closes the card itself."""
    found, refs = await find(hass, fake_bridge)
    await card(hass, fake_bridge, found)
    await select(fake_bridge, refs[1])
    await until(lambda: opens(fake_bridge))
    await settle(hass, fake_bridge, tv)
    assert [c["content_id"] for c in opens(fake_bridge)] == [SECOND]
    await act(hass, "play_reference", ref=refs[0])
    await done(hass)
    assert closed(fake_bridge) == []


async def until(condition):
    for _ in range(300):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen within three seconds")


async def select(bridge, ref, request_id="r-1", **arguments):
    """What the bridge sends to every client when somebody chooses a result with the remote."""
    data = {
        "request_id": request_id,
        "command": "select",
        "arguments": {"overlay_id": "o-1", "ref": ref, **arguments},
    }
    await bridge.send_text(json.dumps({"type": "event", "event": "glance_request", "data": data}))


async def settle(hass, bridge, entry):
    """Wait until everything the bridge sent before now has been taken in and acted on."""
    await push(hass, bridge, entry, name=bridge.state["name"])
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_remote_selection_redeems_for_this_tv(hass, hass_admin_user, fake_bridge, tv):
    events = async_capture_events(hass, f"{DOMAIN}_event")
    found = await act(hass, "lookup_media", hass_admin_user.id, kind="youtube", query="cats")
    fake_bridge.commands.clear()
    await select(fake_bridge, found["results"][1]["ref"])  # nobody's user, but this television
    await until(lambda: opens(fake_bridge))
    await settle(hass, fake_bridge, tv)
    assert [c["content_id"] for c in opens(fake_bridge)] == [SECOND]
    assert events == []


async def test_a_replayed_selection_plays_at_most_once(hass, fake_bridge, tv, caplog):
    _, refs = await find(hass, fake_bridge)
    for request_id in ("r-1", "r-1", "r-2"):  # the same request again, then the same reference
        await select(fake_bridge, refs[1], request_id)
    await select(fake_bridge, refs[0], "r-1")  # another reference under a request id already seen
    await settle(hass, fake_bridge, tv)
    assert [c["content_id"] for c in opens(fake_bridge)] == [SECOND]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING and DOMAIN in r.name]


async def test_remote_selection_from_another_tv_is_ignored_and_logged_without_the_ref(
    hass, fake_bridge, tv, second_bridge, caplog
):
    caplog.set_level(logging.DEBUG)
    _, refs = await find(hass, fake_bridge)
    other = MockConfigEntry(
        domain=DOMAIN, unique_id=SECOND_DEVICE_ID, data={"url": second_bridge.url, "token": TOKEN}
    )
    other.add_to_hass(hass)
    await setup(hass, other)
    await select(second_bridge, refs[1])
    await settle(hass, second_bridge, other)
    assert not opens(second_bridge) and not opens(fake_bridge)
    assert "wrong_tv" in caplog.text
    assert not [r for r in caplog.records if r.name != "homeassistant.core" and refs[1] in r.getMessage()]
    # It was not used up: the right television still plays it.
    await select(fake_bridge, refs[1])
    await until(lambda: opens(fake_bridge))
    await settle(hass, fake_bridge, tv)
    await unload(hass, other)


async def test_remote_selection_of_a_used_ref_sends_nothing(hass, fake_bridge, tv):
    _, refs = await find(hass, fake_bridge)
    await act(hass, "play_reference", ref=refs[1])
    fake_bridge.commands.clear()
    await select(fake_bridge, refs[1])
    await settle(hass, fake_bridge, tv)
    assert fake_bridge.commands == []


async def test_unknown_expired_and_malformed_selections_are_refused_quietly(
    hass, fake_bridge, tv, clock, caplog
):
    _, refs = await find(hass, fake_bridge)
    clock.now += TTL
    await select(fake_bridge, refs[0], "r-1")
    await select(fake_bridge, "x" * 22, "r-2")
    for number, ref in enumerate((None, 5, ["x"], {"a": 1}, "short", "x" * 23)):
        await select(fake_bridge, ref, f"bad-{number}")
    for request_id in (None, "", "x" * 129, ["r"]):
        await select(fake_bridge, refs[0], request_id)
    broken = {"request_id": "r-9", "command": "select", "arguments": "nonsense"}
    await fake_bridge.send_text(json.dumps({"type": "event", "event": "glance_request", "data": broken}))
    await settle(hass, fake_bridge, tv)
    assert fake_bridge.commands == []
    assert fake_bridge.connections == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING and DOMAIN in r.name]


async def test_a_flood_of_selections_does_not_grow(hass, fake_bridge, tv):
    for number in range(coordinator.SEEN + 20):
        tv.runtime_data._event(
            {
                "event": "glance_request",
                "data": {"request_id": f"r-{number}", "command": "select", "arguments": {"ref": "x" * 22}},
            }
        )
    assert len(tv.runtime_data.selections) == coordinator.SEEN
    await settle(hass, fake_bridge, tv)
    assert fake_bridge.commands == []


async def test_references_reach_no_log_diagnostics_or_state(hass, fake_bridge, tv, caplog):
    caplog.set_level(logging.DEBUG)
    found, refs = await find(hass, fake_bridge)
    await act(hass, "show_card", builtin="media_results", result_set=found["result_set"])
    await act(hass, "play_reference", ref=refs[0])
    await act(hass, "play_reference", ref=refs[0])
    await select(fake_bridge, refs[1])
    await select(fake_bridge, refs[1], "r-2")
    await until(lambda: len(opens(fake_bridge)) == 2)
    await settle(hass, fake_bridge, tv)
    # Home Assistant's core logs every action it runs when debug logging is on; that is not ours.
    ours = [r.getMessage() for r in caplog.records if r.name != "homeassistant.core"]
    states = [json.dumps(state.as_dict(), default=str) for state in hass.states.async_all()]
    diagnostics = json.dumps(await async_get_config_entry_diagnostics(hass, tv), default=str)
    for secret in (*refs, found["result_set"]):
        assert not [text for text in (*ours, *states, diagnostics) if secret in text]


async def test_result_scripts_play_and_show_what_was_found(hass, hass_admin_user, fake_bridge, tv):
    names = ("couchloom_find_media", "couchloom_play_result", "couchloom_show_results")
    api = await assist_api(hass, hass_admin_user, *names)
    found = await call(api, "couchloom_find_media", kind="movie", query="Dune")
    shown = await call(api, "couchloom_show_results", result_set=found["result_set"])
    assert (shown["status"], shown["items"]) == ("shown", 3)
    played = await call(api, "couchloom_play_result", ref=found["results"][1]["ref"])
    assert (played["status"], played["title"]) == ("details_opened", "Dune")
    # Home Assistant writes the traces of a script to disk; these would hold references.
    assert all(SCRIPTS[name]["trace"] == {"stored_traces": 0} for name in names)
