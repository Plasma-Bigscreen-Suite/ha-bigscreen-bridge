"""Entities for Glance, Ambient, Assist and Couchloom Cast, created only for components the
television reports.

A component is present while the bridge's snapshot has its key in `components`. Entities for a
component that appears later are added then, once; while it is away they are unavailable.
"""

import re

import aiohttp
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.button import ButtonEntity
from homeassistant.components.event import EventEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory, UnitOfTime

from .client import BridgeClientError
from .const import AMBIENT_CHOICES
from .entity import BridgeEntity
from .services import failure
from .services import send as send_command

NAMES = ("glance", "ambient", "assist", "cast")
AVAILABILITY = ("component_available", "component_unavailable")
EVENTS = {
    "glance": (
        "overlay_shown",
        "overlay_expanded",
        "overlay_minimized",
        "overlay_dismissed",
        "overlay_updated",  # a keyed show changed what is on screen in place (overlay_lifecycle)
        "overlay_hidden",  # a higher priority overlay took the screen; this one waits (idem)
        "experience_opened",
        "experience_closed",
    ),
    "ambient": ("ambient_started", "ambient_stopped"),
    "assist": (
        "assist_activated",
        "assist_completed",
        # Voice timers on the television's device (timers.py), set through Assist.
        "timer_started",
        "timer_updated",
        "timer_cancelled",
        "timer_finished",
    ),
    "cast": (),  # Couchloom Cast reports its state only; its event entity tells arrival and departure
}
CAMERA_KEY = "camera_on_screen"  # the Glance overlay key of a camera chosen in the select
NO_CAMERA = "none"
CAMERA_ENTITY = re.compile(r"camera\.[a-z0-9_]{1,255}")
ASSIST_STATES = ["idle", "wake", "listening", "processing", "responding", "executing", "error"]
# Couchloom Cast's states (its redacted view for Home Assistant, bigscreen-bridge docs/protocol.md).
CAST_STATES = ["idle", "starting", "degraded", "opening", "ready", "playing", "paused"]
CAST_PLAYING = ("status", "media_type", "player", "title", "source", "live", "duration", "sender_role")
WAKE_WORD_MODES = ["local", "home_assistant", "off"]
# Selects for Ambient settings it reports in its state, beyond source, collection and style:
# setting -> shown by default. Ambient 0.5 added these; with an older Ambient, which does not
# report them, they are unavailable. A setting Ambient adds later is one line here (with its
# values in const.AMBIENT_CHOICES and its names in strings.json).
AMBIENT_SELECTS = {
    "min_resolution": True,
    "picture_shape": True,
    "burn_in_protection": True,
    "clock_position": False,  # burn_in_protection sets it; for fine tuning only
    "text_color": False,
    "scenery": True,  # photos or moving footage; the Ambient release after 0.5.0
}


def present(coordinator):
    return set((coordinator.data or {}).get("components") or {})


def async_add_when_present(entry, coordinator, async_add_entities, build):
    """Add `build(coordinator, name)` for each component present now, and for each that appears later."""
    added = set()

    def add():
        entities = []
        for name in NAMES:
            if name in present(coordinator) and name not in added:
                built = build(coordinator, name)
                # A component without entities here now may report a feature later (Glance's camera).
                if built:
                    added.add(name)
                    entities += built
        if entities:
            async_add_entities(entities)

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))


class ComponentEntity(BridgeEntity):
    """`needs(state)`: whether this version of the component has what the entity uses."""

    def __init__(self, coordinator, component, key, needs=None, category=None, enabled=True):
        super().__init__(coordinator, key, None)
        self.component = component
        self._attr_translation_key = key
        self._needs = needs
        self._attr_entity_category = category
        self._attr_entity_registry_enabled_default = enabled

    @property
    def component_state(self):
        return ((self.coordinator.data or {}).get("components") or {}).get(self.component) or {}

    @property
    def available(self):
        return (
            super().available
            and self.component in present(self.coordinator)
            and (self._needs is None or bool(self._needs(self.component_state)))
        )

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

    def __init__(self, coordinator, component, key, choices, read, write, attributes=None, **options):
        super().__init__(coordinator, component, key, **options)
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


def shows_cameras(state):
    """Glance reports `show` and the `camera` experience, so it can show a camera entity."""
    capabilities, experiences = state.get("capabilities"), state.get("experiences")
    return (
        isinstance(capabilities, list)
        and "show" in capabilities
        and isinstance(experiences, list)
        and any(isinstance(item, dict) and item.get("id") == "camera" for item in experiences)
    )


class CameraSelect(ComponentEntity, SelectEntity):
    """Camera on screen: a camera shows for the `camera_duration` option (unset: the television's
    default, 30 s; 0: until dismissed), None closes it.

    The options are friendly names; the entity ids behind them are in the `cameras` attribute and
    stay the same when a camera is renamed. The current option is what Glance shows: the camera it
    names in `active.camera`, or, from an older Glance that does not, the camera this select sent
    while its overlay is up.
    """

    def __init__(self, coordinator, component):
        super().__init__(coordinator, component, "glance_camera")
        self._sent = None  # the camera this select showed last

    def _offered(self):
        """Entity id -> option: `television_cameras`, else every camera; plus the one on screen."""
        hass = self.coordinator.hass
        ids = list(self.coordinator.entry.options.get("television_cameras") or [])
        ids = ids or sorted(state.entity_id for state in hass.states.async_all("camera"))
        shown = self._shown()
        if shown and shown not in ids:
            ids.append(shown)
        names = {}
        for entity_id in ids:
            state = hass.states.get(entity_id)
            names[entity_id] = state.name if state else entity_id
        taken = [name.casefold() for name in names.values()]
        # Two cameras with one name, or one called "None", are told apart by their entity id.
        return {
            entity_id: f"{name} ({entity_id})"
            if taken.count(name.casefold()) > 1 or name.casefold() == NO_CAMERA
            else name
            for entity_id, name in names.items()
        }

    def _shown(self):
        active = self.component_state.get("active")
        if not isinstance(active, dict) or active.get("content_type") != "camera":
            return None
        if "camera" in active:
            camera = active["camera"]
            return camera if isinstance(camera, str) and CAMERA_ENTITY.fullmatch(camera) else None
        return self._sent if active.get("key") == CAMERA_KEY else None

    @property
    def options(self):
        return [NO_CAMERA, *self._offered().values()]

    @property
    def current_option(self):
        shown = self._shown()
        return self._offered()[shown] if shown else NO_CAMERA

    @property
    def extra_state_attributes(self):
        return {"cameras": {option: entity_id for entity_id, option in self._offered().items()}}

    async def async_select_option(self, option):
        try:
            if option == NO_CAMERA:
                if self._shown():
                    await self.send(
                        "glance_dismiss", {"overlay_id": self.component_state["active"]["overlay_id"]}
                    )
                return
            entity_id = {name: entity_id for entity_id, name in self._offered().items()}[option]
            arguments = {"content": {"type": "camera", "entity": entity_id}, "key": CAMERA_KEY}
            # The `camera_duration` option: seconds, 0 until dismissed; unset, Glance's default (30 s).
            duration = self.coordinator.entry.options.get("camera_duration")
            if duration is not None:
                arguments["duration"] = duration
            await send_command(self.coordinator.hass, self.coordinator, "glance_show", arguments)
            self._sent = entity_id
        finally:
            # A refused camera goes back to what is really shown, usually None.
            self.async_write_ha_state()


class ComponentNumber(ComponentEntity, NumberEntity):
    """A whole-number setting `field` of the component, set with `command`."""

    _attr_mode = NumberMode.BOX
    _attr_native_step = 1

    def __init__(self, coordinator, component, key, command, field, low, high, unit, **options):
        super().__init__(coordinator, component, key, **options)
        self._command, self._field = command, field
        self._attr_native_min_value, self._attr_native_max_value = low, high
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self):
        value = self.component_state.get(self._field)
        return value if type(value) in (int, float) else None

    async def async_set_native_value(self, value):
        await self.send(self._command, {self._field: round(value)})


class ComponentButton(ComponentEntity, ButtonEntity):
    def __init__(self, coordinator, component, key, arguments=None, **options):
        super().__init__(coordinator, component, key, **options)
        self._arguments = arguments

    async def async_press(self):
        await self.send(self.key, self._arguments)


class ComponentActive(ComponentEntity, BinarySensorEntity):
    @property
    def is_on(self):
        return self.component_state.get("state", "idle") != "idle"


class ComponentSensor(ComponentEntity, SensorEntity):
    def __init__(self, coordinator, component, key, read, options=None, attributes=None, **settings):
        super().__init__(coordinator, component, key, **settings)
        self._read, self._attributes = read, attributes
        if options:
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = options

    @property
    def native_value(self):
        return self._read(self.component_state)

    @property
    def extra_state_attributes(self):
        return self._attributes(self.component_state) if self._attributes else None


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
    if name == "glance":
        state = ((coordinator.data or {}).get("components") or {}).get("glance") or {}
        return [CameraSelect(coordinator, name)] if shows_cameras(state) else []
    if name == "ambient":
        configure = lambda field: lambda option: ("ambient_configure", {field: option})  # noqa: E731
        ids = lambda s: [c for c in s.get("collections") or [] if isinstance(c, dict) and "id" in c]  # noqa: E731
        return [
            ComponentSelect(
                coordinator,
                name,
                "ambient_source",
                lambda s: list(AMBIENT_CHOICES["source"]),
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
                _styles,
                lambda s: s.get("style"),
                configure("style"),
            ),
            *(
                ComponentSelect(
                    coordinator,
                    name,
                    f"ambient_{field}",
                    lambda s, field=field: list(AMBIENT_CHOICES[field]),
                    lambda s, field=field: s.get(field),
                    configure(field),
                    needs=lambda s, field=field: field in s,
                    category=EntityCategory.CONFIG,
                    enabled=enabled,
                )
                for field, enabled in AMBIENT_SELECTS.items()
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


def _styles(state):
    """Ambient's styles; `panorama` only from an Ambient that has it, which also reports `picture_shape`."""
    return [s for s in AMBIENT_CHOICES["style"] if s != "panorama" or "picture_shape" in state]


def push_to_talk(state):
    """Assist 0.5 or later: it lists `finish`, and has `toggle` and `activate` with a `mode`."""
    capabilities = state.get("capabilities")
    return isinstance(capabilities, list) and "finish" in capabilities


def buttons(coordinator, name):
    if name == "cast":
        # Available only while the owner lets Home Assistant stop playback.
        return [ComponentButton(coordinator, name, "cast_stop", needs=cast_may_stop)]
    keys = {
        "glance": ("glance_expand", "glance_minimize", "glance_dismiss"),
        "ambient": ("ambient_start", "ambient_stop", "ambient_next"),
        "assist": ("assist_activate", "assist_cancel"),
    }[name]
    found = [
        ComponentButton(
            coordinator, name, key, {"source": "home_assistant"} if key == "assist_activate" else None
        )
        for key in keys
    ]
    if name == "assist":
        # One button that starts a turn or stops it, for a physical switch; hidden by default.
        found.append(
            ComponentButton(
                coordinator,
                name,
                "assist_toggle",
                {"source": "home_assistant"},
                needs=push_to_talk,
                enabled=False,
            )
        )
    return found


def numbers(coordinator, name):
    if name != "ambient":
        return []
    return [
        ComponentNumber(
            coordinator,
            name,
            "ambient_relocate_minutes",
            "ambient_configure",
            "relocate_minutes",
            1,
            60,
            UnitOfTime.MINUTES,
            needs=lambda s: "relocate_minutes" in s,
            category=EntityCategory.CONFIG,
            enabled=False,  # burn_in_protection sets it; for fine tuning only
        )
    ]


def _pictures(state):
    pictures = state.get("pictures")
    return pictures if isinstance(pictures, dict) else {}


def _footage(state):
    footage = state.get("footage")
    return footage if isinstance(footage, dict) else {}


def cast_shared(state):
    """Whether the owner shares Couchloom Cast with Home Assistant; until then nothing is shown."""
    return state.get("enabled") is True


def _cast_playing(state):
    """What plays, as Couchloom Cast reports it: nothing of a private session but that it is one."""
    now = state.get("now_playing")
    if not isinstance(now, dict):
        return dict.fromkeys(("private", *CAST_PLAYING))
    if now.get("private") is not False:
        return {"private": True, **dict.fromkeys(CAST_PLAYING), "status": now.get("status")}
    return {"private": False, **{key: now.get(key) for key in CAST_PLAYING}}


def _cast_attributes(state):
    cec = state.get("cec") if isinstance(state.get("cec"), dict) else {}
    return {
        **_cast_playing(state),
        "controls": list(state.get("controls") or []),
        "volume_mode": state.get("volume_mode"),
        "pending_requests": state.get("pending_requests"),
        "cec_connected": cec.get("connected"),
        "tv_power": cec.get("tv_power"),
        "tv_active_source": cec.get("active_source"),
    }


def cast_may_stop(state):
    return cast_shared(state) and "stop" in state.get("controls", ())


def binary_sensors(coordinator, name):
    if name == "assist":
        return []
    if name == "cast":
        return [ComponentActive(coordinator, name, "cast_active", needs=cast_shared)]
    return [ComponentActive(coordinator, name, f"{name}_active")]


def sensors(coordinator, name):
    if name == "cast":
        # No media player: what Couchloom Cast opened plays in an application whose own player
        # (VacuumTube, Stremio TV ...) this integration already has. These only say what Cast did.
        return [
            ComponentSensor(
                coordinator,
                name,
                "cast_state",
                lambda s: s.get("state"),
                CAST_STATES,
                attributes=_cast_attributes,
                needs=cast_shared,
            ),
            ComponentSensor(
                coordinator, name, "cast_queue", lambda s: s.get("queue_length"), needs=cast_shared
            ),
        ]
    if name == "assist":
        return [
            ComponentSensor(
                coordinator,
                name,
                "assist_state",
                lambda s: s.get("state"),
                ASSIST_STATES,
                # How the turn listens (`listen` or `hold`), from Assist 0.5; None between turns.
                attributes=lambda s: {"mode": s.get("mode")},
            )
        ]
    if name == "ambient":
        return [
            ComponentSensor(
                coordinator,
                name,
                "ambient_pictures",
                lambda s: _pictures(s).get("eligible"),
                attributes=lambda s: {
                    key: _pictures(s).get(key)
                    for key in ("total", "too_small", "unknown_size", "not_panorama", "showing_all")
                },
                needs=lambda s: bool(_pictures(s)),
                category=EntityCategory.DIAGNOSTIC,
                enabled=False,
            ),
            # The scene of moving footage on screen (None for photos), with what Ambient has.
            ComponentSensor(
                coordinator,
                name,
                "ambient_footage",
                lambda s: _footage(s).get("scene"),
                attributes=lambda s: {key: _footage(s).get(key) for key in ("available", "offline")},
                needs=lambda s: bool(_footage(s)),
                category=EntityCategory.DIAGNOSTIC,
                enabled=False,
            ),
        ]
    return [ComponentSensor(coordinator, name, "glance_experience", lambda s: s.get("experience"))]


def events(coordinator, name):
    return [ComponentEvents(coordinator, name)]
