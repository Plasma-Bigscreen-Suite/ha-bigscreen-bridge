"""Buttons for Glance, Ambient and Assist commands, and for a camera on screen."""

from . import components, overlay


async def async_setup_entry(hass, entry, async_add_entities):
    components.async_add_when_present(entry, entry.runtime_data, async_add_entities, components.buttons)
    components.async_add_when_present(entry, entry.runtime_data, async_add_entities, overlay.buttons)
