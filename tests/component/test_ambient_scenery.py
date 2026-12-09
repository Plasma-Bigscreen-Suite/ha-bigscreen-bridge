"""Ambient's scenery (photos or moving footage) and its footage, against the stand-in bridge."""

import pytest
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import Failure
from ..snapshots import snapshot
from . import entity_id, push, setup, unload

OLDER = {"component": "ambient", "state": "idle", "enabled": True, "source": "scenic", "style": "pan"}
NEWER = {
    **OLDER,
    "scenery": "motion",
    "footage": {"available": True, "scene": "coast", "offline": ["coast", "forest"]},
}


def enable(hass, key):
    registry = er.async_get(hass)
    registry.async_update_entity(entity_id(hass, "sensor", key), disabled_by=None)


async def test_scenery_and_footage_follow_ambient(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(components={"ambient": NEWER})
    fake_bridge.results["ambient_configure"] = {}
    await setup(hass, entry)
    enable(hass, "ambient_footage")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    scenery = entity_id(hass, "select", "ambient_scenery")
    state = hass.states.get(scenery)
    assert state.state == "motion"
    assert state.attributes["options"] == ["photos", "motion"]
    footage = hass.states.get(entity_id(hass, "sensor", "ambient_footage"))
    assert footage.state == "coast"
    assert footage.attributes["available"] is True
    assert footage.attributes["offline"] == ["coast", "forest"]

    await hass.services.async_call(
        "select", "select_option", {"entity_id": scenery, "option": "photos"}, blocking=True
    )
    assert fake_bridge.commands[-1] == {"command": "ambient_configure", "scenery": "photos"}
    await hass.services.async_call(DOMAIN, "configure_ambient", {"scenery": "motion"}, blocking=True)
    assert fake_bridge.commands[-1] == {"command": "ambient_configure", "scenery": "motion"}

    # Photos: no scene is shown.
    await push(
        hass,
        fake_bridge,
        entry,
        components={"ambient": {**NEWER, "footage": {**NEWER["footage"], "scene": None}}},
    )
    assert hass.states.get(entity_id(hass, "sensor", "ambient_footage")).state == STATE_UNKNOWN
    await unload(hass, entry)


async def test_an_older_ambient_has_neither(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(components={"ambient": OLDER})
    fake_bridge.results["ambient_configure"] = Failure("invalid_request", "unknown key scenery")
    await setup(hass, entry)
    enable(hass, "ambient_footage")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id(hass, "select", "ambient_scenery")).state == STATE_UNAVAILABLE
    assert hass.states.get(entity_id(hass, "sensor", "ambient_footage")).state == STATE_UNAVAILABLE
    # The action cannot know Ambient's version: the refusal is a translated error.
    with pytest.raises(HomeAssistantError) as caught:
        await hass.services.async_call(DOMAIN, "configure_ambient", {"scenery": "motion"}, blocking=True)
    assert caught.value.translation_key == "command_failed"
    assert caught.value.translation_placeholders == {"code": "invalid_request"}
    await unload(hass, entry)
