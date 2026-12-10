"""A configured television announced at another address: the owner is asked before it moves.

Anyone on the network can announce the TV's device id, so an announcement alone must never
change the entry or send the token anywhere new. The owner gets one repair issue per
television naming both addresses, and the entry moves when the owner confirms it.
"""

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant.components.repairs import process_repair_fix_flow, start_repair_fix_flow

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import TOKEN, FakeBridge
from .test_config_flow import discovery, start_zeroconf

DEAD = "http://127.0.0.1:9"  # nothing listens on the discard port: a TV that has moved away


@pytest.fixture
async def rogue(socket_enabled):
    """Another device on the network that announces the TV's device id."""
    bridge = FakeBridge()
    bridge.tokens = set()
    await bridge.start()
    yield bridge
    await bridge.stop()


@pytest.fixture
async def moved(socket_enabled):
    """The same television after the router gave it another address."""
    bridge = FakeBridge()
    await bridge.start()
    yield bridge
    await bridge.stop()


@pytest.fixture
async def repairs(hass, hass_client):
    """The Repairs page: what the owner opens to see and fix an issue."""
    assert await async_setup_component(hass, "repairs", {})
    return await hass_client()


def issues(hass):
    return [i for (domain, _), i in ir.async_get(hass).issues.items() if domain == DOMAIN]


async def announce(hass, bridge):
    result = await start_zeroconf(hass, discovery(bridge))
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_an_announcement_never_sends_the_token_to_another_address(
    hass, fake_bridge, rogue, setup_entry
):
    """The reproduction: an announcement used to move the entry and send the token there."""
    await announce(hass, rogue)
    assert setup_entry.data["url"] == fake_bridge.url
    assert rogue.authorizations == []
    assert setup_entry.state is ConfigEntryState.LOADED


async def test_the_owner_is_asked_naming_both_addresses(hass, fake_bridge, rogue, setup_entry):
    await announce(hass, rogue)
    (issue,) = issues(hass)
    assert issue.issue_id == f"new_address_{setup_entry.entry_id}"
    assert issue.is_fixable and issue.severity is ir.IssueSeverity.WARNING
    assert issue.translation_key == "new_address"
    assert issue.translation_placeholders == {
        "name": "Living room TV",
        "old": fake_bridge.url,
        "new": rogue.url,
    }
    assert issue.data == {"entry_id": setup_entry.entry_id, "url": rogue.url}


async def test_confirming_moves_a_television_that_stopped_answering(hass, moved, entry, repairs):
    """The router gave the TV a new address: one confirmation, no new pairing."""
    hass.config_entries.async_update_entry(entry, data={**entry.data, "url": DEAD})
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await announce(hass, moved)
    assert moved.authorizations == []
    (issue,) = issues(hass)

    flow = await start_repair_fix_flow(repairs, DOMAIN, issue.issue_id)
    assert flow["type"] == "form" and flow["step_id"] == "confirm"
    assert flow["description_placeholders"] == {"name": "Living room TV", "old": DEAD, "new": moved.url}
    assert moved.authorizations == []
    done = await process_repair_fix_flow(repairs, flow["flow_id"])
    assert done["type"] == "create_entry"
    await hass.async_block_till_done()

    assert entry.data == {"url": moved.url, "token": TOKEN}
    assert entry.state is ConfigEntryState.LOADED
    assert moved.authorizations == ["Bearer " + TOKEN]
    assert issues(hass) == []
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_confirming_moves_a_connected_television_with_one_reload(
    hass, fake_bridge, moved, setup_entry, repairs
):
    await announce(hass, moved)
    flow = await start_repair_fix_flow(repairs, DOMAIN, issues(hass)[0].issue_id)
    await process_repair_fix_flow(repairs, flow["flow_id"])
    await hass.async_block_till_done()
    assert setup_entry.data["url"] == moved.url
    assert setup_entry.state is ConfigEntryState.LOADED
    assert moved.connections == 1
    await fake_bridge.until_disconnected()


async def test_ignoring_keeps_the_entry_and_later_announcements_stay_quiet(
    hass, fake_bridge, rogue, moved, setup_entry
):
    await announce(hass, rogue)
    (issue,) = issues(hass)
    ir.async_get(hass).async_ignore(DOMAIN, issue.issue_id, True)
    for bridge in (rogue, moved, rogue):
        await announce(hass, bridge)
    (issue,) = issues(hass)
    assert issue.dismissed_version is not None
    assert setup_entry.data["url"] == fake_bridge.url
    assert rogue.authorizations == [] and moved.authorizations == []


async def test_repeated_announcements_leave_one_prompt_with_the_latest_address(
    hass, fake_bridge, rogue, moved, setup_entry
):
    for bridge in (rogue, rogue, moved, rogue, moved):
        await announce(hass, bridge)
    (issue,) = issues(hass)
    assert issue.data["url"] == moved.url
    assert issue.translation_placeholders["new"] == moved.url
    assert hass.config_entries.flow.async_progress() == []
    assert setup_entry.data["url"] == fake_bridge.url
    assert rogue.authorizations == [] and moved.authorizations == []


async def test_an_announcement_at_the_stored_address_clears_the_prompt(hass, fake_bridge, rogue, setup_entry):
    await announce(hass, rogue)
    assert len(issues(hass)) == 1
    await announce(hass, fake_bridge)
    assert issues(hass) == []
    assert setup_entry.data["url"] == fake_bridge.url


async def test_a_prompt_that_changed_since_it_was_opened_moves_nothing(
    hass, fake_bridge, rogue, moved, setup_entry, repairs
):
    """Only the address the owner was shown can be adopted."""
    await announce(hass, moved)
    flow = await start_repair_fix_flow(repairs, DOMAIN, issues(hass)[0].issue_id)
    await announce(hass, rogue)
    done = await process_repair_fix_flow(repairs, flow["flow_id"])
    assert done["type"] == "abort" and done["reason"] == "outdated"
    assert setup_entry.data["url"] == fake_bridge.url
    assert issues(hass)[0].data["url"] == rogue.url  # still there to open again

    flow = await start_repair_fix_flow(repairs, DOMAIN, issues(hass)[0].issue_id)
    await announce(hass, fake_bridge)  # back at its own address: the prompt is gone
    done = await process_repair_fix_flow(repairs, flow["flow_id"])
    assert done["type"] == "abort" and done["reason"] == "outdated"
    assert setup_entry.data["url"] == fake_bridge.url
    assert rogue.authorizations == [] and moved.authorizations == []


@pytest.mark.parametrize(
    ("stored", "port"),
    [
        ("https://tv.local", None),  # behind TLS: the announced plain port would send the token in clear
        ("http://tv.local:8765", None),  # a name the owner typed follows the TV by itself
        ("http://127.0.0.1", 80),  # the same address with the port written out
    ],
)
async def test_an_address_the_owner_chose_is_kept_without_a_prompt(hass, fake_bridge, entry, stored, port):
    hass.config_entries.async_update_entry(entry, data={**entry.data, "url": stored})
    result = await start_zeroconf(hass, discovery(fake_bridge, port))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data["url"] == stored
    assert issues(hass) == []
    assert fake_bridge.authorizations == []


async def test_removing_the_television_removes_its_prompt(hass, fake_bridge, rogue, entry):
    await announce(hass, rogue)
    assert len(issues(hass)) == 1
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert issues(hass) == []
