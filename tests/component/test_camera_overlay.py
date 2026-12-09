"""The overlay on screen in Home Assistant: its sensor, the camera buttons, events and keyed actions."""

import json

import pytest
import voluptuous as vol
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.bigscreen_bridge import camera_sources
from custom_components.bigscreen_bridge import coordinator as coordinator_module
from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import DEVICE_ID, Failure
from ..snapshots import snapshot
from . import entity_id, push, setup
from .test_camera_picker import glance, on_screen

LIFECYCLE = ["components", "events", "interruptions", "overlay_lifecycle"]


@pytest.fixture
async def tv(hass, fake_bridge, entry):
    """A television whose Glance shows nothing yet, with an older bridge (no overlay_lifecycle)."""
    fake_bridge.state = snapshot(components={"glance": glance()})
    for command in ("glance_dismiss", "glance_expand", "glance_minimize"):
        fake_bridge.results[command] = {}
    await setup(hass, entry)
    return {
        "sensor": entity_id(hass, "sensor", "glance_overlay"),
        "dismiss": entity_id(hass, "button", "glance_dismiss_camera"),
        "expand": entity_id(hass, "button", "glance_expand_camera"),
    }


def sent(fake_bridge):
    return [c for c in fake_bridge.commands if c["command"] not in ("get_state", "diagnostics")]


async def press(hass, button):
    await hass.services.async_call("button", "press", {"entity_id": button}, blocking=True)


async def test_nothing_on_screen(hass, tv):
    state = hass.states.get(tv["sensor"])
    assert state.state == "none"
    assert state.attributes["options"] == ["none", "passive", "interactive", "fullscreen"]
    assert state.attributes["overlay_id"] is None and state.attributes["queued"] == 0
    assert hass.states.get(tv["dismiss"]).state == STATE_UNAVAILABLE
    assert hass.states.get(tv["expand"]).state == STATE_UNAVAILABLE
    entry = er.async_get(hass).async_get(tv["dismiss"])
    assert entry.unique_id == f"{DEVICE_ID}_glance_dismiss_camera"
    assert entry.translation_key == "glance_dismiss_camera"


async def test_a_camera_on_screen_can_be_dismissed_or_expanded(hass, fake_bridge, entry, tv):
    await push(hass, fake_bridge, entry, components={"glance": on_screen(key="doorbell")})
    state = hass.states.get(tv["sensor"])
    assert state.state == "passive"
    assert state.attributes["key"] == "doorbell"
    assert state.attributes["camera"] == "camera.front_door"
    assert state.attributes["content_type"] == "camera"
    assert state.attributes["expires_at"] is None  # until dismissed
    fake_bridge.commands.clear()
    await press(hass, tv["expand"])
    await press(hass, tv["dismiss"])
    assert sent(fake_bridge) == [
        {"command": "glance_expand", "overlay_id": "t-1"},
        {"command": "glance_dismiss", "overlay_id": "t-1"},
    ]


async def test_an_expanded_or_fixed_camera_cannot_be_expanded(hass, fake_bridge, entry, tv):
    expanded = on_screen(presentation="fullscreen")
    expanded["state"] = "fullscreen"
    await push(hass, fake_bridge, entry, components={"glance": expanded})
    assert hass.states.get(tv["sensor"]).state == "fullscreen"
    assert hass.states.get(tv["expand"]).state == STATE_UNAVAILABLE
    assert hass.states.get(tv["dismiss"]).state != STATE_UNAVAILABLE
    await push(hass, fake_bridge, entry, components={"glance": on_screen(expandable=False)})
    assert hass.states.get(tv["expand"]).state == STATE_UNAVAILABLE


async def test_other_overlays_are_reported_but_not_dismissed_by_the_camera_button(
    hass, fake_bridge, entry, tv
):
    notification = glance(
        state="interactive",
        active={
            "overlay_id": "t-2",
            "key": None,
            "content_type": "notification",
            "presentation": "interactive",
        },
        queued=1,
    )
    await push(hass, fake_bridge, entry, components={"glance": notification})
    state = hass.states.get(tv["sensor"])
    assert (state.state, state.attributes["content_type"], state.attributes["queued"]) == (
        "interactive",
        "notification",
        1,
    )
    assert hass.states.get(tv["dismiss"]).state == STATE_UNAVAILABLE
    await push(hass, fake_bridge, entry, components={"glance": glance(state="sleeping")})
    assert hass.states.get(tv["sensor"]).state == STATE_UNKNOWN


async def test_a_press_after_the_camera_went_sends_nothing(hass, fake_bridge, entry, tv):
    await push(hass, fake_bridge, entry, components={"glance": on_screen()})
    button = hass.data["entity_components"]["button"].get_entity(tv["dismiss"])
    # The overlay timed out between the state the person saw and the press.
    entry.runtime_data.data["components"]["glance"] = glance()
    fake_bridge.commands.clear()
    await button.async_press()
    assert sent(fake_bridge) == []


async def test_a_refused_press_is_an_error(hass, fake_bridge, entry, tv):
    await push(hass, fake_bridge, entry, components={"glance": on_screen()})
    fake_bridge.results["glance_expand"] = Failure("invalid_request")
    with pytest.raises(HomeAssistantError) as caught:
        await press(hass, tv["expand"])
    assert caught.value.translation_placeholders == {"code": "invalid_request"}


async def test_the_last_dismissal_and_restart_and_offline(hass, fake_bridge, entry, tv):
    last = {"overlay_id": "t-1", "key": "doorbell", "content_type": "camera", "camera": "camera.front_door"}
    last |= {"reason": "user", "at": 1765281600}
    await push(hass, fake_bridge, entry, components={"glance": glance(last_dismissed=last)})
    state = hass.states.get(tv["sensor"])
    assert state.attributes["last_dismissed_reason"] == "user"
    assert state.attributes["last_dismissed_key"] == "doorbell"
    assert state.attributes["last_dismissed_at"] == "2025-12-09T12:00:00+00:00"

    # Offline: unavailable. Back: what the television reports then, not what was before.
    fake_bridge.state = snapshot(components={"glance": on_screen(key="doorbell")})
    await fake_bridge.drop()
    await fake_bridge.until_disconnected()
    await hass.async_block_till_done()
    for entity in tv.values():
        assert hass.states.get(entity).state == STATE_UNAVAILABLE
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(tv["sensor"]).state == "passive"
    assert hass.states.get(tv["dismiss"]).state != STATE_UNAVAILABLE

    # Restart of Home Assistant: the first snapshot is the truth.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(tv["sensor"]).state == "passive"


async def test_without_glance_there_are_no_overlay_entities(hass, fake_bridge, entry, caplog):
    await setup(hass, entry)  # the bridge's default snapshot: an older bridge without components
    registry = er.async_get(hass)
    for domain, key in (("sensor", "glance_overlay"), ("button", "glance_dismiss_camera")):
        assert registry.async_get_entity_id(domain, DOMAIN, f"{DEVICE_ID}_{key}") is None
    assert "Error" not in caplog.text and "Traceback" not in caplog.text


async def test_dismissal_reasons_reach_the_event_entity_and_the_bus(hass, fake_bridge, entry, tv):
    fired = async_capture_events(hass, coordinator_module.EVENT)
    data = {
        "overlay_id": "t-1",
        "key": "doorbell",
        "content_type": "camera",
        "presentation": "passive",
        "camera": "camera.front_door",
        "experience": None,
        "reason": "user",
    }
    await fake_bridge.send_text(json.dumps({"type": "event", "event": "overlay_dismissed", "data": data}))
    await push(hass, fake_bridge, entry)  # frames arrive in order: the event came first
    events = hass.states.get(entity_id(hass, "event", "glance_events"))
    assert events.attributes["event_type"] == "overlay_dismissed"
    assert events.attributes["reason"] == "user" and events.attributes["key"] == "doorbell"
    assert fired[-1].data["type"] == "overlay_dismissed" and fired[-1].data["reason"] == "user"

    for name in ("overlay_updated", "overlay_hidden"):
        frame = {"type": "event", "event": name, "data": {**data, "reason": "preempted"}}
        await fake_bridge.send_text(json.dumps(frame))
        await push(hass, fake_bridge, entry)
        assert hass.states.get(entity_id(hass, "event", "glance_events")).attributes["event_type"] == name


async def call(hass, action, **data):
    await hass.services.async_call(DOMAIN, action, data, blocking=True)


async def test_actions_by_key_with_an_older_bridge(hass, fake_bridge, entry, tv):
    await push(hass, fake_bridge, entry, components={"glance": on_screen(key="doorbell")})
    fake_bridge.commands.clear()
    await call(hass, "minimize_overlay", key="doorbell")
    await call(hass, "dismiss_overlay", key="doorbell")
    assert sent(fake_bridge) == [
        {"command": "glance_minimize", "overlay_id": "t-1"},
        {"command": "glance_dismiss", "overlay_id": "t-1"},
    ]
    # Another automation's overlay is left alone; a dismiss of nothing is not an error.
    await push(hass, fake_bridge, entry, components={"glance": on_screen(key="camera_on_screen")})
    fake_bridge.commands.clear()
    await call(hass, "dismiss_overlay", key="doorbell")
    assert sent(fake_bridge) == []
    with pytest.raises(HomeAssistantError) as caught:
        await call(hass, "expand_overlay", key="doorbell")
    assert caught.value.translation_placeholders == {"code": "not_found"}


async def test_actions_by_key_with_a_newer_bridge(hass, fake_bridge, entry, tv):
    await push(hass, fake_bridge, entry, features=LIFECYCLE, components={"glance": glance()})
    fake_bridge.commands.clear()
    await call(hass, "expand_overlay", key="doorbell")
    fake_bridge.results["glance_dismiss"] = Failure("not_found")
    await call(hass, "dismiss_overlay", key="doorbell")  # gone already: fine
    assert sent(fake_bridge) == [
        {"command": "glance_expand", "key": "doorbell"},
        {"command": "glance_dismiss", "key": "doorbell"},
    ]
    with pytest.raises(HomeAssistantError):
        await call(hass, "dismiss_overlay", overlay_id="t-9")  # an id that is gone is still an error
    fake_bridge.results["glance_dismiss"] = Failure("busy")
    with pytest.raises(HomeAssistantError):
        await call(hass, "dismiss_overlay", key="doorbell")


async def test_a_key_and_an_overlay_id_together_are_refused(hass, tv):
    with pytest.raises(vol.Invalid):
        await call(hass, "dismiss_overlay", key="doorbell", overlay_id="t-1")
    with pytest.raises(vol.Invalid):
        await call(hass, "dismiss_overlay", key="doorbell", all=True)
    with pytest.raises(vol.Invalid):
        await call(hass, "expand_overlay", key="Not A Key")


async def test_show_until_dismissed(hass, fake_bridge, entry, tv):
    fake_bridge.results["glance_show"] = {"overlay_id": "t-1"}
    fake_bridge.commands.clear()
    await call(hass, "show_overlay", notification={"title": "Doorbell"}, duration=0, key="doorbell")
    assert sent(fake_bridge)[0]["duration"] == 0


async def test_the_camera_select_uses_the_duration_option(hass, fake_bridge, entry, cameras):
    hass.config_entries.async_update_entry(entry, options={"camera_duration": 0})
    fake_bridge.state = snapshot(components={"glance": glance()})
    fake_bridge.results["glance_show"] = {"overlay_id": "t-1"}
    await setup(hass, entry)
    fake_bridge.commands.clear()
    select = entity_id(hass, "select", "glance_camera")
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select, "option": "Front door"}, blocking=True
    )
    (show,) = sent(fake_bridge)
    assert show["duration"] == 0 and show["key"] == "camera_on_screen"


@pytest.fixture
def cameras(hass, monkeypatch):
    hass.states.async_set("camera.front_door", "idle", {"friendly_name": "Front door"})
    hass.config.internal_url = "http://ha.local:8123"

    async def sources(hass_, base, entity, expires):
        return [{"kind": "snapshot", "url": f"{base}/api/camera_proxy/{entity}?authSig=x"}]

    monkeypatch.setattr(camera_sources, "camera_sources", sources)
