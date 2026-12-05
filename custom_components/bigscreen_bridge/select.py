"""Ambient's source, collection and style, and Assist's wake word mode."""

from . import components


async def async_setup_entry(hass, entry, async_add_entities):
    components.async_add_when_present(entry, entry.runtime_data, async_add_entities, components.selects)
