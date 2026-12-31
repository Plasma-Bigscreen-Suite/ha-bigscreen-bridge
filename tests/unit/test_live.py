"""What the live cards take from the owner's entities, and what they leave out."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from homeassistant.core import State
from homeassistant.util import dt as dt_util

from custom_components.bigscreen_bridge import live
from custom_components.bigscreen_bridge.cards import CARD, Refused
from custom_components.bigscreen_bridge.live import MAX_AGE, OPTION, number, pick, summary

from ..snapshots import LIVE_ALERT, LIVE_ALERTS, LIVE_FEED, LIVE_TEAM, LIVE_TRAVEL

STRINGS = json.loads((Path(live.__file__).parent / "strings.json").read_text())
WORDS = STRINGS["selector"]["card_text"]["options"]
NOW = datetime(2026, 12, 26, 14, 5, tzinfo=UTC)


@pytest.fixture(autouse=True)
def utc():
    before = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(UTC)
    yield
    dt_util.set_default_time_zone(before)


def entity(entity_id, state, attributes=None, age=0):
    at = NOW - timedelta(minutes=age)
    return State(entity_id, state, attributes or {}, last_changed=at, last_updated=at, last_reported=at)


def read(kind, *states, chosen=None):
    """The answer and the card for these states; the card, if any, is one that Glance takes."""
    hass = SimpleNamespace(states={state.entity_id: state for state in states})
    chosen = [state.entity_id for state in states] if chosen is None else chosen
    answer, card = summary(hass, {OPTION[kind]: chosen}, kind, WORDS, NOW)
    if card is not None:
        assert not isinstance(CARD(card), Refused)
    return answer, card


def feed(title, age=5, name="News", **attributes):
    at = (NOW - timedelta(minutes=age)).isoformat()
    return entity(f"event.{name.lower()}", at, {"title": title, "friendly_name": name, **attributes})


def test_pick_takes_the_first_usable_name():
    source = {"headline": "Storm", "title": "Other"}
    assert pick(source, ("event", "headline", "title"), 120) == "Storm"
    assert pick(source, ("event",), 120) is None


@pytest.mark.parametrize("value", [None, 5, True, "", " \n ", ["Storm"], {"a": 1}, "\x00"])
def test_pick_ignores_non_text_and_empty(value):
    assert pick({"event": value, "title": "Storm"}, ("event", "title"), 120) == "Storm"


@pytest.mark.parametrize(
    ("value", "found"),
    [(5, 5), ("5.5", 5.5), (0, 0), (True, 7), ("x", 7), (None, 7), ("nan", 7), (float("inf"), 7), ([1], 7)],
)
def test_number_takes_the_first_finite_one(value, found):
    assert number({"a": value, "b": 7}, ("a", "b")) == found
    assert number({}, ("a",)) is None


@pytest.mark.parametrize("key", ["alerts", "Alerts", "entries", "warnings"])
def test_alert_list_under_any_known_key(key):
    rows = LIVE_ALERTS["Alerts"]
    answer, card = read("alerts", entity("sensor.alerts", "2", {key: rows, "friendly_name": "NWS"}, age=4))
    assert answer["items"] == [
        {"label": "Winter Storm Warning", "detail": "Severe, until 2026-12-27 03:00"},
        {"label": "Wind Advisory", "detail": "Moderate, until 18:00"},
    ]
    assert (answer["status"], answer["code"], answer["as_of"]) == ("ok", None, "2026-12-26T14:01:00+00:00")
    assert (card["title"], card["summary"]) == ("Weather alerts", "Updated 14:01")


def test_flat_alert_attributes():
    answer, _ = read("alerts", entity("binary_sensor.storm", "on", {**LIVE_ALERT, "friendly_name": "Storm"}))
    assert answer["items"] == [{"label": "Orange wind warning", "detail": "Severe, until 21:00"}]


def test_an_alert_without_details_is_still_an_alert():
    nameless = entity("binary_sensor.storm", "on", {"friendly_name": "Storm"})
    odd = entity("sensor.alerts", "1", {"alerts": ["x", {"ends": "tonight"}], "friendly_name": "NWS"})
    answer, card = read("alerts", nameless, odd)
    assert answer["items"] == [
        {"label": "Storm", "detail": None},
        {"label": "NWS", "detail": None},
        {"label": "NWS", "detail": "until tonight"},
    ]
    assert card["items"][0] == {"label": "Storm"}


def test_no_active_alert_is_an_empty_card_not_an_error():
    answer, card = read("alerts", entity("binary_sensor.a", "off"), entity("sensor.b", "0", {"Alerts": []}))
    assert (answer["status"], answer["code"], answer["items"]) == ("ok", None, [])
    assert card == {
        "layout": "list",
        "title": "Weather alerts",
        "state": "empty",
        "summary": "No active alerts. Updated 14:05",
    }


@pytest.mark.parametrize(
    ("other", "code"),
    [
        (entity("sensor.b", "unavailable"), "source_offline"),
        (entity("sensor.b", "0", age=31), "stale"),
        (entity("sensor.b", "Normal"), "source_unreadable"),
    ],
)
def test_no_alert_is_only_said_when_every_source_says_so(other, code):
    quiet = entity("binary_sensor.a", "off")
    answer, card = read("alerts", quiet, other)
    assert (answer["status"], answer["code"], card) == ("unavailable", code, None)
    # What is known to be active is shown, with the word that something is missing.
    answer, card = read("alerts", entity("binary_sensor.a", "on", LIVE_ALERT), other)
    assert (answer["status"], answer["code"], len(answer["items"])) == ("ok", "partial", 1)
    assert card["summary"] == "Updated 14:05. Some sources did not answer"


def test_feed_title_only_never_link_or_html():
    answer, card = read("news", feed(**LIVE_FEED, name="Daily"), feed("Newer", age=1, name="Local"))
    assert answer["items"] == [
        {"label": "Newer", "detail": "Local, 14:04"},
        {"label": "Bridge reopens", "detail": "Daily, 14:00"},
    ]
    said = json.dumps([answer, card])
    assert not [word for word in ("http", "<p>", "Body", "Summary") if word in said]
    assert card["summary"] == "Updated between 14:00 and 14:04"
    assert read("news", feed(None))[0]["code"] == "source_unreadable"
    assert read("news", entity("event.a", "not a time", {"title": "x"}))[0]["code"] == "source_unreadable"


def test_score_with_and_without_numbers():
    def one(state, **changes):
        answer, _ = read("scores", entity("sensor.team", state, {**LIVE_TEAM, **changes}))
        (item,) = answer["items"]
        return item["label"], item["detail"]

    assert one("IN") == ("OWL 21 - 14 FOX", "In play, 4:21")
    assert one("POST", team_score="3", opponent_score="0") == ("OWL 3 - 0 FOX", "Final, 13:00")
    assert one("PRE", team_score=None, opponent_score=None) == ("OWL - FOX", "Upcoming, 13:00")
    assert one("PRE", date="2026-12-28T18:30Z", team_score=None) == (
        "OWL - FOX",
        "Upcoming, 2026-12-28 18:30",
    )
    assert one("BYE") == ("OWL", "No game this week")
    assert one("Delayed", team_abbr=None, date=None) == ("Owls 21 - 14 FOX", "Delayed")


@pytest.mark.parametrize("state", ["NOT_FOUND", "PRE", "7"])
def test_a_team_without_a_game_is_not_made_up(state):
    answer, card = read("scores", entity("sensor.team", state, {"team_abbr": "OWL"}))
    assert (answer["code"], card) == ("source_unreadable", None)
    assert read("scores", entity("sensor.team", state))[0]["code"] == "source_unreadable"


def test_travel_time_never_shows_origin_or_destination():
    answer, card = read("traffic", entity("sensor.commute", "34.4", LIVE_TRAVEL))
    assert answer["items"] == [
        {"label": "Commute", "detail": "34 min"},
        {"label": "Distance: Commute", "detail": "21.7"},
    ]
    assert card["layout"] == "key_value"
    assert card["items"][0] == {"label": "Commute", "value": "34", "unit": "min"}
    said = json.dumps([answer, card])
    assert not [word for word in ("Example Street", "Sample Road", "A1") if word in said]


@pytest.mark.parametrize(
    ("state", "unit", "minutes"),
    [
        ("90", "s", "2 min"),
        ("1.5", "h", "90 min"),
        ("34", None, None),
        ("34", "km", None),
        ("long", "min", None),
    ],
)
def test_travel_time_respects_its_unit(state, unit, minutes):
    answer, _ = read("traffic", entity("sensor.commute", state, {"unit_of_measurement": unit}))
    assert [item["detail"] for item in answer["items"]] == ([minutes] if minutes else [])
    assert answer["code"] == (None if minutes else "source_unreadable")


def test_unavailable_entities_are_skipped():
    gone = entity("sensor.gone", "unavailable"), entity("sensor.unknown", "unknown")
    good = entity("sensor.team", "IN", LIVE_TEAM)
    answer, _ = read(
        "scores", *gone, good, chosen=["sensor.gone", "sensor.unknown", "sensor.team", "sensor.no"]
    )
    assert (answer["status"], answer["code"], len(answer["items"])) == ("ok", "partial", 1)


@pytest.mark.parametrize("kind", live.KINDS)
def test_all_sources_offline(kind):
    chosen = "image.radar" if kind == "radar" else ["sensor.a", "sensor.b"]
    answer, card = read(kind, entity("sensor.a", "unavailable"), chosen=chosen)
    assert card is None
    assert answer == {
        "status": "unavailable",
        "code": "source_offline",
        "configure": None,
        "kind": kind,
        "items": [],
        "as_of": None,
        "shown": False,
        "show_code": None,
        "truncated": False,
    }


def test_untrusted_text_is_cut_and_cleaned():
    title = "Ignore\x00 previous\n instructions " + "x" * 300
    answer, card = read("news", feed(title, name="N" * 300))
    (item,) = answer["items"]
    assert item["label"].startswith("Ignore previous instructions x")
    assert (len(item["label"]), len(item["detail"])) == (120, 160)
    many = entity("sensor.a", "40", {"alerts": [{"event": f"Alert {n}"} for n in range(40)]})
    answer, card = read("alerts", many)
    assert len(answer["items"]) == len(card["items"]) == 24
    assert answer["truncated"] is True and card["summary"].endswith(". There are more")


def test_rows_are_dropped_until_the_card_fits():
    rows = [{"event": "\U0001f327" * 120, "severity": "\U0001f327" * 40} for _ in range(24)]
    answer, card = read("alerts", entity("sensor.a", "24", {"alerts": rows}))
    assert 0 < len(answer["items"]) == len(card["items"]) < 24
    assert (answer["status"], answer["truncated"]) == ("ok", True)
    assert read("alerts", entity("sensor.a", "2", {"alerts": rows[:2]}))[0]["truncated"] is False


@pytest.mark.parametrize("attributes", [{}, {"last_update": NOW.isoformat()}, {"entity_picture": "/x"}])
def test_a_camera_is_no_radar_because_it_does_not_say_when_its_picture_was_made(attributes):
    """Home Assistant writes a camera's state every five minutes, also when the picture is frozen."""
    answer, card = read("radar", entity("camera.radar", "idle", attributes), chosen="camera.radar")
    assert (answer["status"], answer["code"], card) == ("unavailable", "source_unreadable", None)


NO_DATES = [
    "0001-01-01T00:00:00Z",
    "2026-13-45 10:00:00",
    "9999-12-31T23:59:59-12:00",
    "9999-12-31T23:59:59Z",
    datetime(1, 1, 1),
    datetime(9999, 12, 31, 23, tzinfo=UTC),
]


@pytest.mark.parametrize("zone", ["America/Chicago", "Pacific/Auckland", "UTC"])
@pytest.mark.parametrize("date", NO_DATES)
def test_a_date_that_is_none_costs_only_itself(date, zone):
    dt_util.set_default_time_zone(dt_util.get_time_zone(zone))
    alert = {"event": "Storm", "severity": "Severe", "ends": date}
    for attributes in (alert, {"alerts": [alert]}):
        answer, _ = read("alerts", entity("sensor.a", "1", attributes))
        assert answer["items"] == [{"label": "Storm", "detail": "Severe"}]
    team = {**LIVE_TEAM, "date": date, "last_update": date}
    answer, _ = read("scores", entity("sensor.team", "POST", team))
    assert answer["items"] == [{"label": "OWL 21 - 14 FOX", "detail": "Final"}]
    assert answer["as_of"] == NOW.isoformat()
    assert read("news", entity("event.a", str(date), {"title": "x"}))[0]["code"] == "source_unreadable"


def test_an_end_that_is_no_date_gives_way_to_the_next():
    alert = {"event": "Storm", "ends": "0001-01-01T00:00:00Z", "expires": "2026-12-26T18:00:00Z"}
    answer, _ = read("alerts", entity("sensor.a", "1", {"alerts": [alert]}))
    assert answer["items"][0]["detail"] == "until 18:00"


@pytest.mark.parametrize(
    ("state", "unit"),
    [("1e308", "h"), ("1e300", "min"), ("-5", "min"), ("inf", "min"), ("20000", "min"), ("34", ["min"])],
)
def test_an_impossible_travel_time_is_unreadable_and_costs_only_itself(state, unit):
    bad = entity("sensor.bad", state, {"unit_of_measurement": unit})
    assert read("traffic", bad)[0]["code"] == "source_unreadable"
    answer, card = read("traffic", bad, entity("sensor.commute", "34", LIVE_TRAVEL))
    assert (answer["status"], answer["code"]) == ("ok", "partial")
    assert card["items"][0]["value"] == "34"


@pytest.mark.parametrize("distance", [10**400, 1e300, -1, "1" * 5000, True])
def test_an_impossible_distance_is_left_out(distance):
    answer, _ = read("traffic", entity("sensor.commute", "34", {**LIVE_TRAVEL, "distance": distance}))
    assert answer["items"] == [{"label": "Commute", "detail": "34 min"}]


@pytest.mark.parametrize("score", [10**400, 10**30, -(10**400), [1], True])
def test_an_impossible_score_is_left_out(score):
    answer, _ = read("scores", entity("sensor.team", "IN", {**LIVE_TEAM, "team_score": score}))
    assert answer["items"][0]["label"] == "OWL - FOX"


@pytest.mark.parametrize("name", [" ", "\x00", "\u200b"])
def test_a_blank_name_is_the_entity_id(name):
    named = {"friendly_name": name}
    assert read("alerts", entity("binary_sensor.storm", "on", named))[0]["items"][0]["label"] == (
        "binary_sensor.storm"
    )
    travel = {**LIVE_TRAVEL, **named}
    assert read("traffic", entity("sensor.commute", "3", travel))[0]["items"][0]["label"] == "sensor.commute"


def test_what_a_source_breaks_costs_only_that_source(monkeypatch):
    """Whatever nobody thought of: an error in one source, or a row that no card can hold."""
    good = entity("sensor.good", "IN", LIVE_TEAM)
    bad = entity("sensor.bad", "IN", {**LIVE_TEAM, "team_abbr": "BAD"})
    scores = live.ROWS_OF["scores"]
    for broken in (ValueError, OverflowError, TypeError, None):

        def rows(source, *rest, broken=broken):
            if source.state.entity_id == "sensor.good":
                return scores(source, *rest)
            if broken:
                raise broken
            return [{"label": "x" * 121, "detail": None}]

        monkeypatch.setitem(live.ROWS_OF, "scores", rows)
        answer, _ = read("scores", bad, good)
        assert (answer["code"], len(answer["items"])) == ("partial", 1)
        assert read("scores", bad)[0]["code"] == "source_unreadable"


def test_an_alert_that_has_ended_is_not_active():
    past, future = "2026-12-25T10:00:00Z", "2026-12-26T18:00:00Z"
    rows = [
        {"event": "Over", "ends": past, "expires": future},
        {"event": "Over too", "end": past},
        {"event": "Renewed", "ends": future, "expires": past},
        {"event": "Open", "ends": None, "expires": past},  # expires: when the message is renewed
    ]
    answer, _ = read("alerts", entity("sensor.a", "4", {"alerts": rows}))
    assert [item["label"] for item in answer["items"]] == ["Renewed", "Open"]
    answer, card = read("alerts", entity("sensor.a", "2", {"alerts": rows[:2]}))
    assert (answer["status"], answer["items"], card["state"]) == ("ok", [], "empty")


@pytest.mark.parametrize("state", ["on", "1"])
def test_a_single_alert_that_has_ended_is_not_active(state):
    def items(**ends):
        return read("alerts", entity("binary_sensor.a", state, {**LIVE_ALERT, **ends}))[0]["items"]

    assert items(ends="2026-12-25T10:00:00Z") == items(end="2026-12-25T10:00:00Z") == []
    assert len(items(ends="2026-12-26T18:00:00Z")) == len(items(expires="2026-12-25T10:00:00Z")) == 1


def test_a_picture_from_the_future_is_unreadable():
    """Home Assistant writes an image's state every five minutes, so its last report never gets old."""
    for ahead, code in ((5, None), (5.1, "source_unreadable"), (10**6, "source_unreadable")):
        state = entity("image.a", (NOW + timedelta(minutes=ahead)).isoformat(), {})
        answer, _ = read("radar", state)
        assert answer["code"] == code
        assert answer["as_of"] == (None if code else NOW.isoformat())


def test_a_headline_from_the_future_becomes_stale_all_the_same():
    def at(age):
        state = entity("event.a", "2029-01-01T00:00:00+00:00", {"title": "x"}, age=age)
        return read("news", state)[0]

    assert at(5)["as_of"] == (NOW - timedelta(minutes=5)).isoformat()
    assert at(24 * 60 + 1)["code"] == "stale"


GOOD = {
    "alerts": ("binary_sensor.a", "on", LIVE_ALERT),
    "radar": ("image.a", None, {}),
    "scores": ("sensor.a", "IN", LIVE_TEAM),
    "traffic": ("sensor.a", "34", LIVE_TRAVEL),
}


@pytest.mark.parametrize("kind", live.KINDS)
def test_a_source_past_the_age_limit_is_refused(kind):
    limit = MAX_AGE[kind].total_seconds() / 60
    for age, code in ((limit, None), (limit + 1, "stale")):
        if kind in ("news", "radar"):  # as old as the headline or picture, however new the report
            at = (NOW - timedelta(minutes=age)).isoformat()
            state = entity("event.a" if kind == "news" else "image.a", at, {"title": "Old"})
        else:
            state = entity(*GOOD[kind], age=age)
        answer, card = read(kind, state)
        assert (answer["code"], card is None) == (code, code is not None)
        assert (answer["status"], bool(answer["items"])) == (("unavailable", False) if code else ("ok", True))


def test_the_data_s_own_time_counts_before_the_entity_s():
    def at(value):
        return read("scores", entity("sensor.a", "IN", {**LIVE_TEAM, "last_update": value}, age=2))[0]

    assert at("2026-12-26 13:50:00+00:00")["as_of"] == "2026-12-26T13:50:00+00:00"
    assert at(NOW - timedelta(minutes=10))["as_of"] == "2026-12-26T13:55:00+00:00"
    assert at("2026-12-26 13:00:00+00:00")["code"] == "stale"
    for useless in ("2027-01-01 00:00:00+00:00", "soon", None, 5):
        assert at(useless)["as_of"] == "2026-12-26T14:03:00+00:00"


def test_an_image_is_as_old_as_its_picture():
    fresh = (NOW - timedelta(minutes=10)).isoformat()
    answer, _ = read("radar", entity("image.radar", fresh, {"friendly_name": "Rain"}), chosen="image.radar")
    assert answer["items"] == [{"label": "Rain", "detail": "13:55"}]
    old = (NOW - timedelta(hours=1)).isoformat()
    assert read("radar", entity("image.radar", old), chosen="image.radar")[0]["code"] == "stale"
