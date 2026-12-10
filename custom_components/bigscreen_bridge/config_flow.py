"""Connect to an authenticated bridge using the UI."""

from urllib.parse import urlsplit

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import address
from .client import (
    BridgeAuthError,
    BridgeClient,
    BridgeClientError,
    offered_tls_port,
    pair,
    pairing_code,
    probe,
    secure_url,
    tls_offer,
    tls_port,
    validate_url,
)
from .const import DOMAIN

CODE_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))
URL_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
CAMERAS_FIELD = EntitySelector(EntitySelectorConfig(domain="camera", multiple=True))
# Seconds a camera chosen in Camera on screen stays; 0 until dismissed, empty Glance's default (30).
DURATION_FIELD = NumberSelector(
    NumberSelectorConfig(min=0, max=3600, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="s")
)


# What a bridge that cannot be reached raises: aiohttp's errors, and those of the TLS probe.
UNREACHABLE = (aiohttp.ClientError, TimeoutError, OSError, ValueError)


async def secure_port_of(hass, url, fingerprint=None):
    """The TLS port to pair on: a pinned entry's own, or the one a plain bridge reports; else None.

    An https address with no pin is one the owner typed (a proxy with a real certificate): it keeps
    ordinary certificate verification.
    """
    if fingerprint:
        return urlsplit(url).port
    if urlsplit(url).scheme == "http":
        return await offered_tls_port(async_get_clientsession(hass), url)
    return None


async def establish(hass, url, value, secure_port=None):
    """Pair with the bridge at `url` (or check a token there); returns (url, token, fingerprint, state).

    A pairing code from the TV screen is exchanged for a token; anything else is taken as a token.
    With `secure_port`, the certificate offered there is read first, sending nothing, and the
    code, the token and everything after go only to the peer holding that certificate. A bridge
    that offers TLS is never paired in plaintext instead.
    """
    session = async_get_clientsession(hass)
    fingerprint = None
    if secure_port:
        url = secure_url(url, secure_port)
        fingerprint = await probe(url)
    token = value
    if (code := pairing_code(value)) is not None:
        reply = await pair(session, url, code, fingerprint=fingerprint)
        token = reply["token"]
        offer = tls_offer(reply.get("tls"))
        if fingerprint and offer and offer[1] != fingerprint:
            raise BridgeClientError("The bridge reported another certificate than the one it offered")
    client = BridgeClient(session, url, token, fingerprint=fingerprint)
    try:
        state = await client.connect()
    finally:
        await client.close()
    return url, token, fingerprint, state


def entry_data(url, token, fingerprint):
    data = {"url": url, "token": token}
    if fingerprint:
        data["tls_fingerprint"] = fingerprint
    return data


def failure(exc):
    if isinstance(exc, BridgeAuthError):
        return "too_many_attempts" if exc.code == "rate_limited" else "invalid_auth"
    return "cannot_connect"


async def pair_again(hass, entry, url, value):
    """The entry's new data after pairing again at `url`, or None if another TV answers there.

    A pinned entry pairs only over TLS, at its own TLS port (its certificate may have changed:
    the pairing code is what authorises the new pin). An entry with a plain address pairs over
    TLS when the bridge there offers it, at the address already stored, never a discovered one.
    """
    fingerprint = entry.data.get("tls_fingerprint") if url == entry.data["url"] else None
    port = await secure_port_of(hass, url, fingerprint)
    url, token, fingerprint, state = await establish(hass, url, value, port)
    if state["device_id"] != entry.unique_id:
        return None
    return entry_data(url, token, fingerprint)


class OptionsFlow(config_entries.OptionsFlow):
    """The Home Assistant address the television uses, cameras it may ask for itself, and how long
    a camera chosen in Camera on screen stays."""

    async def async_step_init(self, user_input=None):
        errors = {}
        options = self.config_entry.options
        if user_input is not None:
            url = (user_input.get("television_url") or "").strip()
            try:
                data = {"television_url": validate_url(url)} if url else {}
            except ValueError:
                errors["television_url"] = "invalid_url"
            else:
                data["television_cameras"] = list(user_input.get("television_cameras", []))
                if user_input.get("camera_duration") is not None:
                    data["camera_duration"] = int(user_input["camera_duration"])
                return self.async_create_entry(data=data)
        schema = vol.Schema(
            {
                vol.Optional(
                    "television_url", description={"suggested_value": options.get("television_url")}
                ): URL_FIELD,
                vol.Optional("television_cameras", default=list(options.get("television_cameras", []))): (
                    CAMERAS_FIELD
                ),
                vol.Optional(
                    "camera_duration", description={"suggested_value": options.get("camera_duration")}
                ): DURATION_FIELD,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1
    _found = None
    _secure_port = None  # the TLS port the discovered bridge announced, if any

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return OptionsFlow()

    async def async_step_zeroconf(self, discovery_info):
        """A bridge announced itself; only the private token is still needed."""
        device_id = discovery_info.properties.get("device_id")
        if not device_id or discovery_info.properties.get("protocol") != "1":
            return self.async_abort(reason="not_supported")
        host = discovery_info.host
        try:
            url = validate_url(f"http://{'[' + host + ']' if ':' in host else host}:{discovery_info.port}")
        except ValueError:
            return self.async_abort(reason="not_supported")
        self._secure_port = tls_port(discovery_info.properties.get("tls_port"))
        entry = await self.async_set_unique_id(device_id)
        updates = {"url": url}  # only for an entry the owner chose to ignore, which has no token
        if entry is not None and entry.source != config_entries.SOURCE_IGNORE:
            # A configured TV is never moved by an announcement alone, which anyone on the network
            # can make: address.py checks its certificate or asks the owner first.
            await address.async_announced(self.hass, entry, url, self._secure_port)
            updates = None
        self._abort_if_unique_id_configured(updates=updates)
        self._found = {"url": url, "name": discovery_info.properties.get("name") or host}
        self.context["title_placeholders"] = {"name": self._found["name"]}
        return await self.async_step_pair()

    async def async_step_pair(self, user_input=None):
        errors = {}
        if user_input:
            try:
                url, token, fingerprint, state = await establish(
                    self.hass, self._found["url"], user_input["code"], self._secure_port
                )
                if state["device_id"] != self.unique_id:
                    errors["base"] = "wrong_device"
                else:
                    return self.async_create_entry(
                        title=state["name"], data=entry_data(url, token, fingerprint)
                    )
            except BridgeClientError as exc:
                errors["base"] = failure(exc)
            except UNREACHABLE:
                errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="pair",
            data_schema=vol.Schema({vol.Required("code"): CODE_FIELD}),
            errors=errors,
            description_placeholders=self._found,
        )

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input:
            try:
                url = validate_url(user_input["url"])
            except ValueError:
                errors["base"] = "invalid_url"
            else:
                try:
                    url, token, fingerprint, state = await establish(
                        self.hass, url, user_input["code"], await secure_port_of(self.hass, url)
                    )
                    await self.async_set_unique_id(state["device_id"])
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(
                        title=state["name"], data=entry_data(url, token, fingerprint)
                    )
                except BridgeAuthError as exc:
                    errors["base"] = failure(exc)
                except (BridgeClientError, *UNREACHABLE):
                    errors["base"] = "cannot_connect"
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required("url"): str,
                    vol.Required("code"): CODE_FIELD,
                }
            ),
            errors=errors,
            description_placeholders={"example": "http://tv.local:8765"},
        )

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        errors = {}
        entry = self._get_reauth_entry()
        if user_input:
            try:
                data = await pair_again(self.hass, entry, entry.data["url"], user_input["code"])
            except BridgeClientError as exc:
                errors["base"] = failure(exc)
            except UNREACHABLE:
                errors["base"] = "cannot_connect"
            else:
                if data is None:
                    errors["base"] = "wrong_device"
                else:
                    # The new token, and the address and pin when pairing moved the entry to TLS.
                    updates = {"token": data["token"]} | {
                        key: data[key]
                        for key in ("url", "tls_fingerprint")
                        if data.get(key) != entry.data.get(key)
                    }
                    return self.async_update_reload_and_abort(entry, data_updates=updates)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required("code"): CODE_FIELD}),
            errors=errors,
        )
