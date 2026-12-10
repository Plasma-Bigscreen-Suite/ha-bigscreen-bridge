"""The fixes for the repair issues of address.py.

A television announced at another address: the owner confirms the move. A television whose
certificate changed, or which stopped offering TLS: the owner pairs it again.
"""

import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import issue_registry as ir

from .address import ISSUE, UNAVAILABLE
from .address import issue_id as issue_of
from .client import BridgeClientError
from .config_flow import CODE_FIELD, UNREACHABLE, failure, pair_again
from .const import DOMAIN


async def async_create_fix_flow(hass, issue_id, data):
    kind = issue_id.removesuffix("_" + data["entry_id"])
    if kind == ISSUE:
        return NewAddressFlow(data["entry_id"], data["url"])
    if kind == UNAVAILABLE:
        return PairAgainFlow(data["entry_id"], data["url"])
    return PairAgainFlow(data["entry_id"])  # MISMATCH


class NewAddressFlow(RepairsFlow):
    def __init__(self, entry_id, url):
        self.entry_id = entry_id
        self.url = url  # the address shown to the owner; only this one is ever adopted

    async def async_step_init(self, user_input=None):
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input=None):
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        issue = ir.async_get(self.hass).async_get_issue(DOMAIN, issue_of(self.entry_id))
        if entry is None or issue is None or issue.data["url"] != self.url:
            # Removed, back at its old address, or announced at yet another address meanwhile.
            return self.async_abort(reason="outdated")
        if user_input is not None:
            # A loaded entry is reloaded by its update listener; one that is retrying or failed
            # has none, and should not wait for its next retry.
            _reload(self.hass, entry, {**entry.data, "url": self.url})
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"name": entry.title, "old": entry.data["url"], "new": self.url},
        )


def _reload(hass, entry, data):
    listens = entry.state is ConfigEntryState.LOADED  # its update listener reloads it
    hass.config_entries.async_update_entry(entry, data=data)
    if not listens:
        hass.config_entries.async_schedule_reload(entry.entry_id)


class PairAgainFlow(RepairsFlow):
    """Pair a pinned television again: its certificate changed, or it no longer offers TLS.

    With `plain_url`, the address the TV last announced without TLS: the owner first confirms that
    the connection will not be encrypted, and the TV is paired there (over TLS if it offers it
    again). Otherwise the TV is paired over TLS at its stored address, pinning the certificate it
    offers now; the pairing code shown on the TV is what authorises the new pin.
    """

    def __init__(self, entry_id, plain_url=None):
        self.entry_id = entry_id
        self.plain_url = plain_url

    async def async_step_init(self, user_input=None):
        if self.plain_url:
            return await self.async_step_unencrypted()
        return await self.async_step_pair()

    async def async_step_unencrypted(self, user_input=None):
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        if entry is None:
            return self.async_abort(reason="outdated")
        if user_input is not None:
            return await self.async_step_pair()
        return self.async_show_form(
            step_id="unencrypted",
            data_schema=vol.Schema({}),
            description_placeholders={"name": entry.title, "url": self.plain_url},
        )

    async def async_step_pair(self, user_input=None):
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        if entry is None:
            return self.async_abort(reason="outdated")
        url = self.plain_url or entry.data["url"]
        errors = {}
        if user_input:
            try:
                data = await pair_again(self.hass, entry, url, user_input["code"])
            except BridgeClientError as exc:
                errors["base"] = failure(exc)
            except UNREACHABLE:
                errors["base"] = "cannot_connect"
            else:
                if data is None:
                    errors["base"] = "wrong_device"
                else:
                    _reload(self.hass, entry, data)
                    return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="pair",
            data_schema=vol.Schema({vol.Required("code"): CODE_FIELD}),
            errors=errors,
            description_placeholders={"name": entry.title, "url": url},
        )
