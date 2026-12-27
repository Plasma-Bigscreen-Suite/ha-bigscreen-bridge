"""Cards as Glance takes them: the schema, the byte limit, and the cards built here."""

import json
from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant.util import dt as dt_util

from custom_components.bigscreen_bridge.cards import (
    CARD,
    LIMIT,
    Refused,
    audio_card,
    encode,
    now_playing_card,
    pages,
    supported,
)
from custom_components.bigscreen_bridge.context import build_context

from ..snapshots import CARD_LAYOUTS, INTERRUPTION, app, cards_state, dune, minimal_card, playing, snapshot

REF = "a" * 22
IMAGE = "https://example.com/poster.jpg"


def rows(card):
    return {item["label"]: item["value"] for item in card["items"]}


@pytest.mark.parametrize("layout", CARD_LAYOUTS)
def test_schema_accepts_every_layout(layout):
    card = minimal_card(layout)
    assert CARD(card) == card
    assert encode(CARD(card)) == {"type": "card", "schema": 1, **card}


def test_schema_accepts_everything_optional():
    listed = {
        **minimal_card("list"),
        "schema": 1,
        "summary": "s",
        "state": "ready",
        "page_size": 8,
        "expires": 3600,
        "items": [{"label": "l", "detail": "d", "ref": REF}],
        "actions": [{"label": "Play", "ref": REF}],
    }
    assert CARD(listed) == listed
    grid = {
        **minimal_card("poster_grid"),
        "items": [{"label": "l", "detail": "d", "image": IMAGE, "ref": REF}],
        "expires": 5,
    }
    assert CARD(grid) == grid
    assert CARD({**minimal_card("chart"), "unit": "kWh"})["unit"] == "kWh"
    assert CARD({"layout": "list", "title": "T", "state": "empty", "summary": "Nothing"})


def with_item(layout, **changes):
    card = minimal_card(layout)
    return {**card, "items": [{**card["items"][0], **changes}]}


@pytest.mark.parametrize(
    "card",
    [
        {**minimal_card("text"), "title": ""},
        {**minimal_card("text"), "title": "x" * 201},
        {**minimal_card("text"), "title": "two\nlines"},
        {**minimal_card("text"), "title": "c1\x9f"},
        {**minimal_card("text"), "title": "half\ud800"},
        {"layout": "text", "items": [{"text": "no title"}]},
        {**minimal_card("text"), "summary": "x" * 501},
        {**minimal_card("text"), "schema": 2},
        {**minimal_card("text"), "layout": "html"},
        {**minimal_card("text"), "items": []},
        {**minimal_card("text"), "items": [{"text": "x"}] * 25},
        {**minimal_card("poster_grid"), "items": [{"label": "x"}] * 13},
        {**minimal_card("comparison"), "items": [{"label": "x", "values": ["1", "2"]}] * 13},
        {**minimal_card("text"), "page_size": 0},
        {**minimal_card("text"), "page_size": 9},
        {**minimal_card("text"), "page_size": True},
        {**minimal_card("text"), "expires": 4},
        {**minimal_card("text"), "expires": 3601},
        {**minimal_card("text"), "expires": 60, "actions": [{"label": "x", "ref": REF}] * 5},
        {**minimal_card("text"), "expires": 60, "actions": [{"label": "x" * 41, "ref": REF}]},
        {**minimal_card("text"), "expires": 60, "actions": [{"label": "no ref"}]},
        {**minimal_card("text"), "actions": [{"label": "no expiry", "ref": REF}]},
        {**minimal_card("text"), "columns": ["A", "B"]},
        {**minimal_card("text"), "unit": "kWh"},
        with_item("text", text="x" * 601),
        with_item("key_value", label="x" * 65),
        with_item("key_value", value="x" * 121),
        with_item("key_value", unit="x" * 17),
        with_item("list", label="x" * 121),
        with_item("list", detail="x" * 161),
        with_item("list", ref=REF),
        {**with_item("list", ref=REF[1:]), "expires": 60},
        with_item("list", image=IMAGE),
        with_item("steps", text="x" * 401),
        with_item("poster_grid", detail="x" * 81),
        with_item("poster_grid", image="file:///etc/passwd"),
        with_item("poster_grid", image="https://user:pw@example.com/a.jpg"),
        with_item("poster_grid", image="https://example.com/" + "x" * 1024),
        with_item("chart", value=True),
        with_item("chart", value=float("nan")),
        with_item("chart", value=float("inf")),
        with_item("chart", value="12"),
        with_item("comparison", values=["only one"]),
        {**minimal_card("comparison"), "columns": ["one"]},
        {k: v for k, v in minimal_card("comparison").items() if k != "columns"},
        {"layout": "list", "title": "T", "state": "error"},
        {**minimal_card("list"), "state": "offline", "summary": "Offline"},
    ],
)
def test_schema_bounds(card):
    with pytest.raises(vol.Invalid):
        CARD(card)


@pytest.mark.parametrize(
    "card",
    [
        {**minimal_card("text"), "title": "half \ud83c"},
        {**minimal_card("text"), "summary": "\udfac"},
        with_item("text", text="half \ud83c"),
        with_item("list", detail="half \ud83c"),
        with_item("comparison", values=["ok", "\ud800"]),
        with_item("poster_grid", image="https://example.com/\ud83c.jpg"),
        {**minimal_card("chart"), "unit": "\udfff"},
    ],
)
def test_half_a_surrogate_pair_is_refused_with_a_clear_error(card):
    with pytest.raises(vol.Invalid, match="not valid Unicode"):
        CARD(card)


def test_card_over_the_byte_limit_is_refused_here():
    card = CARD(
        {
            "layout": "list",
            "title": "T",
            "items": [{"label": "\U0001f3ac" * 120, "detail": "\U0001f3ac" * 40}] * 24,
        }
    )
    with pytest.raises(Refused) as caught:
        encode(card)
    assert caught.value.code == "card_too_large"
    largest = {**minimal_card("text"), "items": [{"text": "é"}]}
    size = len(json.dumps(encode(largest), separators=(",", ":"), ensure_ascii=False).encode())
    assert size < LIMIT == 12000


def test_pages():
    assert pages({"layout": "text", "items": [1, 2, 3]}) == 3
    assert pages({"layout": "list", "items": [1] * 7}) == 2
    assert pages({"layout": "chart", "items": [1] * 8}) == 1
    assert pages({"layout": "list", "items": [1] * 7, "page_size": 7}) == 1
    assert pages({"layout": "list"}) == 1


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({}, None),
        ({"components": {}}, "glance_absent"),
        ({"components": None}, "glance_absent"),
        ({"glance.ready": False}, "glance_absent"),
        ({"features": ["components"]}, "cards_unsupported"),
        ({"glance.card_schema": None}, "cards_unsupported"),
        ({"glance.card_schema": 2}, "cards_unsupported"),
        ({"glance.card_schema": True}, "cards_unsupported"),
        ({"glance.card_layouts": ["text"]}, "layout_unsupported"),
        ({"glance.card_layouts": None}, "layout_unsupported"),
    ],
)
def test_supported_names_what_is_missing(changes, code):
    data = cards_state()
    for key, value in changes.items():
        target = data["components"]["glance"] if "." in key else data
        target[key.rpartition(".")[2]] = value
    assert supported(data, "list") == code


def test_now_playing_card_from_stremio():
    episode = dune(title="Dune: Prophecy", type="series", season=1, episode_number=2)
    card = now_playing_card(playing(episode), None)
    assert card["layout"] == "key_value"
    assert card["items"] == [
        {"label": "Title", "value": "Dune: Prophecy"},
        {"label": "Episode", "value": "S1 E2"},
        {"label": "Position", "value": "12:05 of 2:35:00"},
        {"label": "State", "value": "Playing"},
    ]
    assert CARD(card) == card


def test_now_playing_card_from_flimmer_has_the_channel_and_no_position():
    channel = {"name": "News 24", "current": {"title": "Evening news"}}
    card = now_playing_card(playing(app("flimmer", media={"state": "playing", "channel": channel})), None)
    assert rows(card) == {"Title": "Evening news", "Channel": "News 24", "State": "Playing"}


def music_state(state="playing", **attributes):
    return SimpleNamespace(
        state=state,
        attributes={
            "media_title": "Giorgio",
            "media_artist": "Daft Punk",
            "media_album_name": "Random Access Memories",
            "media_position": 60,
            "media_duration": 540,
            "media_position_updated_at": dt_util.utcnow(),
            **attributes,
        },
    )


def test_now_playing_card_from_music_assistant():
    data = snapshot(
        active_app="couchside", now_playing={"app": "couchside", "state": "playing", "title": "x"}
    )
    found = rows(now_playing_card(data, music_state()))
    assert found["Title"] == "Giorgio"
    assert found["Artist"] == "Daft Punk"
    assert found["Album"] == "Random Access Memories"
    assert found["Position"] in ("1:00 of 9:00", "1:01 of 9:00")
    # Music Assistant says where it was and when; the card shows where it is, never past the end.
    before = dt_util.utcnow().replace(year=2020)
    assert rows(now_playing_card(data, music_state(media_position_updated_at=before)))["Position"] == (
        "9:00 of 9:00"
    )
    paused = music_state("paused", media_position_updated_at=before, media_duration=None)
    assert rows(now_playing_card(data, paused))["Position"] == "1:00"


@pytest.mark.parametrize(
    ("data", "music"),
    [
        (snapshot(), None),
        (playing(dune(state="idle")), None),
        (snapshot(active_app="couchside"), music_state("idle")),
    ],
)
def test_no_card_when_nothing_plays(data, music):
    assert now_playing_card(data, music) is None


def test_a_player_without_a_title_still_gets_a_card():
    card = now_playing_card(playing(app("vacuumtube", media={"state": "playing"})), None)
    assert rows(card) == {"Title": "Unknown", "State": "Playing"}
    assert now_playing_card(playing(dune(title="x" * 200)), None)["items"][0]["value"] == "x" * 120


AUDIO_ROWS = [
    "Sound output open",
    "Held by",
    "Released",
    "Soundtrack format",
    "Passthrough configured",
    "Receiver decoding",
]


def test_audio_card_prints_unknown_for_null():
    card = audio_card(build_context(snapshot(active_app="stremio")))
    assert [item["label"] for item in card["items"]] == AUDIO_ROWS
    assert set(rows(card).values()) == {"Unknown"}
    assert CARD(card) == card


def test_audio_card_says_what_was_measured():
    state = {**playing(dune()), "features": ["interruption_list"], "interruptions": []}
    found = rows(audio_card(build_context(state)))
    assert found["Sound output open"] == "Yes"
    assert found["Held by"] == "Nobody"
    assert found["Released"] == "Not requested"
    assert [found[key] for key in AUDIO_ROWS[3:]] == ["Unknown"] * 3
    state["apps"][0]["audio_open"] = False
    assert rows(audio_card(build_context(state)))["Sound output open"] == "No"


def test_audio_card_names_each_interruption_owner():
    held = [
        INTERRUPTION,
        {
            "id": "i-2",
            "owner": "home_assistant",
            "players": ["app:vacuumtube", "mpris:web"],
            "release_audio": True,
            "released": {"app:vacuumtube": False, "mpris:web": False},
        },
        {"id": "i-3", "owner": None, "players": []},
        {**INTERRUPTION, "id": "i-4"},
    ]
    state = snapshot(features=["interruption_list"], interruptions=held)
    found = rows(audio_card(build_context(state)))
    assert found["Held by"] == "Assist, Home Assistant, Unknown"
    assert found["Released"] == "Stremio TV: yes, VacuumTube: no, web: no"
