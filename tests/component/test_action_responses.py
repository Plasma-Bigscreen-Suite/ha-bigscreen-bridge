"""What the actions answer when the caller asks for a response."""

import pytest
import voluptuous as vol
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.services import ACTIONS

from ..fake_bridge import Failure

URL = "https://www.youtube.com/watch?v=VIDEO_ID"
SENT = {"command_id": "c-1", "status": "awaiting_approval", "action": "ask"}


async def answer(hass, action, data):
    return await hass.services.async_call(DOMAIN, action, data, blocking=True, return_response=True)


async def test_every_action_supports_a_response(hass, setup_entry):
    assert ACTIONS
    for name in ACTIONS:
        assert hass.services.supports_response(DOMAIN, name) is SupportsResponse.OPTIONAL, name


async def test_response_carries_the_bridge_result(hass, fake_bridge, setup_entry):
    fake_bridge.results["cast_send"] = SENT
    assert await answer(hass, "cast_send", {"url": URL}) == {
        "televisions": [{"tv": "Living room TV", "ok": True, "result": SENT}]
    }


async def test_without_return_response_nothing_changes(hass, fake_bridge, setup_entry):
    fake_bridge.results["cast_send"] = SENT
    assert await hass.services.async_call(DOMAIN, "cast_send", {"url": URL}, blocking=True) is None
    for code, key in (("unsupported", "component_unavailable"), ("not_allowed", "command_failed")):
        fake_bridge.results["cast_send"] = Failure(code)
        with pytest.raises(HomeAssistantError) as caught:
            await hass.services.async_call(DOMAIN, "cast_send", {"url": URL}, blocking=True)
        assert caught.value.translation_key == key


async def test_two_tvs_one_refuses_gives_a_partial_result(
    hass, fake_bridge, second_bridge, setup_entry, second_entry
):
    fake_bridge.results["cast_send"] = SENT
    second_bridge.results["cast_send"] = Failure("unsupported")
    registry = dr.async_get(hass)
    devices = [
        device.id
        for entry in (setup_entry, second_entry)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
    ]
    assert await answer(hass, "cast_send", {"url": URL, "device_id": devices}) == {
        "televisions": [
            {"tv": "Living room TV", "ok": True, "result": SENT},
            {"tv": "Bedroom TV", "ok": False, "error": {"code": "unsupported"}},
        ]
    }


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (Failure("busy"), "busy"),
        (Failure("untrusted", origin="https://example.com:443"), "untrusted_origin"),
    ],
)
async def test_a_refusal_carries_its_code(hass, fake_bridge, setup_entry, failure, code):
    fake_bridge.results["glance_show"] = failure
    found = await answer(hass, "show_overlay", {"image_url": "https://example.com/a.jpg"})
    assert found["televisions"][0]["error"] == {"code": code}


async def test_dismiss_by_key_of_a_gone_overlay_is_ok_with_empty_result(hass, fake_bridge, setup_entry):
    ok = {"televisions": [{"tv": "Living room TV", "ok": True, "result": {}}]}
    # An older bridge: no overlay with this key is on screen, so nothing is sent.
    assert await answer(hass, "dismiss_overlay", {"key": "doorbell"}) == ok
    assert not [c for c in fake_bridge.commands if c["command"] == "glance_dismiss"]
    # A newer bridge says so itself.
    fake_bridge.results["glance_dismiss"] = Failure("not_found")
    fake_bridge.state["features"] = ["overlay_lifecycle"]
    await setup_entry.runtime_data.async_refresh()
    assert await answer(hass, "dismiss_overlay", {"key": "doorbell"}) == ok
    assert fake_bridge.commands[-1] == {"command": "glance_dismiss", "key": "doorbell"}


@pytest.mark.parametrize(
    ("action", "data", "sent"),
    [
        (
            "show_overlay",
            {"title": "Power", "sensor_items": [{"label": "Now", "value": 21.5}]},
            {"content": {"type": "sensor", "title": "Power", "items": [{"label": "Now", "value": 21.5}]}},
        ),
        (
            "show_overlay",
            {"notification": {"title": "Washer"}},
            {"content": {"type": "notification", "title": "Washer"}},
        ),
        (
            "open_experience",
            {"experience": "web", "url": "https://example.com/", "presentation": "fullscreen"},
            {"experience": "web", "params": {"url": "https://example.com/"}, "presentation": "fullscreen"},
        ),
        ("open_experience", {"experience": "timer"}, {"experience": "timer"}),
    ],
)
async def test_overlay_actions_become_one_command(hass, fake_bridge, setup_entry, action, data, sent):
    command = {"show_overlay": "glance_show", "open_experience": "glance_open"}[action]
    fake_bridge.results[command] = {"overlay_id": "o-1"}
    assert (await answer(hass, action, data))["televisions"][0]["result"] == {"overlay_id": "o-1"}
    assert fake_bridge.commands[-1] == {"command": command, **sent}


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"sensor_items": [{"label": "Now", "value": 1}]},
        {"title": "x", "sensor_items": [{"label": "Now", "value": 1}], "priority": 1.5},
        {"image_url": "https://example.com/" + "x" * 2048},
        {"notification": {"title": "a trailing line break\n"}},
    ],
)
async def test_a_malformed_overlay_is_refused_before_sending(hass, fake_bridge, setup_entry, data):
    before = len(fake_bridge.commands)
    with pytest.raises(vol.Invalid):
        await answer(hass, "show_overlay", data)
    assert len(fake_bridge.commands) == before


async def test_a_target_without_a_television_is_refused(hass, setup_entry, second_entry):
    for target in ({}, {"area_id": "nowhere"}):
        with pytest.raises(ServiceValidationError) as caught:
            await answer(hass, "cast_stop", target)
        assert caught.value.translation_key == "no_target"
