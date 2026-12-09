"""The overlay on screen and overlay commands by key, as plain functions."""

from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.bigscreen_bridge.overlay import (
    buttons,
    camera_on_screen,
    expandable_camera,
    overlay_attributes,
    overlay_state,
    sensors,
    timestamp,
)
from custom_components.bigscreen_bridge.services import by_key

CAMERA = {
    "overlay_id": "t-1",
    "key": "doorbell",
    "content_type": "camera",
    "presentation": "passive",
    "expandable": True,
    "camera": "camera.front_door",
    "expires_at": None,
}


@pytest.mark.parametrize(
    "value,expected",
    [("idle", "none"), ("passive", "passive"), ("interactive", "interactive"), ("fullscreen", "fullscreen")],
)
def test_the_overlay_state_is_glances_presentation(value, expected):
    assert overlay_state({"state": value}) == expected


@pytest.mark.parametrize("state", [{}, {"state": "dancing"}, {"state": 3}])
def test_an_unknown_glance_state_is_unknown(state):
    assert overlay_state(state) is None


def test_a_camera_on_screen_is_found_and_other_content_is_not():
    assert camera_on_screen({"active": CAMERA}) is CAMERA
    assert camera_on_screen({"active": None}) is None
    assert camera_on_screen({"active": "t-1"}) is None
    assert camera_on_screen({"active": {**CAMERA, "content_type": "image"}}) is None
    assert camera_on_screen({"active": {**CAMERA, "overlay_id": None}}) is None


def test_only_a_passive_expandable_camera_can_be_expanded():
    assert expandable_camera({"active": CAMERA}) is CAMERA
    assert expandable_camera({"active": {**CAMERA, "expandable": None}}) is not None  # older Glance
    assert expandable_camera({"active": {**CAMERA, "expandable": False}}) is None
    assert expandable_camera({"active": {**CAMERA, "presentation": "fullscreen"}}) is None
    assert expandable_camera({"active": {**CAMERA, "content_type": "video"}}) is None


@pytest.mark.parametrize("value", [None, "1765000000", True, 0, -5])
def test_a_timestamp_is_a_positive_number(value):
    assert timestamp(value) is None


def test_attributes_say_what_is_on_screen_and_why_the_last_one_went():
    state = {
        "active": {**CAMERA, "expires_at": 1765281600, "title": "Front door"},
        "queued": 2,
        "last_dismissed": {
            "key": "camera_on_screen",
            "content_type": "camera",
            "camera": "camera.garden",
            "reason": "user",
            "at": 1765281500.5,
        },
    }
    assert overlay_attributes(state) == {
        "overlay_id": "t-1",
        "key": "doorbell",
        "content_type": "camera",
        "camera": "camera.front_door",
        "experience": None,
        "expandable": True,
        "expires_at": "2025-12-09T12:00:00+00:00",
        "queued": 2,
        "last_dismissed_key": "camera_on_screen",
        "last_dismissed_content_type": "camera",
        "last_dismissed_camera": "camera.garden",
        "last_dismissed_reason": "user",
        "last_dismissed_at": "2025-12-09T11:58:20.500000+00:00",
    }


def test_attributes_of_nothing_on_screen_from_an_older_glance():
    attributes = overlay_attributes({"active": None, "queued": "x", "last_dismissed": None})
    assert set(attributes.values()) == {None}
    assert "last_dismissed_reason" not in attributes
    assert overlay_attributes({"last_dismissed": {"reason": "timeout"}})["last_dismissed_at"] is None


def bridge(features=(), active=None):
    glance = {"state": "passive" if active else "idle", "active": active}
    return SimpleNamespace(data={"features": list(features), "components": {"glance": glance}})


def test_a_newer_bridge_takes_the_key_itself():
    coordinator = bridge(["components", "overlay_lifecycle"])
    assert by_key(coordinator, "glance_dismiss", {"key": "doorbell"}) == {"key": "doorbell"}
    assert by_key(coordinator, "glance_expand", {"key": "doorbell"}) == {"key": "doorbell"}


def test_arguments_without_a_key_or_for_other_commands_are_unchanged():
    coordinator = bridge(active=CAMERA)
    assert by_key(coordinator, "glance_dismiss", {"all": True}) == {"all": True}
    show = {"content": {"type": "notification", "title": "x"}, "key": "doorbell"}
    assert by_key(coordinator, "glance_show", show) is show


def test_an_older_bridge_gets_the_id_of_the_overlay_with_that_key():
    coordinator = bridge(active=CAMERA)
    for command in ("glance_dismiss", "glance_expand", "glance_minimize"):
        assert by_key(coordinator, command, {"key": "doorbell"}) == {"overlay_id": "t-1"}


def test_an_older_bridge_without_that_key_on_screen():
    other = bridge(active={**CAMERA, "key": "camera_on_screen"})
    for coordinator in (other, bridge(), SimpleNamespace(data=None)):
        assert by_key(coordinator, "glance_dismiss", {"key": "doorbell"}) is None  # nothing to do
        with pytest.raises(HomeAssistantError) as caught:
            by_key(coordinator, "glance_expand", {"key": "doorbell"})
        assert caught.value.translation_placeholders == {"code": "not_found"}


@pytest.mark.parametrize("component", ["ambient", "assist"])
def test_only_glance_has_overlay_entities(component):
    assert buttons(None, component) == [] and sensors(None, component) == []
