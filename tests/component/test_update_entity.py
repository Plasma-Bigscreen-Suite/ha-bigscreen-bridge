"""The bridge's update entity in a real Home Assistant against the stand-in bridge."""

import pytest
from homeassistant.components.update import ATTR_IN_PROGRESS, ATTR_INSTALLED_VERSION, ATTR_LATEST_VERSION
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.diagnostics import async_get_config_entry_diagnostics

from ..fake_bridge import DEVICE_ID, Failure
from ..snapshots import UPDATE, snapshot
from . import entity_id, push, setup, unload


def update_entity(hass):
    return er.async_get(hass).async_get_entity_id("update", DOMAIN, f"{DEVICE_ID}_bridge_update")


async def test_an_available_update_and_install(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(update=UPDATE)
    fake_bridge.results["update_install"] = {"started": True, "installed": "0.5.0", "version": "0.5.1"}
    await setup(hass, entry)
    update = entity_id(hass, "update", "bridge_update")
    assert update == "update.living_room_tv_bridge"
    state = hass.states.get(update)
    assert state.state == STATE_ON
    assert state.attributes[ATTR_INSTALLED_VERSION] == "0.5.0"
    assert state.attributes[ATTR_LATEST_VERSION] == "0.5.1"
    assert state.attributes["release_url"] == UPDATE["release_url"]
    assert state.attributes["title"] == "Bigscreen Bridge"
    assert state.attributes[ATTR_IN_PROGRESS] is False

    # Install is the confirmation: the bridge is told to go ahead even if something plays.
    await hass.services.async_call("update", "install", {"entity_id": update}, blocking=True)
    assert {"command": "update_install", "even_if_playing": True} in fake_bridge.commands
    await push(hass, fake_bridge, entry, update={**UPDATE, "running": True, "phase": "installing"})
    assert hass.states.get(update).attributes[ATTR_IN_PROGRESS] is True
    done = {
        **UPDATE,
        "installed": "0.5.1",
        "available": False,
        "last_result": {"outcome": "updated", "version": "0.5.1", "message": "Updated 0.5.0 -> 0.5.1"},
    }
    await push(hass, fake_bridge, entry, update=done)
    assert hass.states.get(update).state == STATE_OFF
    await unload(hass, entry)


async def test_check_for_updates_asks_the_bridge(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(update={**UPDATE, "latest": None, "available": None, "checked_at": None})
    fake_bridge.results["update_check"] = UPDATE
    await setup(hass, entry)
    update = entity_id(hass, "update", "bridge_update")
    assert hass.states.get(update).state == STATE_UNKNOWN, "not checked yet is not up to date"
    await hass.services.async_call("homeassistant", "update_entity", {"entity_id": update}, blocking=True)
    assert {"command": "update_check"} in fake_bridge.commands
    await unload(hass, entry)


async def test_only_the_newest_release_and_refusals_are_explained(hass, fake_bridge, entry, caplog):
    fake_bridge.state = snapshot(update=UPDATE)
    fake_bridge.results["update_install"] = Failure("busy", "An update is already running")
    fake_bridge.results["update_check"] = Failure(
        "unavailable", "Could not check for updates: GitHub unreachable"
    )
    await setup(hass, entry)
    update = entity_id(hass, "update", "bridge_update")
    with pytest.raises(HomeAssistantError) as caught:
        await hass.services.async_call(
            "update", "install", {"entity_id": update, "version": "0.4.0"}, blocking=True
        )
    assert caught.value.translation_key == "specific_version_not_supported"  # Home Assistant's own
    assert not any(c["command"] == "update_install" for c in fake_bridge.commands)
    with pytest.raises(HomeAssistantError) as caught:
        await hass.services.async_call("update", "install", {"entity_id": update}, blocking=True)
    assert caught.value.translation_key == "update_refused"
    assert caught.value.translation_placeholders == {
        "code": "busy",
        "message": "An update is already running",
    }
    # A failed check is one warning, not an error with a traceback; the state is read again.
    commands = len(fake_bridge.commands)
    await hass.services.async_call("homeassistant", "update_entity", {"entity_id": update}, blocking=True)
    assert fake_bridge.commands[commands:] == [{"command": "update_check"}, {"command": "get_state"}]
    assert "Living room TV could not check for updates: Could not check for updates: GitHub unreachable" in (
        caplog.text
    )
    assert not [r for r in caplog.records if r.levelname == "ERROR" and "update" in r.getMessage()]
    await unload(hass, entry)


async def test_the_last_failure_is_the_release_summary(hass, fake_bridge, entry):
    failed = {"outcome": "rolled_back", "message": "Update to 0.5.1 failed (x); rolled back to 0.5.0"}
    fake_bridge.state = snapshot(update={**UPDATE, "last_result": failed})
    await setup(hass, entry)
    state = hass.states.get(entity_id(hass, "update", "bridge_update"))
    assert state.attributes["release_summary"] == failed["message"]
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["state"]["update"]["last_result"] == failed
    await unload(hass, entry)


async def test_an_older_bridge_has_no_update_entity_and_is_never_asked(hass, fake_bridge, entry, caplog):
    await setup(hass, entry)
    assert update_entity(hass) is None
    assert not any(c["command"].startswith("update_") for c in fake_bridge.commands)
    assert not [r for r in caplog.records if r.name.endswith("bigscreen_bridge.update")]

    # The bridge updates itself to a version that reports updates: the entity appears, once.
    await push(hass, fake_bridge, entry, update=UPDATE)
    update = entity_id(hass, "update", "bridge_update")
    assert hass.states.get(update).state == STATE_ON
    await push(hass, fake_bridge, entry, update={**UPDATE, "latest": "0.5.2"})
    assert len([e for e in er.async_get(hass).entities.values() if e.domain == "update"]) == 1

    # And back to a bridge without it: unavailable, not an error.
    fake_bridge.state.pop("update")
    await push(hass, fake_bridge, entry)
    assert hass.states.get(update).state == STATE_UNAVAILABLE
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR") and "update" in r.name]
    await unload(hass, entry)


async def test_odd_values_are_not_shown(hass, fake_bridge, entry):
    odd = {**UPDATE, "installed": "unknown", "release_url": "https://example.org/x", "latest": 5}
    fake_bridge.state = snapshot(update=odd)
    await setup(hass, entry)
    state = hass.states.get(entity_id(hass, "update", "bridge_update"))
    assert state.attributes[ATTR_INSTALLED_VERSION] is None and state.attributes[ATTR_LATEST_VERSION] is None
    assert state.attributes["release_url"] is None
    await unload(hass, entry)
