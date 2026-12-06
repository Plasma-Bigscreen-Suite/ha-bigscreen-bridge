"""The integration in a real Home Assistant against the stand-in bridge."""

import asyncio


async def push(hass, fake_bridge, entry, **changes):
    """Send a new snapshot from the bridge and wait until Home Assistant has taken it in."""
    updated = asyncio.Event()
    remove = entry.runtime_data.async_add_listener(updated.set)
    try:
        await fake_bridge.push(**changes)
        async with asyncio.timeout(2):
            await updated.wait()
    finally:
        remove()
    await hass.async_block_till_done()
