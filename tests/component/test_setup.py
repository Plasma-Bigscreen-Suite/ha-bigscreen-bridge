"""Setting up and unloading a television in a real Home Assistant."""

from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.references import Target, store

from ..fake_bridge import DEVICE_ID, TOKEN
from ..snapshots import LIGHTS, SENDSPIN, app, snapshot


def unique_ids(hass, entry):
    return {e.unique_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}


async def test_setup_creates_the_device_and_every_platform(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(lights=LIGHTS, sendspin=SENDSPIN)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    found = unique_ids(hass, entry)
    for key in (
        "active",
        "stremio",
        "flimmer",
        "vacuumtube",
        "version",
        "health",
        "ledfx_playing",
        "music_auto_pause",
        "ledfx_tv-backlight",
        "hyperhdr_0",
        "ledfx_scene_blade-scene",
        "sendspin",
        "ledfx_devices",
        "hyperhdr_grabber",
        "hyperhdr_output",
    ):
        assert f"{DEVICE_ID}_{key}" in found
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1
    assert devices[0].identifiers == {(DOMAIN, DEVICE_ID)}
    assert (devices[0].manufacturer, devices[0].model) == ("KDE", "Plasma Bigscreen")
    assert fake_bridge.commands[0] == {"command": "diagnostics"}

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_an_older_bridge_gets_only_the_basic_entities(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(apps=[app(i, installed=False) for i in ("stremio", "flimmer", "vacuumtube")])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    domains = [e.domain for e in entities]
    assert "light" not in domains
    assert "scene" not in domains
    assert "switch" not in domains
    assert domains.count("media_player") == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_unload_closes_the_connection(hass, fake_bridge, setup_entry):
    assert fake_bridge.sockets
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert setup_entry.state is ConfigEntryState.NOT_LOADED
    await fake_bridge.until_disconnected()


async def test_unload_forgets_the_references_of_that_television(hass, fake_bridge, setup_entry):
    target = Target("stremio", "movie", "tt1160419", "Dune", "movie", {})
    mine, _ = store(hass).issue(setup_entry.entry_id, None, [target])
    other, _ = store(hass).issue("another television", None, [target])
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=False):
        assert not await hass.config_entries.async_unload(setup_entry.entry_id)
    assert store(hass).listing(mine, setup_entry.entry_id)  # still loaded, still valid
    hass.config_entries.async_get_entry(setup_entry.entry_id)._async_set_state(
        hass, ConfigEntryState.LOADED, None
    )
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    assert store(hass).listing(mine, setup_entry.entry_id) == []
    assert store(hass).listing(other, "another television")


async def test_setup_fails_cleanly_when_a_platform_fails(hass, fake_bridge, entry):
    with patch.object(hass.config_entries, "async_forward_entry_setups", side_effect=RuntimeError("boom")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    await fake_bridge.until_disconnected()


async def test_setup_retries_when_the_bridge_is_down(hass, fake_bridge, entry):
    await fake_bridge.stop()
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_a_rejected_token_starts_reauthentication(hass, fake_bridge, entry):
    fake_bridge.tokens = set()
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_changing_the_entry_reloads_it(hass, fake_bridge, setup_entry):
    other = "n" * 48
    fake_bridge.tokens.add(other)
    assert fake_bridge.connections == 1
    hass.config_entries.async_update_entry(setup_entry, data={**setup_entry.data, "token": other})
    await hass.async_block_till_done()
    assert setup_entry.state is ConfigEntryState.LOADED
    assert fake_bridge.connections == 2
    assert setup_entry.runtime_data.client.token == other
    assert setup_entry.data["token"] != TOKEN
