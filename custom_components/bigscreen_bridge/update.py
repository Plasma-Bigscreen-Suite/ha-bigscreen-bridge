"""The bridge's own updates as Home Assistant's `update` entity.

The bridge reports its updater in the snapshot key `update` (bridge `docs/protocol.md`, Updates).
An older bridge has no such key: then there is no entity, and nothing is ever sent. The entity
appears once a bridge that reports updates connects, and is unavailable while the key is missing.

Install sends `update_install` with `even_if_playing`: pressing Install is the confirmation. The
bridge installs the newest release on its configured channel with its own updater; nothing here
chooses a version. Checking for updates (`homeassistant.update_entity`, "Check for updates")
sends `update_check`, which the bridge answers from its cache when asked twice within a minute.
"""

import logging

import aiohttp
from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.exceptions import HomeAssistantError

from .client import BridgeClientError
from .const import DOMAIN
from .entity import BridgeEntity

LOGGER = logging.getLogger(__name__)
KEY = "bridge_update"
SUMMARY_LIMIT = 255  # what Home Assistant keeps of a release summary


def reported(coordinator):
    """The bridge's `update` object, or None from a bridge that does not report updates."""
    update = (coordinator.data or {}).get("update")
    return update if isinstance(update, dict) else None


def summary(update):
    """The last failure in words, for the update dialog; None when there is nothing to say."""
    last = update.get("last_result") if isinstance(update.get("last_result"), dict) else {}
    if last.get("outcome") in ("rolled_back", "failed", "postponed", "skipped"):
        text = last.get("message") or f"The last update ended: {last['outcome']}"
    elif update.get("check_error"):
        text = f"The last check failed: {update['check_error']}"
    else:
        return None
    return str(text)[:SUMMARY_LIMIT]


class BridgeUpdate(BridgeEntity, UpdateEntity):
    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
    _attr_translation_key = KEY
    _attr_title = "Bigscreen Bridge"

    def __init__(self, coordinator):
        super().__init__(coordinator, KEY, None)

    @property
    def _update(self):
        return reported(self.coordinator) or {}

    @property
    def available(self):
        return super().available and reported(self.coordinator) is not None

    @property
    def installed_version(self):
        version = self._update.get("installed")
        return version if isinstance(version, str) and version != "unknown" else None

    @property
    def latest_version(self):
        """The newest release on the bridge's channel; None (state unknown) until it has checked."""
        latest = self._update.get("latest")
        return latest if isinstance(latest, str) else None

    @property
    def in_progress(self):
        return self._update.get("running") is True

    @property
    def release_url(self):
        url = self._update.get("release_url")
        return url if isinstance(url, str) and url.startswith("https://github.com/") else None

    @property
    def release_summary(self):
        return summary(self._update)

    async def _send(self, command, **arguments):
        try:
            return await self.coordinator.client.command(command, **arguments)
        except (BridgeClientError, aiohttp.ClientError, TimeoutError) as exc:
            code = getattr(exc, "code", None) or "unavailable"
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="update_refused",
                translation_placeholders={"code": code, "message": str(exc)},
            ) from exc

    async def async_install(self, version, backup, **kwargs):
        # No SPECIFIC_VERSION feature: Home Assistant refuses a chosen version before this runs.
        await self._send("update_install", even_if_playing=True)
        await self.coordinator.async_request_refresh()

    async def async_update(self):
        """Check for updates: the bridge asks GitHub, then the state is read again.

        Home Assistant only logs what this raises, with a traceback; a failed check is one warning
        line instead, and the bridge's `check_error` shows it in the release summary.
        """
        try:
            await self._send("update_check")
        except HomeAssistantError as exc:
            LOGGER.warning(
                "%s could not check for updates: %s", self.coordinator.data.get("name"), exc.__cause__
            )
        await super().async_update()


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    added = False

    def add():
        nonlocal added
        if not added and reported(coordinator) is not None:
            added = True
            async_add_entities([BridgeUpdate(coordinator)])

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))
