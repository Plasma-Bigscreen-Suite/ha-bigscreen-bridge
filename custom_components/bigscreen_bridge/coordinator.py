"""Push updates with periodic reconnect and identity verification."""

import logging
import time
from datetime import timedelta

import aiohttp
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .camera_sources import camera_objects, fill_sources
from .client import BridgeAuthError, BridgeClient, BridgeClientError
from .const import DOMAIN

DIAGNOSTICS_INTERVAL = 30  # seconds between reads of the bridge's diagnostics
EVENT = f"{DOMAIN}_event"
LOGGER = logging.getLogger(__name__)


class BridgeCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry):
        super().__init__(
            hass,
            LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=15),
        )
        self.entry = entry
        self.closing = False
        self.diagnostics = None  # the bridge's `diagnostics` reply; None until read or if unsupported
        self.diagnostics_at = 0.0
        self.event_listeners = []  # callables (event name, data) of the event entities
        self.sent_cameras = set()  # cameras sent to this television since the entry was loaded
        self.client = BridgeClient(
            async_get_clientsession(hass),
            entry.data["url"],
            entry.data["token"],
            self.async_set_updated_data,
            self._disconnected,
            self._event,
        )

    def async_add_event_listener(self, listener):
        """Call `listener(name, data)` for every bridge event; returns the function that removes it."""
        self.event_listeners.append(listener)

        def remove():
            if listener in self.event_listeners:
                self.event_listeners.remove(listener)

        return remove

    def _event(self, frame):
        """A bridge event: fired on the event bus as `bigscreen_bridge_event` and given to entities."""
        name, data = frame.get("event"), frame.get("data")
        if not isinstance(name, str) or not isinstance(data, dict):
            return
        if name == "glance_request":
            # A request for Home Assistant to answer, not something that happened.
            self.hass.async_create_task(self._glance_request(data))
            return
        self.hass.bus.async_fire(
            EVENT, {**data, "bridge_id": self.entry.unique_id, "type": name, "at": frame.get("at")}
        )
        for listener in list(self.event_listeners):
            try:
                listener(name, data)
            except Exception as exc:  # one entity must not drop the connection
                LOGGER.warning("Event listener failed: %s", type(exc).__name__)

    def _disconnected(self):
        if not self.closing:
            self.async_set_update_error(UpdateFailed("Bridge disconnected"))

    async def _async_update_data(self):
        try:
            if not self.client.ws or self.client.ws.closed:
                await self.client.close()
                self.client.on_disconnect = self._disconnected
                data = await self.client.connect()
                if data["device_id"] != self.entry.unique_id:
                    await self.client.close()
                    raise UpdateFailed("Device identity changed; configure this bridge separately")
                await self.refresh_diagnostics()
                return data
            data = await self.client.command("get_state")
            if time.monotonic() - self.diagnostics_at >= DIAGNOSTICS_INTERVAL:
                await self.refresh_diagnostics()
            return data
        except BridgeAuthError as exc:
            raise ConfigEntryAuthFailed(str(exc)) from exc
        except (BridgeClientError, aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise UpdateFailed(str(exc)) from exc

    async def _glance_request(self, data):
        """Answer a camera request made on the television, for cameras it may have.

        Allowed are cameras already sent to this television since the entry was loaded (to renew
        their signed URLs) and those listed in the `television_cameras` option. Anything else is
        refused without an answer, so a program on the TV cannot obtain any camera in the house.
        """
        command, arguments = data.get("command"), data.get("arguments")
        if command not in ("show", "open") or not isinstance(arguments, dict):
            return
        command = "glance_" + command
        wanted = {item["entity"] for item in camera_objects(command, arguments)}
        allowed = self.sent_cameras | set(self.entry.options.get("television_cameras", []))
        if not wanted or not wanted <= allowed:
            LOGGER.warning("Refused a camera request from the television for a camera it was not given")
            return
        try:
            filled, _ = await fill_sources(self.hass, self.entry, command, arguments)
            await self.client.command(command, **filled)
        except (HomeAssistantError, BridgeClientError, aiohttp.ClientError, TimeoutError) as exc:
            LOGGER.warning("Could not answer a camera request from the television: %s", type(exc).__name__)

    async def refresh_diagnostics(self):
        """Bridge status for the diagnostic entities; an older bridge without the command just has none."""
        self.diagnostics_at = time.monotonic()
        try:
            self.diagnostics = await self.client.command("diagnostics")
        except BridgeAuthError:
            raise
        except (BridgeClientError, aiohttp.ClientError, TimeoutError) as exc:
            if getattr(exc, "code", None) == "unsupported":
                self.diagnostics = None

    async def command(self, command, **kwargs):
        try:
            return await self.client.command(command, **kwargs)
        except (BridgeClientError, aiohttp.ClientError, TimeoutError) as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def async_close(self):
        self.closing = True
        await self.client.close()
