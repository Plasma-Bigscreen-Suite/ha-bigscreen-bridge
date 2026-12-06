"""LedFx playing or paused, and pausing music for video, through the bridge."""

from homeassistant.components.switch import SwitchEntity

from . import components
from .entity import BridgeEntity, light_sections


class LedFxPlaying(BridgeEntity, SwitchEntity):
    _attr_icon = "mdi:play-pause"

    def __init__(self, coordinator):
        super().__init__(coordinator, "ledfx_playing", "LedFx")

    @property
    def available(self):
        return super().available and bool(self.lights("ledfx").get("available"))

    @property
    def is_on(self):
        return not self.lights("ledfx").get("paused")

    async def async_turn_on(self, **kwargs):
        await self.coordinator.command("ledfx_pause", paused=False)

    async def async_turn_off(self, **kwargs):
        await self.coordinator.command("ledfx_pause", paused=True)


class MusicAutoPause(BridgeEntity, SwitchEntity):
    """On: the bridge pauses Sendspin's music when another app starts playing."""

    _attr_icon = "mdi:music-off"

    def __init__(self, coordinator):
        super().__init__(coordinator, "music_auto_pause", "Pause music for video")

    @property
    def _enabled(self):
        return (self.coordinator.data.get("sendspin") or {}).get("auto_pause")

    @property
    def available(self):
        return super().available and isinstance(self._enabled, bool)

    @property
    def is_on(self):
        return self._enabled

    async def async_turn_on(self, **kwargs):
        await self.coordinator.command("set_music_auto_pause", enabled=True)

    async def async_turn_off(self, **kwargs):
        await self.coordinator.command("set_music_auto_pause", enabled=False)


def entities(coordinator):
    found = [LedFxPlaying(coordinator)] if "ledfx" in light_sections(coordinator) else []
    if isinstance((coordinator.data.get("sendspin") or {}).get("auto_pause"), bool):
        found.append(MusicAutoPause(coordinator))
    return found


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(entities(entry.runtime_data))
    components.async_add_when_present(entry, entry.runtime_data, async_add_entities, components.switches)
