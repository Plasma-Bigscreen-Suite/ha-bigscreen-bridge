"""Push updates with periodic reconnect and identity verification."""

import logging
import re
import time
from collections import deque
from datetime import timedelta

import aiohttp
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import address, playback
from .camera_sources import camera_objects, fill_sources
from .client import (
    BridgeAuthError,
    BridgeClient,
    BridgeClientError,
    BridgeIdentityError,
    secure_url,
    tls_offer,
)
from .const import DOMAIN

DIAGNOSTICS_INTERVAL = 30  # seconds between reads of the bridge's diagnostics
EVENT = f"{DOMAIN}_event"
SEEN = 64  # selections remembered by their request id, so a repeated one does nothing
REFERENCE = re.compile(r"[A-Za-z0-9_-]{22}")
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
        self.channels = None  # (until when, Flimmer's channels) of the latest lookup, see lookup.py
        self.selections = deque(maxlen=SEEN)  # request ids of the latest selections on the TV
        self.refused = False  # the TV's certificate changed: no more connections until paired again
        # The entry as this coordinator uses it; a change to anything else reloads the entry.
        self.applied = (dict(entry.data), dict(entry.options))
        self.session = async_get_clientsession(hass)
        self.client = self._client(entry.data["url"], entry.data.get("tls_fingerprint"))

    def _client(self, url, fingerprint):
        return BridgeClient(
            self.session,
            url,
            self.entry.data["token"],
            self.async_set_updated_data,
            self._disconnected,
            self._event,
            fingerprint=fingerprint,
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
            if data.get("command") == "select":
                self._selected(data)
                return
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
                if self.refused:
                    raise UpdateFailed("The television's certificate changed; pair it again")
                await self.client.close()
                self.client.on_disconnect = self._disconnected
                try:
                    data = await self.client.connect()
                except BridgeIdentityError as exc:
                    # Pinned, and the peer offered another certificate: it was sent nothing, and
                    # is not asked again. Pairing again (repair issue or reauthentication) fixes it.
                    self.refused = True
                    address.async_identity_changed(self.hass, self.entry)
                    raise ConfigEntryError("The television's certificate changed; pair it again") from exc
                if data["device_id"] != self.entry.unique_id:
                    await self.client.close()
                    raise UpdateFailed("Device identity changed; configure this bridge separately")
                if self.client.fingerprint:
                    address.async_connected_securely(self.hass, self.entry)
                elif self.client.url.startswith("http://"):
                    data = await self._upgrade(data)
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

    async def _upgrade(self, data):
        """Move a plain connection to the bridge's TLS listener and pin its certificate.

        Trust on first use, only ever at the address stored in the entry: the certificate the
        bridge names in its snapshot is pinned once a TLS connection to the same host shows it and
        reports the same device and certificate. Until then, and if anything disagrees, the plain
        connection stays and the next connection tries again. Returns the snapshot in use.
        """
        offer = tls_offer(data.get("tls"))
        if offer is None:
            return data  # an older bridge, or TLS turned off on the TV
        port, fingerprint = offer
        client = self._client(secure_url(self.client.url, port), fingerprint)
        try:
            secure = await client.connect()
        except (BridgeClientError, aiohttp.ClientError, TimeoutError, ValueError) as exc:
            await client.close()
            log = LOGGER.warning if isinstance(exc, BridgeClientError) else LOGGER.debug
            log("Staying on the plain connection; TLS on port %d failed: %s", port, type(exc).__name__)
            return data
        if secure["device_id"] != self.entry.unique_id or tls_offer(secure.get("tls")) != offer:
            await client.close()
            LOGGER.warning("Staying on the plain connection; TLS on port %d is another device", port)
            return data
        await self.client.close()
        self.client = client
        updated = {**self.entry.data, "url": client.url, "tls_fingerprint": fingerprint}
        self.applied = (updated, dict(self.entry.options))
        self.hass.config_entries.async_update_entry(self.entry, data=updated)
        LOGGER.info("Connected to %s over TLS; its certificate is pinned", self.entry.title)
        return secure

    def _selected(self, data):
        """A result chosen on a card with the remote: play it, at most once.

        The bridge does not check who sent the selection and passes a repeated one on again, so
        the request id and the reference decide here. The reference is never logged.
        """
        request_id, arguments = data.get("request_id"), data.get("arguments")
        ref = arguments.get("ref") if isinstance(arguments, dict) else None
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            return
        if request_id in self.selections or not isinstance(ref, str) or not REFERENCE.fullmatch(ref):
            return
        self.selections.append(request_id)
        self.entry.async_create_background_task(self.hass, self._play_selected(ref), f"{DOMAIN} selection")

    async def _play_selected(self, ref):
        found = await playback.play(self.hass, self, None, ref, from_tv=True)
        if found["code"]:
            LOGGER.info("A selection on the television was not played: %s", found["code"])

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
        self.async_update_listeners()  # ends a wait for evidence that something plays
        await self.client.close()
