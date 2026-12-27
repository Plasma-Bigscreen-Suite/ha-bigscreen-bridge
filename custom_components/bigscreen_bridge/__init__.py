"""Native Bigscreen Bridge integration."""

from homeassistant.const import Platform
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir

from . import address, references, services, timers
from .const import DOMAIN
from .coordinator import BridgeCoordinator

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.MEDIA_PLAYER,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.LIGHT,
    Platform.SCENE,
    Platform.BUTTON,
    Platform.SELECT,
    Platform.NUMBER,
    Platform.EVENT,
    Platform.UPDATE,
]


async def async_setup(hass, config):
    """The actions exist once, whatever number of televisions is set up."""
    services.async_register(hass)
    timers.async_setup(hass)
    return True


async def async_setup_entry(hass, entry):
    coordinator = BridgeCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await coordinator.async_close()
        raise
    timers.async_setup_entry(hass, entry, coordinator)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_reload_entry(hass, entry):
    # The coordinator records the TLS upgrade it made itself; it needs no reload for that.
    applied = getattr(getattr(entry, "runtime_data", None), "applied", None)
    if (dict(entry.data), dict(entry.options)) != applied:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        references.store(hass).forget(entry.entry_id)
        await entry.runtime_data.async_close()
        return True
    return False


async def async_remove_entry(hass, entry):
    """A removed television leaves none of its repair issues behind."""
    for kind in (address.ISSUE, address.MISMATCH, address.UNAVAILABLE):
        ir.async_delete_issue(hass, DOMAIN, address.issue_id(entry.entry_id, kind))
