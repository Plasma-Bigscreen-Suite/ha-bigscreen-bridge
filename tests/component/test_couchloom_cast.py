"""Couchloom Cast as a bridge component, against the stand-in bridge: entities, actions, privacy."""

import pytest
import voluptuous as vol
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import Failure
from ..snapshots import snapshot
from . import entity_id, push, setup, unload

PLAYING = {
    "private": False,
    "status": "playing",
    "media_type": "youtube_video",
    "player": "vacuumtube",
    "live": False,
    "duration": 2707.0,
    "sender_role": "device",
    "title": "Alpine Light",
    "source": "YouTube",
}
CAST = {
    "protocol": 1,
    "component": "cast",
    "version": "0.1.0",
    "ready": True,
    "state": "playing",
    "enabled": True,
    "capabilities": ["get_state", "send", "enqueue", "stop"],
    "now_playing": PLAYING,
    "queue_length": 3,
    "queue_paused": False,
    "controls": ["stop"],
    "volume_mode": "step",
    "cec": {"connected": True, "tv_power": "on", "active_source": True},
    "pending_requests": 0,
}


async def test_cast_entities_actions_and_no_second_media_player(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(components={"cast": CAST})
    fake_bridge.results["cast_send"] = {"command_id": "c-1", "status": "awaiting_approval", "action": "ask"}
    fake_bridge.results["cast_enqueue"] = {"command_id": "c-2", "status": "queued", "action": "queue"}
    fake_bridge.results["cast_stop"] = {}
    players_before = len(hass.states.async_entity_ids("media_player"))
    await setup(hass, entry)

    state = hass.states.get(entity_id(hass, "sensor", "cast_state"))
    assert state.state == "playing"
    assert state.attributes["title"] == "Alpine Light"
    assert state.attributes["player"] == "vacuumtube"
    assert state.attributes["controls"] == ["stop"]
    assert state.attributes["tv_power"] == "on"
    assert hass.states.get(entity_id(hass, "sensor", "cast_queue")).state == "3"
    assert hass.states.get(entity_id(hass, "binary_sensor", "cast_active")).state == "on"
    registry = er.async_get(hass)
    ours = [e for e in registry.entities.values() if e.config_entry_id == entry.entry_id]
    assert not any(e.domain == "media_player" and "cast" in e.unique_id for e in ours)
    assert len(hass.states.async_entity_ids("media_player")) >= players_before

    url = "https://www.youtube.com/watch?v=VIDEO_ID&t=734"
    await hass.services.async_call(DOMAIN, "cast_send", {"url": url, "start_time": 734}, blocking=True)
    assert fake_bridge.commands[-1] == {"command": "cast_send", "url": url, "start_time": 734}
    await hass.services.async_call(DOMAIN, "cast_enqueue", {"url": url}, blocking=True)
    assert fake_bridge.commands[-1] == {"command": "cast_enqueue", "url": url}
    await hass.services.async_call(
        "button", "press", {"entity_id": entity_id(hass, "button", "cast_stop")}, blocking=True
    )
    assert fake_bridge.commands[-1] == {"command": "cast_stop"}
    sent = len(fake_bridge.commands)

    # A state update never makes the integration send anything (no feedback loop).
    await push(hass, fake_bridge, entry, components={"cast": {**CAST, "state": "idle", "now_playing": None}})
    await push(hass, fake_bridge, entry, components={"cast": {**CAST, "queue_length": 4}})
    assert len(fake_bridge.commands) == sent
    await unload(hass, entry)


async def test_private_session_shows_nothing_but_that_it_is_private(hass, fake_bridge, entry):
    private = {**CAST, "now_playing": {"private": True, "status": "playing"}, "controls": []}
    fake_bridge.state = snapshot(components={"cast": private})
    await setup(hass, entry)
    state = hass.states.get(entity_id(hass, "sensor", "cast_state"))
    assert state.attributes["private"] is True
    assert state.attributes["title"] is None and state.attributes["player"] is None
    assert "Alpine" not in str(state.attributes)
    assert hass.states.get(entity_id(hass, "button", "cast_stop")).state == STATE_UNAVAILABLE
    await unload(hass, entry)


async def test_not_shared_means_unavailable(hass, fake_bridge, entry):
    off = {
        "protocol": 1,
        "component": "cast",
        "version": "0.1.0",
        "ready": False,
        "state": "idle",
        "enabled": False,
        "capabilities": ["get_state"],
    }
    fake_bridge.state = snapshot(components={"cast": off})
    fake_bridge.results["cast_enqueue"] = Failure("unsupported", "not allowed")
    await setup(hass, entry)
    keys = (("sensor", "cast_state"), ("sensor", "cast_queue"), ("binary_sensor", "cast_active"))
    for platform, key in keys:
        assert hass.states.get(entity_id(hass, platform, key)).state == STATE_UNAVAILABLE
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "cast_enqueue", {"url": "https://example.com/a"}, blocking=True
        )
    await unload(hass, entry)


@pytest.mark.parametrize(
    "data",
    [
        {"url": "file:///etc/passwd"},
        {"url": "https://user:pw@example.com/"},
        {"url": "https://example.com/", "action": "queue"},
        {"url": "https://example.com/", "start_time": -5},
        {},
    ],
)
async def test_bad_send_never_reaches_the_bridge(hass, fake_bridge, entry, data):
    fake_bridge.state = snapshot(components={"cast": CAST})
    await setup(hass, entry)
    sent = len(fake_bridge.commands)
    with pytest.raises(vol.Invalid):  # refused before anything is sent
        await hass.services.async_call(DOMAIN, "cast_send", data, blocking=True)
    assert len(fake_bridge.commands) == sent
    await unload(hass, entry)
