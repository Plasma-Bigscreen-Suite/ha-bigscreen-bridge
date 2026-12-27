"""Settings → Devices & services → Download diagnostics: the bridge's own report, never the token.

The options name the Home Assistant address and cameras the television may use, the sources of the
live cards and the owner's names for channels; all are redacted, and so is the camera Glance reports
on screen.
"""

from homeassistant.components.diagnostics import async_redact_data

from .live import OPTION

PRIVATE = {"television_url", "television_cameras", "channel_aliases", *OPTION.values()}


async def async_get_config_entry_diagnostics(hass, entry):
    coordinator = entry.runtime_data
    await coordinator.refresh_diagnostics()
    return {
        "entry": async_redact_data(dict(entry.data), {"token"}),
        "options": async_redact_data(dict(entry.options), PRIVATE),
        "state": async_redact_data(coordinator.data, {"camera"}),
        "bridge_diagnostics": coordinator.diagnostics,
    }
