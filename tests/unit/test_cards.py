"""Cards as Glance takes them: the schema, the byte limit, and the cards built here."""

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant.util import dt as dt_util

from custom_components.bigscreen_bridge import cards
from custom_components.bigscreen_bridge.cards import (
    CARD,
    LIMIT,
    Refused,
    card_size,
    encode,
    pages,
    supported,
)
from custom_components.bigscreen_bridge.context import build_context

from ..snapshots import CARD_LAYOUTS, INTERRUPTION, app, cards_state, dune, minimal_card, playing, snapshot

REF = "a" * 22
STRINGS = Path(__file__).parents[2] / "custom_components" / "bigscreen_bridge" / "strings.json"
WORDS = json.loads(STRINGS.read_text())["selector"].get("card_text", {}).get("options", {})
IMAGE = "https://example.com/poster.jpg"


def now_playing_card(data, music):
    return cards.now_playing_card(data, music, WORDS)


def audio_card(context):
    return cards.audio_card(context, WORDS)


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
        *(
            {**minimal_card("text"), "schema": schema}
            for schema in (True, "1", None, [1], {}, 1.5, float("nan"), float("inf"))
        ),
        *(
            {**minimal_card("text"), "layout": layout}
            for layout in (5, None, [], "", "a-b", "Text", "x" * 65)
        ),
        "not a card",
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
        with_item("chart", value=1.1e308),
        with_item("chart", value=-1.1e308),
        with_item("chart", value=10**400),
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
        {**minimal_card("chart"), "unit": "\udfff"},
    ],
)
def test_half_a_surrogate_pair_is_refused_with_a_clear_error(card):
    with pytest.raises(vol.Invalid, match="not valid Unicode"):
        CARD(card)


@pytest.mark.parametrize(
    "image",
    [
        IMAGE,
        "https://h?u=a@b",
        "https://h#a@b",
        "https://h/a@b",
        "http://tv.local:8123/x.jpg",
        "https://192.0.2.1/x",
        "https://[2001:db8::1]:8443/x",
        "https://my_nas/x",
        "HTTPS://Example.com:1/x",
        "https://h:65535",
        "https://h:/x",
        "https://h:",
        "https://h:000080/x",
        "https://192.168.1.99.example/x",
        "https://" + ".".join(["x" * 63] * 3 + ["y" * 61]) + "/x",
        "https://" + ".".join(["x" * 63] * 3 + ["y" * 60]) + "./x",
        "https://h/a%20b%C3%A9?c=[1]&d='e'~!$*(),;=+:_-.#f",
        "https://example.com./x",
        "https://example.com/" + "x" * 1004,
    ],
)
def test_a_well_formed_image_address_is_taken_as_it_is(image):
    card = with_item("poster_grid", image=image)
    assert CARD(card) == card


@pytest.mark.parametrize(
    "image",
    [
        "https://user@example.com/x",
        "https://user:pw@example.com?x",
        "https://@example.com/x",
        "https://@h/x",
        "https://münchen.example/x",
        "https://example.com/é",
        "https://example.com/\ud83c.jpg",
        "https://example.com/\U0001f3ac",
        *(f"https://example.com/a{c}b" for c in ' "<>\\^`{|}'),
        *(f"https://example.com/{escape}" for escape in ("%", "%2", "%zz", "a%2gb")),
        " https://example.com/x",
        "https://example.com/x ",
        "https://example.com:0/x",
        "https://example.com:80:80/x",
        "https://a!b/x",
        "https://2001:db8::1/x",
        "https://[192.0.2.1]/x",
        "https://[]/x",
        "https:/example.com/x",
        "https://",
        "https://example.com\\@evil.example/x",
        *(f"https://example.com/a{c}b" for c in "\x00\t\n\x1f\x7f\x80\x85\x9f"),
        "https://example.com/x\x85",
        "https://example.com:65536/x",
        "https://example.com:port/x",
        "https://:443/x",
        "https:///x",
        "https://a..b/x",
        "https://-a.example/x",
        "https://a%20b/x",
        "https://a b/x",
        "https://" + "x" * 64 + ".example/x",
        "https://192.0.2.999/x",
        "https://192.168.1.999",
        "https://192.168.1/x",
        "https://nas.1/x",
        "https://nas-/x",
        "https://nas.-x.example/x",
        "https://" + ".".join(["x" * 63] * 3 + ["y" * 62]) + "/x",
        "https://" + ".".join(["x" * 63] * 3 + ["y" * 61]) + "./x",
        "https://[2001:db8::1/x",
        "https://[2001:zz::1]/x",
        "https://[fe80::1%25eth0]/x",
        "https://[fe80::1%41]/x",
        "https://1.2.3.4./x",
        "ftp://example.com/x",
        "/x.jpg",
        "https://example.com/" + "x" * 1005,
        5,
    ],
)
def test_a_malformed_image_address_is_refused(image):
    with pytest.raises(vol.Invalid):
        CARD(with_item("poster_grid", image=image))


@pytest.mark.parametrize("value", [1e308, -1e308, 10**308, 0])
def test_the_largest_chart_values(value):
    assert CARD(with_item("chart", value=value))["items"][0]["value"] == value


@pytest.mark.parametrize(
    ("card", "code"),
    [
        ({"layout": "gauge"}, "layout_unsupported"),
        ({"layout": "x" * 64, "anything": ["at", "all"]}, "layout_unsupported"),
        ({**minimal_card("text"), "schema": 2}, "cards_unsupported"),
        ({"schema": 0.0, "layout": "gauge"}, "cards_unsupported"),
        ({**minimal_card("text"), "layout": "text", "title": "x" * 12000}, "card_too_large"),
    ],
)
def test_schema_then_layout_then_size_are_judged_first(card, code):
    found = CARD(card)
    assert isinstance(found, Refused) and found.code == code


@pytest.mark.parametrize("value", [1979, 1.5, True, None, date(2026, 12, 26), ["x"], int("1" * 22)])
@pytest.mark.parametrize(
    "card",
    [
        lambda value: {**minimal_card("text"), "title": value},
        lambda value: {**minimal_card("text"), "summary": value},
        lambda value: {**minimal_card("chart"), "unit": value},
        lambda value: {**minimal_card("comparison"), "columns": ["A", value]},
        lambda value: with_item("text", text=value),
        lambda value: with_item("list", label=value),
        lambda value: with_item("list", detail=value),
        lambda value: with_item("key_value", value=value),
        lambda value: with_item("comparison", values=["1", value]),
        lambda value: {**with_item("list", ref=value), "expires": 60},
        lambda value: {**minimal_card("text"), "expires": 60, "actions": [{"label": value, "ref": REF}]},
        lambda value: {**minimal_card("text"), "expires": 60, "actions": [{"label": "x", "ref": value}]},
    ],
)
def test_what_is_not_text_is_refused_and_not_turned_into_text(card, value):
    with pytest.raises(vol.Invalid):
        CARD(card(value))


def test_the_size_is_that_of_the_text_without_its_invisible_characters():
    """What is sent decides, not what is dropped before."""
    hidden = "\u200b" * 100
    items = [{"text": f"{hidden}{'x' * 480}{hidden}"}] * 24
    card = CARD({**minimal_card("text"), "items": items})
    assert card["items"] == [{"text": "x" * 480}] * 24
    assert card_size(encode(card)) <= LIMIT < card_size({"items": items})
    assert CARD({**minimal_card("text"), "items": [{"text": f"{hidden}{'x' * 520}"}] * 24}).code == (
        "card_too_large"
    )
    with pytest.raises(vol.Invalid):  # a reference is no text: nothing is dropped from it
        CARD({**with_item("list", ref=f"{REF}\u200b"), "expires": 60})


def test_a_card_without_a_schema_is_completed():
    card = minimal_card("text")
    assert "schema" not in card and encode(CARD(card))["schema"] == 1


def test_lengths_count_characters_not_units_or_bytes():
    film = "\U0001f3ac"  # one character, two UTF-16 units, four bytes
    for layout, key, most in (("list", "label", 120), ("steps", "text", 400), ("key_value", "unit", 16)):
        card = with_item(layout, **{key: film * most})
        assert CARD(card) == card
        with pytest.raises(vol.Invalid):
            CARD(with_item(layout, **{key: film * (most + 1)}))


def test_invisible_characters_never_reach_a_card():
    hidden = "\U000e0041\u202e\u200b"
    card = {**minimal_card("list"), "title": f"Sto{hidden}rm", "items": [{"label": f"{hidden}x" + "y" * 119}]}
    found = CARD(card)
    assert (found["title"], found["items"]) == ("Storm", [{"label": "x" + "y" * 119}])
    assert CARD(with_item("list", label="\u2764\ufe0f\u200d"))["items"][0]["label"] == "\u2764\ufe0f\u200d"
    with pytest.raises(vol.Invalid):
        CARD({**card, "title": hidden})


def test_integral_numbers_are_integers():
    found = CARD({**minimal_card("text"), "schema": 1.0, "page_size": 2.0, "expires": 60.0})
    assert [repr(found[key]) for key in ("schema", "page_size", "expires")] == ["1", "2", "60"]


def test_card_over_the_byte_limit_is_refused_here():
    card = {
        "layout": "list",
        "title": "T",
        "items": [{"label": "\U0001f3ac" * 120, "detail": "\U0001f3ac" * 40}] * 24,
    }
    with pytest.raises(Refused) as caught:
        encode(card)
    assert caught.value.code == "card_too_large"
    largest = {**minimal_card("text"), "items": [{"text": "é"}]}
    size = len(json.dumps(encode(largest), separators=(",", ":"), ensure_ascii=False).encode())
    assert size < LIMIT == 12000


@pytest.mark.parametrize(
    ("value", "size"),
    [
        (0, 1),
        (-0.0, 1),
        (1.0, 1),
        (-12, 3),
        (1e3, 4),
        (2**53 - 1, 16),
        (-(2.0**53) + 1, 17),
        (2**53, 24),
        (1e300, 24),
        (10**400, 24),
        (0.5, 24),
        (-1e-9, 24),
        (float("inf"), 24),
        (True, 4),
        (False, 5),
        (None, 4),
        ("", 2),
        ("é\U0001f3ac", 8),
        ('"\\', 6),
        ("\n/", 4),
        ([], 2),
        ([1, "a"], 7),
        ({}, 2),
        ({"a": 1.0, "é": [None]}, 19),
    ],
)
def test_the_size_counts_numbers_by_their_value(value, size):
    assert card_size(value) == size


@pytest.mark.parametrize("extra", [{1: 2}, b"x", {"x"}, "\ud83c", object()])
def test_what_cannot_be_measured_is_an_invalid_card(extra):
    with pytest.raises(vol.Invalid):
        CARD({**minimal_card("text"), "extra": extra})


def test_no_depth_of_nesting_is_too_much_to_measure():
    value = []
    for _ in range(50_000):
        value = [value]
    assert card_size(value) == 100_002
    assert CARD({**minimal_card("text"), "extra": value}).code == "card_too_large"


def card_of(size, **more):
    """A text card of exactly `size` bytes as the contract counts them."""
    card = {**minimal_card("text"), **more, "items": [{"text": "x" * 600}] * 19 + [{"text": ""}]}
    card["items"][-1] = {"text": "x" * (size - card_size({"type": "card", "schema": 1, **card}))}
    return card


def test_the_byte_limit_does_not_depend_on_how_a_number_is_spelled():
    for spelled in ({"expires": 60}, {"expires": 60.0, "page_size": 2.0}, {"schema": 1.0, "expires": 6e1}):
        fits = CARD(card_of(12000, **spelled))
        assert not isinstance(fits, Refused) and encode(fits)
        assert CARD(card_of(12001, **spelled)).code == "card_too_large"


def test_a_chart_value_that_is_not_whole_counts_24_bytes():
    whole, broken = (card_size(with_item("chart", value=value)) for value in (5, 0.5))
    assert broken - whole == 23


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
        ({"glance.features": ["card_select"]}, "cards_unsupported"),
        ({"glance.features": None}, "cards_unsupported"),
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
