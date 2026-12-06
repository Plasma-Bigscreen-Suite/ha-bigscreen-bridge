"""The integration in a real Home Assistant against the stand-in bridge."""

import asyncio
import copy

from homeassistant.helpers import entity_registry as er

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import DEVICE_ID
from ..snapshots import LIGHTS


async def push(hass, fake_bridge, entry, **changes):
    """Send a new snapshot from the bridge and wait until Home Assistant has taken it in."""
    updated = asyncio.Event()
    remove = entry.runtime_data.async_add_listener(updated.set)
    try:
        await fake_bridge.push(**changes)
        async with asyncio.timeout(2):
            await updated.wait()
    finally:
        remove()
    await hass.async_block_till_done()


def entity_id(hass, domain, key):
    """The entity id of this television's entity with unique id `<device id>_<key>`."""
    found = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{DEVICE_ID}_{key}")
    assert found, key
    return found


async def setup(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def unload(hass, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def lights(**changes):
    """LIGHTS with `section.key` values replaced, e.g. lights(**{"hyperhdr.available": False})."""
    state = copy.deepcopy(LIGHTS)
    for path, value in changes.items():
        section, key = path.split(".")
        state[section][key] = value
    return state


def music_assistant(hass, player_id="local-ma-player"):
    """Register a Music Assistant player the way its integration does; returns its entity id."""
    return er.async_get(hass).async_get_or_create("media_player", "music_assistant", player_id).entity_id
