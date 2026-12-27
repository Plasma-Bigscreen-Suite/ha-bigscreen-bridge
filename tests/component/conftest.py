import asyncio

import pytest
from aiohttp import ClientWebSocketResponse
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import TOKEN, FakeBridge
from ..snapshots import SECOND_DEVICE_ID, snapshot


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Home Assistant loads custom_components/bigscreen_bridge in every component test."""
    yield


@pytest.fixture(autouse=True)
async def closed_websocket_heartbeats():
    """Cancel heartbeat timers that aiohttp leaves on client sockets that are already closed.

    aiohttp (3.14.5) arms a new heartbeat timer when the bridge's close reply arrives after
    `close()` cancelled the old one. The timer belongs to a closed socket and does nothing
    useful, but Home Assistant's test plugin fails any test that leaves a timer behind. Timers
    of sockets that are still open are left alone, so a connection the integration forgets to
    close still fails the test.
    """
    yield
    loop = asyncio.get_running_loop()
    for _ in range(3):
        await asyncio.sleep(0)  # let pending heartbeat resets run first
    for handle in list(loop._scheduled):
        owner = getattr(handle._callback, "__self__", None)
        if isinstance(owner, ClientWebSocketResponse) and owner.closed:
            handle.cancel()


@pytest.fixture
async def repairs(hass, hass_client):
    """The Repairs page: what the owner opens to see and fix an issue."""
    assert await async_setup_component(hass, "repairs", {})
    return await hass_client()


@pytest.fixture
async def second_bridge(socket_enabled):
    """The stand-in bridge of a second television."""
    bridge = FakeBridge()
    bridge.state = snapshot(device_id=SECOND_DEVICE_ID, name="Bedroom TV")
    await bridge.start()
    yield bridge
    await bridge.stop()


@pytest.fixture
async def second_entry(hass, setup_entry, second_bridge):
    """A second television, set up next to the first."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=SECOND_DEVICE_ID,
        title="Bedroom TV",
        data={"url": second_bridge.url, "token": TOKEN},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
