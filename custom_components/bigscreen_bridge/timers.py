"""Voice timers on the television.

Home Assistant starts a timer by voice only for a device that registered a timer handler
(`intent.async_register_timer_handler`, `homeassistant/components/intent/timers.py`), so the
television's device registers one while its entry is loaded. Assist learns the device id, and
follows the device's timers, through the websocket command `bigscreen_bridge/timers/subscribe` on
the connection and token it already has. A finished timer is shown on the television as a Glance
notification through the bridge; while the television is off or disconnected it is dropped, and
the `bigscreen_bridge_event` of type `timer_finished` still fires for automations.
"""

import logging
import time

import aiohttp
import voluptuous as vol
from homeassistant.components import intent, websocket_api
from homeassistant.components.intent.const import TIMER_DATA
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.translation import async_get_translations

from .client import BridgeClientError
from .const import DOMAIN

LOGGER = logging.getLogger(__name__)
SUBSCRIBE = f"{DOMAIN}/timers/subscribe"
SUBSCRIBERS = f"{DOMAIN}_timer_subscribers"  # hass.data: HA device id -> set of send(event)
FINISHED_TITLE = (
    f"component.{DOMAIN}.entity.event.assist_events.state_attributes.event_type.state.timer_finished"
)


def timer_state(timer, now=None, monotonic_ns=None):
    """A timer as Assist and automations get it; `ends_at` in UTC seconds, None while paused."""
    left = timer.seconds_left
    ends_at = None
    if timer.is_active:
        monotonic_ns = time.monotonic_ns() if monotonic_ns is None else monotonic_ns
        now = time.time() if now is None else now
        running = (monotonic_ns - timer.updated_at) / 1e9
        ends_at = round(now + max(0.0, timer.seconds - running), 3)
    return {
        "id": timer.id,
        "name": timer.name,
        "seconds_left": left,
        "total_seconds": timer.created_seconds,
        "active": timer.is_active,
        "ends_at": ends_at,
        "language": timer.language,
    }


def duration_text(seconds):
    """`1:05:00` or `5:00`: the length of a timer without a name."""
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def notification_text(name):
    """A timer's name as Glance takes a notification message: printable, 1 to 500 characters."""
    return "".join(c for c in name or "" if c.isprintable()).strip()[:500]


def device_timers(hass, device_id):
    manager = hass.data.get(TIMER_DATA)
    timers = manager.timers.values() if manager else ()
    return [timer_state(timer) for timer in timers if timer.device_id == device_id]


def _subscribers(hass):
    return hass.data.setdefault(SUBSCRIBERS, {})


def _publish(hass, device_id, event):
    for send in list(_subscribers(hass).get(device_id, ())):
        send(event)


def _snapshot(hass, device_id):
    return {"type": "timers", "device_id": device_id, "timers": device_timers(hass, device_id)}


def async_setup_entry(hass, entry, coordinator):
    """Register the television's timer handler until the entry unloads.

    Without Home Assistant's intent component (a dependency, so only if it failed to set up)
    the television has no timers and everything else works.
    """
    if TIMER_DATA not in hass.data:
        LOGGER.warning("Voice timers are off: Home Assistant's intent component is not set up")
        return
    bridge_id = coordinator.data["device_id"]
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, bridge_id)},
        name=coordinator.data["name"],
        manufacturer="KDE",
        model="Plasma Bigscreen",
    )

    @callback
    def handle(event_type, timer):
        state = timer_state(timer)
        _publish(hass, device.id, {"type": str(event_type), "device_id": device.id, "timer": state})
        data = {
            "timer_id": state["id"],
            "seconds_left": state["seconds_left"],
            "total_seconds": state["total_seconds"],
            "active": state["active"],
        }
        coordinator._event({"event": f"timer_{event_type}", "data": data, "at": time.time()})
        if event_type == intent.TimerEventType.FINISHED:
            entry.async_create_background_task(
                hass, announce(hass, coordinator, timer), f"{DOMAIN} timer finished"
            )

    entry.async_on_unload(intent.async_register_timer_handler(hass, device.id, handle))
    # Assist may have missed changes while the entry was unloaded.
    _publish(hass, device.id, _snapshot(hass, device.id))


async def announce(hass, coordinator, timer):
    """A Glance notification on the television; dropped, not queued, when it cannot be shown."""
    texts = await async_get_translations(hass, timer.language, "entity", {DOMAIN})
    title = texts.get(FINISHED_TITLE) or "Timer finished"
    content = {
        "type": "notification",
        "title": title,
        "message": notification_text(timer.name) or duration_text(timer.created_seconds),
    }
    try:
        await coordinator.client.command("glance_show", content=content, key=f"timer.{timer.id.lower()}")
    except (BridgeClientError, aiohttp.ClientError, TimeoutError) as exc:
        LOGGER.info(
            "The finished timer was not shown on the television: %s", getattr(exc, "code", None) or exc
        )


def _television(hass, bridge_id):
    """The one television's device: the one with this bridge id, or the only one there is."""
    registry = dr.async_get(hass)
    found = [
        device
        for entry in hass.config_entries.async_entries(DOMAIN)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
        if bridge_id is None or (DOMAIN, bridge_id) in device.identifiers
    ]
    return found[0] if len(found) == 1 else None


@websocket_api.websocket_command(
    {vol.Required("type"): SUBSCRIBE, vol.Optional("bridge_id"): vol.All(str, vol.Length(1, 128))}
)
@callback
def subscribe(hass, connection, msg):
    """The television's device id and its timers: a snapshot now, then every change."""
    device = _television(hass, msg.get("bridge_id"))
    if device is None:
        connection.send_error(msg["id"], "not_found", "No single television matches")
        return
    subscribers = _subscribers(hass).setdefault(device.id, set())

    @callback
    def send(event):
        connection.send_message(websocket_api.event_message(msg["id"], event))

    @callback
    def unsubscribe():
        subscribers.discard(send)

    subscribers.add(send)
    connection.subscriptions[msg["id"]] = unsubscribe
    connection.send_result(msg["id"])
    send(_snapshot(hass, device.id))


def async_setup(hass):
    websocket_api.async_register_command(hass, subscribe)
