"""Voice timers on the television's device, in a real Home Assistant against the stand-in bridge."""

import asyncio

import pytest
from homeassistant.components.intent.const import TIMER_DATA
from homeassistant.components.intent.timers import TimersNotSupportedError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import intent
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.coordinator import EVENT
from custom_components.bigscreen_bridge.timers import SUBSCRIBE

from ..fake_bridge import DEVICE_ID, Failure
from ..snapshots import snapshot
from . import entity_id, setup, unload

ASSIST = {"component": "assist", "state": "idle", "capabilities": ["activate", "get_state"]}


def television(hass):
    (device,) = dr.async_entries_for_config_entry(
        dr.async_get(hass), hass.config_entries.async_entries(DOMAIN)[0].entry_id
    )
    assert (DOMAIN, DEVICE_ID) in device.identifiers
    return device


async def say(hass, intent_type, device_id, **slots):
    """What Assist's pipeline does with a recognised sentence from this device."""
    return await intent.async_handle(
        hass,
        "test",
        intent_type,
        {key: {"value": value} for key, value in slots.items()},
        device_id=device_id,
        language="en",
    )


async def subscribe(client, **fields):
    await client.send_json_auto_id({"type": SUBSCRIBE, **fields})
    reply = await client.receive_json()
    return reply


async def event(client):
    async with asyncio.timeout(2):
        return (await client.receive_json())["event"]


async def test_a_timer_by_voice_reaches_the_subscriber_and_the_television(
    hass, hass_ws_client, fake_bridge, entry
):
    fake_bridge.state = snapshot(components={"assist": ASSIST})
    fake_bridge.results["glance_show"] = {"overlay_id": "o1"}
    await setup(hass, entry)
    device = television(hass)
    fired = []
    hass.bus.async_listen(EVENT, lambda e: fired.append(e.data))

    client = await hass_ws_client(hass)
    reply = await subscribe(client, bridge_id=DEVICE_ID)
    assert reply["success"] and reply["result"] is None
    assert await event(client) == {"type": "timers", "device_id": device.id, "timers": []}

    await say(hass, intent.INTENT_START_TIMER, device.id, minutes=5, name="pasta")
    started = await event(client)
    assert started["type"] == "started"
    assert started["device_id"] == device.id
    timer = started["timer"]
    assert timer["name"] == "pasta"
    assert timer["total_seconds"] == 300
    assert timer["seconds_left"] == 300
    assert timer["active"] is True
    assert timer["language"] == "en"
    assert isinstance(timer["ends_at"], float)

    # A second subscriber, without naming the television (there is only one), sees it running.
    other = await hass_ws_client(hass)
    assert (await subscribe(other))["success"]
    snapshot_event = await event(other)
    assert [t["id"] for t in snapshot_event["timers"]] == [timer["id"]]

    await say(hass, intent.INTENT_PAUSE_TIMER, device.id)
    paused = (await event(client))["timer"]
    assert paused["active"] is False and paused["ends_at"] is None
    await say(hass, intent.INTENT_UNPAUSE_TIMER, device.id)
    assert (await event(client))["timer"]["active"] is True
    await say(hass, intent.INTENT_INCREASE_TIMER, device.id, minutes=1)
    increased = await event(client)
    assert increased["type"] == "updated"
    assert increased["timer"]["total_seconds"] == 360
    await say(hass, intent.INTENT_CANCEL_TIMER, device.id)
    cancelled = await event(client)
    assert cancelled["type"] == "cancelled"
    assert cancelled["timer"]["seconds_left"] == 0

    # The event entity of the assistant and the event bus both hear it.
    state = hass.states.get(entity_id(hass, "event", "assist_events"))
    assert state.attributes["event_type"] == "timer_cancelled"
    assert state.attributes["timer_id"] == timer["id"]
    assert [e["type"] for e in fired] == [
        "timer_started",
        "timer_updated",
        "timer_updated",
        "timer_updated",
        "timer_cancelled",
    ]
    assert fired[0]["bridge_id"] == DEVICE_ID
    assert "name" not in fired[0]  # nothing said goes on the event bus
    assert not [c for c in fake_bridge.commands if c["command"] == "glance_show"]

    # A finished timer is shown on the television as a notification.
    await say(hass, intent.INTENT_START_TIMER, device.id, seconds=0, name="tea")
    assert (await event(client))["type"] == "started"
    finished = await event(client)
    assert finished["type"] == "finished"
    await hass.async_block_till_done(wait_background_tasks=True)
    shown = [c for c in fake_bridge.commands if c["command"] == "glance_show"]
    assert shown == [
        {
            "command": "glance_show",
            "content": {"type": "notification", "title": "Timer finished", "message": "tea"},
            "key": f"timer.{finished['timer']['id'].lower()}",
        }
    ]

    # Unsubscribing stops the events.
    await client.send_json_auto_id({"type": "unsubscribe_events", "subscription": reply["id"]})
    assert (await client.receive_json())["success"]
    await say(hass, intent.INTENT_START_TIMER, device.id, minutes=2)
    seen = [(await event(other))["type"] for _ in range(7)]
    assert seen == ["updated", "updated", "updated", "cancelled", "started", "finished", "started"]
    await unload(hass, entry)


async def test_an_unnamed_timer_says_its_length(hass, fake_bridge, entry):
    fake_bridge.results["glance_show"] = {"overlay_id": "o1"}
    await setup(hass, entry)
    await say(hass, intent.INTENT_START_TIMER, television(hass).id, seconds=0)
    await hass.async_block_till_done(wait_background_tasks=True)
    shown = [c for c in fake_bridge.commands if c["command"] == "glance_show"]
    assert shown[0]["content"]["message"] == "0:00"
    await unload(hass, entry)


async def test_a_refused_notification_is_dropped(hass, fake_bridge, entry, caplog):
    fake_bridge.results["glance_show"] = Failure("locked")
    await setup(hass, entry)
    await say(hass, intent.INTENT_START_TIMER, television(hass).id, seconds=0)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "not shown on the television: locked" in caplog.text
    await unload(hass, entry)


async def test_a_television_that_is_off_drops_the_notification(hass, fake_bridge, entry, caplog):
    await setup(hass, entry)
    await fake_bridge.stop()
    await hass.async_block_till_done()
    await say(hass, intent.INTENT_START_TIMER, television(hass).id, seconds=0)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "not shown on the television" in caplog.text
    await unload(hass, entry)


async def test_the_handler_lives_as_long_as_the_entry(hass, hass_ws_client, fake_bridge, entry):
    await setup(hass, entry)
    device = television(hass)
    assert hass.data[TIMER_DATA].is_timer_device(device.id)
    client = await hass_ws_client(hass)
    assert (await subscribe(client, bridge_id=DEVICE_ID))["success"]
    await event(client)
    await say(hass, intent.INTENT_START_TIMER, device.id, minutes=10)
    await event(client)

    await unload(hass, entry)
    assert not hass.data[TIMER_DATA].is_timer_device(device.id)
    with pytest.raises(TimersNotSupportedError):
        await say(hass, intent.INTENT_START_TIMER, device.id, minutes=1)

    # Loaded again, the subscriber is told the timers that still run.
    await setup(hass, entry)
    assert hass.data[TIMER_DATA].is_timer_device(device.id)
    again = await event(client)
    assert again["type"] == "timers"
    assert [t["total_seconds"] for t in again["timers"]] == [600]
    await unload(hass, entry)


async def test_subscribing_needs_one_known_television(hass, hass_ws_client, fake_bridge, entry):
    await setup(hass, entry)
    client = await hass_ws_client(hass)
    reply = await subscribe(client, bridge_id="someone-else")
    assert reply["error"]["code"] == "not_found"

    second = MockConfigEntry(domain=DOMAIN, unique_id="other", data={"url": "http://tv.local", "token": "x"})
    second.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(config_entry_id=second.entry_id, identifiers={(DOMAIN, "other")})
    assert (await subscribe(client))["error"]["code"] == "not_found"  # which one?
    assert (await subscribe(client, bridge_id=DEVICE_ID))["success"]
    await unload(hass, entry)


async def test_without_the_intent_component_there_are_no_timers(hass, fake_bridge, entry, caplog):
    await setup(hass, entry)
    await unload(hass, entry)
    manager = hass.data.pop(TIMER_DATA)
    try:
        await setup(hass, entry)
        assert "Voice timers are off" in caplog.text
        assert entry.runtime_data.data["device_id"] == DEVICE_ID  # the television itself still works
        await unload(hass, entry)
    finally:
        hass.data[TIMER_DATA] = manager
