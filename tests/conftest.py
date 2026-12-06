"""Fixtures: a real Home Assistant (pytest-homeassistant-custom-component) and a stand-in bridge."""

import pytest
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bigscreen_bridge.const import DOMAIN

from .fake_bridge import DEVICE_ID, TOKEN, FakeBridge


@pytest.fixture
async def fake_bridge(socket_enabled):
    bridge = FakeBridge()
    await bridge.start()
    yield bridge
    await bridge.stop()


@pytest.fixture
def entry(hass, fake_bridge):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        title="Living room TV",
        data={"url": fake_bridge.url, "token": TOKEN},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def setup_entry(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
