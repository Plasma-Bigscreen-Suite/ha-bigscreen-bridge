"""Entities for Glance, Ambient and Assist, created only for components the television reports.

A component is present while the bridge's snapshot has its key in `components`. Entities for a
component that appears later are added then, once; while it is away they are unavailable.
"""

import aiohttp
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.button import ButtonEntity
from homeassistant.components.event import EventEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.components.switch import SwitchEntity

from .client import BridgeClientError
from .entity import BridgeEntity
from .services import failure

NAMES = ("glance", "ambient", "assist")
AVAILABILITY = ("component_available", "component_unavailable")
EVENTS = {
    "glance": (
        "overlay_shown",
        "overlay_expanded",
        "overlay_minimized",
        "overlay_dismissed",
        "experience_opened",
        "experience_closed",
    ),
    "ambient": ("ambient_started", "ambient_stopped"),
    "assist": ("assist_activated", "assist_completed"),
}
ASSIST_STATES = ["idle", "wake", "listening", "processing", "responding", "executing", "error"]
WAKE_WORD_MODES = ["local", "home_assistant", "off"]


def present(coordinator):
    return set((coordinator.data or {}).get("components") or {})


def async_add_when_present(entry, coordinator, async_add_entities, build):
    """Add `build(coordinator, name)` for each component present now, and for each that appears later."""
    added = set()

    def add():
        entities = []
        for name in NAMES:
            if name in present(coordinator) and name not in added:
                added.add(name)
                entities += build(coordinator, name)
        if entities:
            async_add_entities(entities)

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))


class ComponentEntity(BridgeEntity):
    def __init__(self, coordinator, component, key):
        super().__init__(coordinator, key, None)
        self.component = component
        self._attr_translation_key = key

    @property
    def component_state(self):
        return ((self.coordinator.data or {}).get("components") or {}).get(self.component) or {}

    @property
    def available(self):
        return super().available and self.component in present(self.coordinator)

    async def send(self, command, arguments=None):
        try:
            await self.coordinator.client.command(command, **(arguments or {}))
        except (BridgeClientError, aiohttp.ClientError, TimeoutError) as exc:
            raise failure(exc) from exc


class ComponentSwitch(ComponentEntity, SwitchEntity):
    """`read(state)` is on or off; `write(value)` is the (command, arguments) that sets it."""

    def __init__(self, coordinator, component, key, read, write):
        super().__init__(coordinator, component, key)
        self._read, self._write = read, write

    @property
    def is_on(self):
        return self._read(self.component_state)

    async def async_turn_on(self, **kwargs):
        await self.send(*self._write(True))

    async def async_turn_off(self, **kwargs):
        await self.send(*self._write(False))


class ComponentSelect(ComponentEntity, SelectEntity):
    """`choices(state)` lists the options, `read(state)` is the current one, `write(option)` sets it."""

    def __init__(self, coordinator, component, key, choices, read, write, attributes=None):
        super().__init__(coordinator, component, key)
        self._choices, self._read, self._write, self._attributes = choices, read, write, attributes

    @property
    def options(self):
        return self._choices(self.component_state)

    @property
    def current_option(self):
        return self._read(self.component_state)

    @property
    def extra_state_attributes(self):
        return self._attributes(self.component_state) if self._attributes else None

    async def async_select_option(self, option):
        await self.send(*self._write(option))


class ComponentButton(ComponentEntity, ButtonEntity):
    def __init__(self, coordinator, component, key, arguments=None):
        super().__init__(coordinator, component, key)
        self._arguments = arguments

    async def async_press(self):
        await self.send(self.key, self._arguments)


class ComponentActive(ComponentEntity, BinarySensorEntity):
    @property
    def is_on(self):
        return self.component_state.get("state", "idle") != "idle"


class ComponentSensor(ComponentEntity, SensorEntity):
    def __init__(self, coordinator, component, key, read, options=None):
        super().__init__(coordinator, component, key)
        self._read = read
        if options:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = options

    @property
    def native_value(self):
        return self._read(self.component_state)


class ComponentEvents(ComponentEntity, EventEntity):
    """The events of one component, as the bridge derives them, plus its arrival and departure."""

    def __init__(self, coordinator, component):
        super().__init__(coordinator, component, f"{component}_events")
        self._attr_event_types = [*EVENTS[component], *AVAILABILITY]

    @property
    def available(self):
        return self.coordinator.last_update_success  # also tells when the component leaves

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_event_listener(self.handle))

    def handle(self, name, data):
        ours = name in EVENTS[self.component] or (
            name in AVAILABILITY and data.get("component") == self.component
        )
        if ours:
            self._trigger_event(name, data)
            self.async_write_ha_state()


def _wake_word(state):
    return state.get("wake_word") or {}


def _wake_word_mode(option):
    if option == "off":
        return "assist_set_wake_word", {"enabled": False}
    return "assist_set_wake_word", {"enabled": True, "mode": option}


def switches(coordinator, name):
    if name == "ambient":
        return [
            ComponentSwitch(
                coordinator,
                name,
                "ambient_enabled",
                lambda s: s.get("enabled"),
                lambda value: ("ambient_configure", {"enabled": value}),
            )
        ]
    if name == "assist":
        return [
            ComponentSwitch(
                coordinator,
                name,
                "assist_wake_word",
                lambda s: _wake_word(s).get("enabled"),
                lambda value: ("assist_set_wake_word", {"enabled": value}),
            )
        ]
    return []


def selects(coordinator, name):
    if name == "ambient":
        configure = lambda field: lambda option: ("ambient_configure", {field: option})  # noqa: E731
        ids = lambda s: [c for c in s.get("collections") or [] if isinstance(c, dict) and "id" in c]  # noqa: E731
        return [
            ComponentSelect(
                coordinator,
                name,
                "ambient_source",
                lambda s: ["scenic", "immich"],
                lambda s: s.get("source"),
                configure("source"),
            ),
            ComponentSelect(
                coordinator,
                name,
                "ambient_collection",
                lambda s: [c["id"] for c in ids(s)],
                lambda s: s.get("collection"),
                configure("collection"),
                attributes=lambda s: {"names": {c["id"]: c.get("name") for c in ids(s)}},
            ),
            ComponentSelect(
                coordinator,
                name,
                "ambient_style",
                lambda s: ["kenburns", "pan", "crossfade", "still"],
                lambda s: s.get("style"),
                configure("style"),
            ),
        ]
    if name == "assist":
        return [
            ComponentSelect(
                coordinator,
                name,
                "assist_wake_word_mode",
                lambda s: list(WAKE_WORD_MODES),
                lambda s: _wake_word(s).get("mode") if _wake_word(s).get("enabled") else "off",
                _wake_word_mode,
            )
        ]
    return []


def buttons(coordinator, name):
    keys = {
        "glance": ("glance_expand", "glance_minimize", "glance_dismiss"),
        "ambient": ("ambient_start", "ambient_stop", "ambient_next"),
        "assist": ("assist_activate",),
    }[name]
    return [
        ComponentButton(
            coordinator, name, key, {"source": "home_assistant"} if key == "assist_activate" else None
        )
        for key in keys
    ]


def binary_sensors(coordinator, name):
    if name == "assist":
        return []
    return [ComponentActive(coordinator, name, f"{name}_active")]


def sensors(coordinator, name):
    if name == "assist":
        return [ComponentSensor(coordinator, name, "assist_state", lambda s: s.get("state"), ASSIST_STATES)]
    if name == "glance":
        return [ComponentSensor(coordinator, name, "glance_experience", lambda s: s.get("experience"))]
    return []


def events(coordinator, name):
    return [ComponentEvents(coordinator, name)]
