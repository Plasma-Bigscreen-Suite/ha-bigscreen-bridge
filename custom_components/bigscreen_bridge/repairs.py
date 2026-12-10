"""The fix for a television announced at another address: the owner confirms the move."""

import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import issue_registry as ir

from .address import issue_id as issue_of
from .const import DOMAIN


async def async_create_fix_flow(hass, issue_id, data):
    return NewAddressFlow(data["entry_id"], data["url"])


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
            listens = entry.state is ConfigEntryState.LOADED
            self.hass.config_entries.async_update_entry(entry, data={**entry.data, "url": self.url})
            if not listens:
                self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders={"name": entry.title, "old": entry.data["url"], "new": self.url},
        )
