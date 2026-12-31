"""The `get_context` action: what the television shows and plays, without asking it anything."""

import pytest
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr

from custom_components.bigscreen_bridge.const import DOMAIN

from ..snapshots import dune, playing
from . import push, setup


async def context(hass, **data):
    return await hass.services.async_call(DOMAIN, "get_context", data, blocking=True, return_response=True)


def put_in_area(hass, entry, name):
    """The device of `entry` moved to a new area; returns the area's id."""
    area = ar.async_get(hass).async_get_or_create(name)
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        registry.async_update_device(device.id, area_id=area.id)
    return area.id


async def test_get_context_returns_the_snapshot_view(hass, fake_bridge, entry):
    fake_bridge.state = playing(dune())
    await setup(hass, entry)
    hass.config_entries.async_update_entry(entry, title="Den TV")
    found = await context(hass)
    assert (found["status"], found["tv"], found["active_app"]) == ("ok", "Den TV", "stremio")
    assert found["now_playing"]["title"] == "Dune"
    await push(hass, fake_bridge, entry, now_playing=None, active_app=None)
    assert (await context(hass))["now_playing"] is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_get_context_sends_no_command(hass, fake_bridge, setup_entry):
    before = list(fake_bridge.commands)
    await context(hass)
    assert fake_bridge.commands == before


async def test_two_tvs_without_a_target_asks_which(hass, setup_entry, second_entry):
    assert await context(hass) == {
        "status": "error",
        "code": "tv_required",
        "televisions": ["Living room TV", "Bedroom TV"],
    }


async def test_area_selects_the_tv(hass, setup_entry, second_entry):
    put_in_area(hass, setup_entry, "Living room")
    bedroom = put_in_area(hass, second_entry, "Bedroom")
    kitchen = ar.async_get(hass).async_create("Kitchen")
    assert (await context(hass, area_id=bedroom))["tv"] == "Bedroom TV"
    nobody = await context(hass, area_id=kitchen.id)
    assert (nobody["code"], nobody["televisions"]) == ("tv_required", ["Living room TV", "Bedroom TV"])


async def test_an_area_with_two_tvs_names_those_two(hass, setup_entry, second_entry):
    area = put_in_area(hass, setup_entry, "Loft")
    assert put_in_area(hass, second_entry, "Loft") == area
    assert (await context(hass, area_id=area))["code"] == "tv_required"


@pytest.mark.parametrize("known", [True, False])
async def test_offline_tv_is_unavailable(hass, fake_bridge, entry, known):
    """`known`: it went off while Home Assistant ran; else it was already off at the start."""
    if known:
        await setup(hass, entry)
        await fake_bridge.stop()
        await entry.runtime_data.async_refresh()
    else:
        await fake_bridge.stop()
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert await context(hass) == {"status": "unavailable", "code": "tv_offline", "tv": "Living room TV"}
    if known:
        assert await hass.config_entries.async_unload(entry.entry_id)
