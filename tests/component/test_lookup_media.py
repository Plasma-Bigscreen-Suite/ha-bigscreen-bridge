"""The `lookup_media` action: results with references, and nothing played."""

import re

import pytest
import voluptuous as vol

from custom_components.bigscreen_bridge import lookup
from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.references import store

from ..fake_bridge import Failure
from ..snapshots import DUNES, VIDEOS, library, media_tv
from . import setup, unload
from .test_assist_tools import assist_api, call

SEARCH = {"command": "open", "app": "vacuumtube", "content_type": "search", "content_id": "cats"}
READ = {"command": "search_results", "app": "vacuumtube"}


@pytest.fixture
async def tv(hass, fake_bridge, entry, monkeypatch):
    monkeypatch.setattr(lookup, "READ_PAUSE", 0)
    fake_bridge.state = media_tv()
    fake_bridge.results["browse"] = library(*DUNES)
    fake_bridge.results["open"] = {"delivery": "search_opened"}
    fake_bridge.results["search_results"] = {"app": "vacuumtube", "query": "cats", "results": VIDEOS}
    await setup(hass, entry)
    fake_bridge.commands.clear()
    yield entry
    await unload(hass, entry)


async def find(hass, **data):
    return await hass.services.async_call(DOMAIN, "lookup_media", data, blocking=True, return_response=True)


def played(fake_bridge):
    return [
        c
        for c in fake_bridge.commands
        if c["command"] in ("play", "focus") or (c["command"] == "open" and c["content_type"] != "search")
    ]


async def test_stremio_movie_lookup_returns_refs_in_library_order(hass, fake_bridge, tv):
    found = await find(hass, kind="movie", query="dune part")
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", found.pop("result_set"))
    (row,) = found.pop("results")
    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", row.pop("ref"))
    assert found == {"status": "selection_required", "code": None, "selectable": True, "expires_in": 300}
    assert row == {
        "position": 1,
        "title": "Dune: Part Two",
        "year": None,
        "artist": None,
        "channel": None,
        "season": None,
        "episode": None,
        "kind": "movie",
    }
    found = await find(hass, kind="movie", query="Dune", limit=8)
    assert [(r["position"], r["title"]) for r in found["results"]] == [
        (1, "Dune"),
        (2, "Dune"),
        (3, "Dune: Part Two"),
    ]
    targets = [target for _, target in store(hass).listing(found["result_set"], tv.entry_id)]
    assert [target.content_id for target in targets] == ["tt1160419", "tt0142032", "tt15239678"]


async def test_two_dunes_are_both_returned_with_their_kind(hass, tv):
    found = await find(hass, kind="movie", query="Dune", limit=2)
    assert found["status"] == "selection_required"
    assert [(r["title"], r["kind"], r["year"]) for r in found["results"]] == [
        ("Dune", "movie", None),
        ("Dune", "series", None),
    ]


async def test_title_not_in_the_library_is_no_match(hass, fake_bridge, tv):
    found = await find(hass, kind="movie", query="Arrival")
    assert (found["status"], found["selectable"], found["result_set"], found["results"]) == (
        "no_match",
        False,
        None,
        [],
    )
    assert [c["command"] for c in fake_bridge.commands] == ["browse"]


async def test_at_most_four_pages_are_read(hass, fake_bridge, tv):
    titles = [(f"Film {i}", f"tt{i:07}", "movie") for i in range(260)]
    fake_bridge.results["browse"] = library(*titles)
    assert (await find(hass, kind="movie", query="Film 199"))["results"][0]["title"] == "Film 199"
    assert [c["offset"] for c in fake_bridge.commands] == [0, 50, 100, 150]
    assert {(c["app"], c["limit"]) for c in fake_bridge.commands} == {("stremio", 50)}
    assert (await find(hass, kind="movie", query="Film 200"))["status"] == "no_match"


async def refresh(entry, fake_bridge, state):
    fake_bridge.state = state
    await entry.runtime_data.async_refresh()
    fake_bridge.commands.clear()


async def test_stremio_without_browse_is_unavailable(hass, fake_bridge, tv):
    state = media_tv()
    state["apps"][1]["browse"] = False
    await refresh(tv, fake_bridge, state)
    found = await find(hass, kind="series", query="Dune")
    assert (found["status"], found["code"]) == ("unavailable", "no_library")
    state["apps"][1]["installed"] = False
    await refresh(tv, fake_bridge, state)
    assert (await find(hass, kind="episode", query="Dune", season=1, episode=1))[
        "code"
    ] == "app_not_installed"
    assert fake_bridge.commands == []


@pytest.mark.parametrize(
    ("answer", "status", "code"),
    [
        (Failure("not_ready"), "unavailable", "not_ready"),
        (Failure("invalid_response"), "error", "invalid_response"),
        ({"items": "nonsense"}, "error", "invalid_response"),
        ({"items": [{"id": 1}, "x"], "next_offset": "2"}, "error", "invalid_response"),
        ({"items": [], "next_offset": "2"}, "error", "invalid_response"),
    ],
)
async def test_a_failed_library_read_carries_its_code(hass, fake_bridge, tv, answer, status, code):
    fake_bridge.results["browse"] = answer
    found = await find(hass, kind="movie", query="Dune")
    assert (found["status"], found["code"], found["results"]) == (status, code, [])


async def test_episode_needs_one_series_and_an_imdb_id(hass, fake_bridge, tv):
    found = await find(hass, kind="episode", query="Dune", season=1, episode=2)
    (row,) = found["results"]  # the film of the same name is not a series
    assert (row["title"], row["season"], row["episode"], row["kind"]) == ("Dune", 1, 2, "episode")
    ((_, target),) = store(hass).listing(found["result_set"], tv.entry_id)
    assert target.content_id == {"series_id": "tt0142032", "video_id": "tt0142032:1:2"}
    fake_bridge.results["browse"] = library(
        ("The Office", "tt0386676", "series"), ("The Office", "tt0290978", "series")
    )
    found = await find(hass, kind="episode", query="The Office", season=1, episode=2)
    assert [(r["kind"], r["season"]) for r in found["results"]] == [("series", None)] * 2
    assert found["status"] == "selection_required"
    found = await find(hass, kind="episode", query="Severance", season=1, episode=2)
    assert found["status"] == "no_match"


@pytest.mark.parametrize(
    ("titles", "query"),
    [
        ([("The Office", "tt0386676", "series"), ("The Office", "tt0290978", "series")], "The Office"),
        ([("Dune: One", "tt0386676", "series"), ("Dune: Two", "tt0290978", "series")], "Dune"),
    ],
)
async def test_a_limit_does_not_make_a_series_the_only_one(hass, fake_bridge, tv, titles, query):
    fake_bridge.results["browse"] = library(*titles)
    found = await find(hass, kind="episode", query=query, season=1, episode=2, limit=1)
    assert [(r["title"], r["kind"], r["episode"]) for r in found["results"]] == [
        (titles[0][0], "series", None)
    ]


async def test_one_series_in_a_library_read_in_part_is_not_called_the_only_one(hass, fake_bridge, tv):
    """Another series of that name could be beyond what was read, so the person is asked."""
    titles = [("Dune", "tt0142032", "series")] + [(f"Film {i}", f"tt{i:07}", "movie") for i in range(200)]
    for read, kind in ((titles[:200], "episode"), (titles, "series")):
        fake_bridge.results["browse"] = library(*read)
        found = await find(hass, kind="episode", query="Dune", season=1, episode=2)
        assert found["status"] == "selection_required"
        assert [(r["title"], r["kind"]) for r in found["results"]] == [("Dune", kind)]


@pytest.mark.parametrize("kind", ["movie", "series"])
async def test_a_lookup_gives_up_after_its_deadline(hass, fake_bridge, tv, monkeypatch, kind):
    assert lookup.DEADLINE == 45
    monkeypatch.setattr(lookup, "DEADLINE", 0.2)
    fake_bridge.results["browse"] = lambda _: None  # never answered
    found = await find(hass, kind=kind, query="Dune")
    assert (found["status"], found["code"], found["results"]) == ("error", "lookup_timeout", [])


async def test_a_search_that_opened_is_still_said_to_be_open_at_the_deadline(
    hass, fake_bridge, tv, monkeypatch
):
    assert lookup.DEADLINE == 45
    monkeypatch.setattr(lookup, "DEADLINE", 0.2)
    fake_bridge.results["search_results"] = lambda _: None
    found = await find(hass, kind="youtube", query="cats")
    assert (found["status"], found["code"]) == ("search_opened", "lookup_timeout")
    fake_bridge.results["open"] = lambda _: None  # nobody knows whether it opened
    found = await find(hass, kind="youtube", query="cats")
    assert (found["status"], found["code"]) == ("error", "lookup_timeout")


async def test_searches_without_a_letter_do_not_match_each_other(hass, fake_bridge, tv):
    fake_bridge.results["search_results"] = results(VIDEOS, "\U0001f600")
    found = await find(hass, kind="youtube", query="?!")
    assert (found["code"], found["results"]) == ("results_empty", [])


async def test_episode_of_a_non_imdb_series_is_no_match(hass, fake_bridge, tv):
    fake_bridge.results["browse"] = library(("Dune", "kitsu:42", "series"))
    found = await find(hass, kind="episode", query="Dune", season=1, episode=2)
    assert (found["status"], found["results"]) == ("no_match", [])


async def test_youtube_lookup_opens_search_only(hass, fake_bridge, tv):
    await find(hass, kind="youtube", query="cats")
    assert fake_bridge.commands == [SEARCH, READ]


async def test_youtube_results_get_refs_in_listed_order(hass, tv):
    found = await find(hass, kind="youtube", query="Cats", limit=8)
    assert (found["status"], found["selectable"]) == ("selection_required", True)
    assert [(r["position"], r["title"], r["channel"], r["kind"]) for r in found["results"]] == [
        (1, "Cats one", "Cat channel", "youtube"),
        (2, "Cats two", "Other channel", "youtube"),
    ]
    listed = store(hass).listing(found["result_set"], tv.entry_id)
    assert [ref for ref, _ in listed] == [r["ref"] for r in found["results"]]
    assert [t.content_id for _, t in listed] == ["M7lc1UVf-VE", "dQw4w9WgXcQ"]
    assert len((await find(hass, kind="youtube", query="cats", limit=1))["results"]) == 1


def results(rows, query="cats"):
    return {"app": "vacuumtube", "query": query, "results": rows}


@pytest.mark.parametrize(
    ("answer", "code", "reads"),
    [
        (Failure("unsupported"), "results_unsupported", 3),
        (Failure("not_ready"), "results_not_ready", 3),
        (Failure("invalid_response"), "results_invalid", 1),
        (results([]), "results_empty", 3),
        ("nonsense", "results_invalid", 1),
        (results("nonsense"), "results_invalid", 1),
        (results(["nonsense"]), "results_invalid", 1),
    ],
)
async def test_youtube_without_selectable_results_says_why(hass, fake_bridge, tv, answer, code, reads):
    fake_bridge.results["search_results"] = answer
    found = await find(hass, kind="youtube", query="cats")
    assert (found["status"], found["code"], found["selectable"]) == ("search_opened", code, False)
    assert (found["results"], found["result_set"]) == ([], None)
    assert fake_bridge.commands == [SEARCH] + [READ] * reads


async def test_youtube_results_that_arrive_late_are_used(hass, fake_bridge, tv):
    answers = iter([Failure("unsupported"), results(VIDEOS, "dogs"), results(VIDEOS)])
    fake_bridge.results["search_results"] = lambda _: next(answers)
    assert len((await find(hass, kind="youtube", query="cats"))["results"]) == 2


async def test_youtube_results_for_another_query_are_not_used(hass, fake_bridge, tv):
    fake_bridge.results["search_results"] = results(VIDEOS, "dogs")
    found = await find(hass, kind="youtube", query="cats")
    assert (found["code"], found["results"]) == ("results_empty", [])


async def test_bad_video_id_drops_the_whole_list(hass, fake_bridge, tv):
    bad = {"video_id": "https://evil", "title": "Cats", "channel": "x"}
    fake_bridge.results["search_results"] = results([VIDEOS[0], bad])
    found = await find(hass, kind="youtube", query="cats")
    assert (found["code"], found["results"]) == ("results_invalid", [])


async def test_a_search_that_did_not_open_is_not_reported_as_opened(hass, fake_bridge, tv):
    fake_bridge.results["open"] = Failure("readiness_timeout")
    found = await find(hass, kind="youtube", query="cats")
    assert (found["status"], found["code"]) == ("error", "readiness_timeout")
    assert fake_bridge.commands == [SEARCH]


async def test_lookup_never_plays(hass, fake_bridge, tv):
    await find(hass, kind="movie", query="Dune")
    await find(hass, kind="series", query="Dune")
    await find(hass, kind="episode", query="Dune", season=1, episode=1)
    await find(hass, kind="youtube", query="cats")
    assert played(fake_bridge) == []


async def test_vacuumtube_not_installed_is_unavailable(hass, fake_bridge, tv):
    await refresh(tv, fake_bridge, media_tv(installed=False))
    found = await find(hass, kind="youtube", query="cats")
    assert (found["status"], found["code"]) == ("unavailable", "app_not_installed")
    await refresh(tv, fake_bridge, media_tv(content_types=[]))
    assert (await find(hass, kind="youtube", query="cats"))["code"] == "unsupported"
    assert fake_bridge.commands == []


@pytest.mark.parametrize(
    "data",
    [
        {"kind": "movie"},
        {"query": "Dune"},
        {"kind": "movie", "query": ""},
        {"kind": "movie", "query": "x" * 201},
        {"kind": "movie", "query": "two\nlines"},
        {"kind": "movie", "query": "Dune", "limit": 9},
        {"kind": "movie", "query": "Dune", "limit": 0},
        {"kind": "movie", "query": "Dune", "season": 1},
        {"kind": "episode", "query": "Dune", "season": 1},
        {"kind": "episode", "query": "Dune", "season": 0, "episode": 1},
        {"kind": "url", "query": "https://example.com"},
    ],
)
async def test_malformed_lookups_are_refused(hass, fake_bridge, tv, data):
    with pytest.raises(vol.Invalid):
        await find(hass, **data)
    assert fake_bridge.commands == []


async def test_titles_from_the_library_are_cleaned(hass, fake_bridge, tv):
    fake_bridge.results["browse"] = library(("Dune\x00 " + "x" * 300, "tt1160419", "movie"))
    title = (await find(hass, kind="movie", query="dune"))["results"][0]["title"]
    assert title == ("Dune " + "x" * 300)[:200]


async def test_find_script_returns_references(hass, hass_admin_user, fake_bridge, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_find_media")
    found = await call(api, "couchloom_find_media", kind="movie", query="Dune")
    refs = [row["ref"] for row in found["results"]]
    assert len(refs) == 3
    # Bound to the user who asked: the same store refuses anybody else.
    kept = store(hass).redeem(refs[0], tv.entry_id, hass_admin_user.id)
    assert kept.title == "Dune"
    found = await call(api, "couchloom_find_media", kind="episode", query="Dune", season=2, episode=3)
    assert found["results"][0]["episode"] == 3
