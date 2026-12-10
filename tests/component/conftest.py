import asyncio

import pytest
from aiohttp import ClientWebSocketResponse
from homeassistant.setup import async_setup_component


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
