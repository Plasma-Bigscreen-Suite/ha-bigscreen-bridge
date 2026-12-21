"""What Couchloom Cast's entities make of its redacted view, as plain functions."""

from types import SimpleNamespace

from custom_components.bigscreen_bridge.components import (
    CAST_PLAYING,
    _cast_attributes,
    binary_sensors,
    buttons,
    cast_shared,
    events,
    numbers,
    selects,
    sensors,
    switches,
)

PLAYING = {"private": False, "status": "playing", "title": "Alpine Light", "player": "vacuumtube"}


def test_only_a_shared_cast_is_shown():
    assert cast_shared({"enabled": True})
    assert not cast_shared({"enabled": False})
    assert not cast_shared({})


def test_attributes_of_what_plays():
    attributes = _cast_attributes({"now_playing": PLAYING, "controls": ["stop"], "cec": {"tv_power": "on"}})
    assert attributes["title"] == "Alpine Light" and attributes["private"] is False
    assert attributes["controls"] == ["stop"] and attributes["tv_power"] == "on"


def test_a_private_session_has_no_metadata_even_if_sent():
    leaked = {"now_playing": {"private": True, "status": "playing", "title": "Secret", "player": "x"}}
    attributes = _cast_attributes(leaked)
    assert attributes["private"] is True and attributes["status"] == "playing"
    assert all(attributes[key] is None for key in CAST_PLAYING if key != "status")


def test_nothing_playing():
    attributes = _cast_attributes({"now_playing": None})
    assert attributes["private"] is None and attributes["title"] is None and attributes["controls"] == []


def test_cast_gets_its_own_entities_and_no_others():
    coordinator = SimpleNamespace(data={"device_id": "d", "name": "TV", "components": {"cast": {}}})
    assert [e.key for e in sensors(coordinator, "cast")] == ["cast_state", "cast_queue"]
    assert [e.key for e in binary_sensors(coordinator, "cast")] == ["cast_active"]
    assert [e.key for e in buttons(coordinator, "cast")] == ["cast_stop"]
    assert [e.key for e in events(coordinator, "cast")] == ["cast_events"]
    assert switches(coordinator, "cast") == [] and not selects(coordinator, "cast")
    assert numbers(coordinator, "cast") == []
