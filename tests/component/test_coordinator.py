"""The coordinator: pushed state, reconnects, polling, diagnostics, events and commands."""

import json
from datetime import timedelta
from unittest.mock import Mock

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events, async_fire_time_changed

from custom_components.bigscreen_bridge import coordinator as coordinator_module
from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.diagnostics import async_get_config_entry_diagnostics

from ..fake_bridge import DEVICE_ID, TOKEN, Failure
from ..snapshots import DIAGNOSTICS
from . import push


def state_of(hass, domain, key):
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{DEVICE_ID}_{key}")
    return hass.states.get(entity_id)


async def test_pushed_state_updates_entities_at_once(hass, fake_bridge, setup_entry):
    assert state_of(hass, "media_player", "active").attributes.get("source") is None
    await push(hass, fake_bridge, setup_entry, active_app="stremio")
    assert state_of(hass, "media_player", "active").attributes["source"] == "Stremio TV"


async def test_a_dropped_connection_marks_entities_unavailable_and_reconnects(hass, fake_bridge, setup_entry):
    await fake_bridge.drop()
    await setup_entry.runtime_data.client.reader  # the client has seen the connection go
    await hass.async_block_till_done()
    assert state_of(hass, "media_player", "active").state == STATE_UNAVAILABLE

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=16))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert state_of(hass, "media_player", "active").state != STATE_UNAVAILABLE
    assert fake_bridge.connections == 2


async def test_polling_reads_state_and_refreshes_diagnostics_every_30_seconds(
    hass, fake_bridge, setup_entry, monkeypatch
):
    coordinator = setup_entry.runtime_data
    now = coordinator.diagnostics_at
    monkeypatch.setattr(coordinator_module.time, "monotonic", lambda: now + 10)
    fake_bridge.commands.clear()
    await coordinator.async_refresh()
    assert fake_bridge.commands == [{"command": "get_state"}]

    monkeypatch.setattr(coordinator_module.time, "monotonic", lambda: now + 31)
    fake_bridge.commands.clear()
    await coordinator.async_refresh()
    assert fake_bridge.commands == [{"command": "get_state"}, {"command": "diagnostics"}]
    assert coordinator.diagnostics_at == now + 31


async def test_an_older_bridge_without_diagnostics_has_none(hass, fake_bridge, setup_entry):
    coordinator = setup_entry.runtime_data
    assert coordinator.diagnostics == DIAGNOSTICS
    fake_bridge.results["diagnostics"] = Failure("busy")
    await coordinator.refresh_diagnostics()
    assert coordinator.diagnostics == DIAGNOSTICS  # a passing failure keeps what was read

    fake_bridge.results["diagnostics"] = Failure("unsupported")
    await coordinator.refresh_diagnostics()
    assert coordinator.diagnostics is None
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    assert state_of(hass, "sensor", "version").state == "unknown"


async def test_a_different_device_at_the_address_fails_the_update(hass, fake_bridge, setup_entry):
    coordinator = setup_entry.runtime_data
    fake_bridge.state["device_id"] = "other"
    await fake_bridge.drop()
    await coordinator.client.reader
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert "Device identity changed" in str(coordinator.last_exception)
    await fake_bridge.until_disconnected()


async def test_command_errors_become_home_assistant_errors(hass, fake_bridge, setup_entry):
    coordinator = setup_entry.runtime_data
    fake_bridge.results["focus"] = Failure("not_installed", "Stremio TV is not installed")
    with pytest.raises(HomeAssistantError, match="Stremio TV is not installed"):
        await coordinator.command("focus", app="stremio")
    fake_bridge.results["focus"] = {"focused": True}
    assert await coordinator.command("focus", app="stremio") == {"focused": True}


async def test_bridge_events_reach_the_event_bus_and_listeners(hass, fake_bridge, setup_entry, caplog):
    coordinator = setup_entry.runtime_data
    fired = async_capture_events(hass, coordinator_module.EVENT)
    heard = []

    def broken(name, data):
        raise RuntimeError("entity bug")

    remove = coordinator.async_add_event_listener(lambda name, data: heard.append((name, data)))
    coordinator.async_add_event_listener(broken)

    frame = {
        "type": "event",
        "event": "ambient_started",
        "data": {"source": "scenic"},
        "at": "2026-12-06T10:00Z",
    }
    coordinator._event(frame)
    await hass.async_block_till_done()
    assert [e.data for e in fired] == [
        {"source": "scenic", "bridge_id": DEVICE_ID, "type": "ambient_started", "at": "2026-12-06T10:00Z"}
    ]
    assert heard == [("ambient_started", {"source": "scenic"})]
    assert "Event listener failed: RuntimeError" in caplog.text

    remove()
    remove()  # removing twice is harmless
    coordinator._event({"type": "event", "event": "ambient_stopped", "data": {}})
    coordinator._event({"type": "event", "event": 5, "data": {}})
    coordinator._event({"type": "event", "event": "ambient_stopped", "data": "x"})
    await hass.async_block_till_done()
    assert len(fired) == 2
    assert heard == [("ambient_started", {"source": "scenic"})]


async def test_events_arrive_over_the_connection(hass, fake_bridge, setup_entry):
    fired = async_capture_events(hass, coordinator_module.EVENT)
    await fake_bridge.send_text(json.dumps({"type": "event", "event": "assist_activated", "data": {}}))
    await push(hass, fake_bridge, setup_entry)  # frames arrive in order: the event came first
    assert [e.data["type"] for e in fired] == ["assist_activated"]


@pytest.mark.parametrize(
    "data",
    [
        {"command": "dismiss", "arguments": {}},
        {"command": "show", "arguments": "camera.door"},
        {"command": "show", "arguments": {"content": {"type": "text", "text": "hi"}}},
        {"command": "show", "arguments": {"content": {"type": "camera", "entity": "camera.door"}}},
        {"command": "open", "arguments": {"experience": "camera", "params": {"entity": "camera.door"}}},
    ],
)
async def test_a_camera_request_from_the_television_is_refused_unless_allowed(
    hass, fake_bridge, setup_entry, caplog, data
):
    coordinator = setup_entry.runtime_data
    fake_bridge.commands.clear()
    coordinator._event({"type": "event", "event": "glance_request", "data": data})
    await hass.async_block_till_done()
    assert fake_bridge.commands == []
    refused = isinstance(data["arguments"], dict) and data["command"] in ("show", "open")
    assert ("Refused a camera request" in caplog.text) is refused


async def test_diagnostics_redact_the_token_and_the_options(hass, fake_bridge, setup_entry):
    hass.config_entries.async_update_entry(
        setup_entry, options={"television_url": "http://ha.local:8123", "television_cameras": ["camera.door"]}
    )
    await hass.async_block_till_done()
    result = await async_get_config_entry_diagnostics(hass, setup_entry)
    assert result["entry"] == {"url": fake_bridge.url, "token": "**REDACTED**"}
    assert result["options"] == {"television_url": "**REDACTED**", "television_cameras": "**REDACTED**"}
    assert result["state"] == fake_bridge.state
    assert result["bridge_diagnostics"] == DIAGNOSTICS
    assert TOKEN not in json.dumps(result)
    assert fake_bridge.commands[-1] == {"command": "diagnostics"}


async def test_disconnect_while_closing_is_not_an_error(hass, fake_bridge, setup_entry):
    coordinator = setup_entry.runtime_data
    coordinator.async_set_update_error = Mock()
    coordinator.closing = True
    coordinator._disconnected()
    coordinator.async_set_update_error.assert_not_called()
    coordinator.closing = False
    coordinator._disconnected()
    coordinator.async_set_update_error.assert_called_once()
