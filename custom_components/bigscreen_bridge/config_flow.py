"""Connect to an authenticated bridge using the UI."""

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
from .client import BridgeAuthError, BridgeClient, BridgeClientError, pair, pairing_code, validate_url
from .const import DOMAIN

CODE_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))
URL_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
CAMERAS_FIELD = EntitySelector(EntitySelectorConfig(domain="camera", multiple=True))
# Seconds a camera chosen in Camera on screen stays; 0 until dismissed, empty Glance's default (30).
DURATION_FIELD = NumberSelector(
    NumberSelectorConfig(min=0, max=3600, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="s")
)


async def credential(hass, url, value):
    """A pairing code from the TV screen is exchanged for a token; anything else is taken as a token."""
    code = pairing_code(value)
    if code is None:
        return value
    return (await pair(async_get_clientsession(hass), url, code))["token"]


def failure(exc):
    if isinstance(exc, BridgeAuthError):
        return "too_many_attempts" if exc.code == "rate_limited" else "invalid_auth"
    return "cannot_connect"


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
        entry = await self.async_set_unique_id(device_id)
        updates = {"url": url}  # only for an entry the owner chose to ignore, which has no token
        if entry is not None and entry.source != config_entries.SOURCE_IGNORE:
            # A configured TV is never moved by an announcement, which anyone on the network can
            # make: the owner is asked first (address.py).
            address.async_announced(self.hass, entry, url)
            updates = None
        self._abort_if_unique_id_configured(updates=updates)
        self._found = {"url": url, "name": discovery_info.properties.get("name") or host}
        self.context["title_placeholders"] = {"name": self._found["name"]}
        return await self.async_step_pair()

    async def async_step_pair(self, user_input=None):
        errors = {}
        if user_input:
            client = None
            try:
                token = await credential(self.hass, self._found["url"], user_input["code"])
                client = BridgeClient(async_get_clientsession(self.hass), self._found["url"], token)
                state = await client.connect()
                if state["device_id"] != self.unique_id:
                    errors["base"] = "wrong_device"
                else:
                    return self.async_create_entry(
                        title=state["name"], data={"url": self._found["url"], "token": token}
                    )
            except BridgeClientError as exc:
                errors["base"] = failure(exc)
            except (aiohttp.ClientError, TimeoutError, ValueError):
                errors["base"] = "cannot_connect"
            finally:
                if client:
                    await client.close()
        return self.async_show_form(
            step_id="pair",
            data_schema=vol.Schema({vol.Required("code"): CODE_FIELD}),
            errors=errors,
            description_placeholders=self._found,
        )

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input:
            client = None
            try:
                url = validate_url(user_input["url"])
                token = await credential(self.hass, url, user_input["code"])
                client = BridgeClient(async_get_clientsession(self.hass), url, token)
                state = await client.connect()
                await self.async_set_unique_id(state["device_id"])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=state["name"], data={"url": url, "token": token})
            except BridgeAuthError as exc:
                errors["base"] = failure(exc)
            except ValueError:
                errors["base"] = "invalid_url"
            except (BridgeClientError, aiohttp.ClientError, TimeoutError):
                errors["base"] = "cannot_connect"
            finally:
                if client:
                    await client.close()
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
            client = None
            try:
                token = await credential(self.hass, entry.data["url"], user_input["code"])
                client = BridgeClient(async_get_clientsession(self.hass), entry.data["url"], token)
                state = await client.connect()
                if state["device_id"] != entry.unique_id:
                    errors["base"] = "wrong_device"
                else:
                    # The entry's update listener reloads it; reloading here too would do it twice.
                    self.hass.config_entries.async_update_entry(entry, data={**entry.data, "token": token})
                    return self.async_abort(reason="reauth_successful")
            except BridgeClientError as exc:
                errors["base"] = failure(exc)
            except (aiohttp.ClientError, TimeoutError, ValueError):
                errors["base"] = "cannot_connect"
            finally:
                if client:
                    await client.close()
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required("code"): CODE_FIELD}),
            errors=errors,
        )
