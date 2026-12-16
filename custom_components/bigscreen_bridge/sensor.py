"""Bridge status, what is playing, Sendspin and LED-light sensors on the TV device."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.util import dt as dt_util

from . import components, overlay
from .entity import APP_NAMES, BridgeEntity, light_sections


class StatusSensor(BridgeEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, key, name, value, icon=None, attributes=None, **attrs):
        super().__init__(coordinator, key, name)
        self._value, self._attributes = value, attributes
        self._attr_icon = icon
        for attr, setting in attrs.items():
            setattr(self, "_attr_" + attr, setting)

    @property
    def native_value(self):
        return self._value(self)

    @property
    def extra_state_attributes(self):
        return self._attributes(self) if self._attributes else None


class LightSensor(StatusSensor):
    """Unavailable while its service is not answering."""

    _attr_entity_category = None

    def __init__(self, coordinator, section, *args, **kwargs):
        super().__init__(coordinator, *args, **kwargs)
        self.section = section

    @property
    def available(self):
        return super().available and bool(self.lights(self.section).get("available"))


def _discovery(entity):
    discovery = entity.diagnostics.get("discovery") or {}
    if not discovery:
        return None
    return (
        "disabled"
        if not discovery.get("enabled")
        else "announced"
        if discovery.get("announced")
        else "not_announced"
    )


def _mqtt(entity):
    mqtt = entity.diagnostics.get("mqtt") or {}
    if not mqtt:
        return None
    return (
        "not_configured" if not mqtt.get("configured") else "online" if mqtt.get("connected") else "offline"
    )


def _started(entity):
    value = (entity.diagnostics.get("service") or {}).get("started_at")
    return dt_util.parse_datetime(value) if value else None


def _volume(entity):
    audio = entity.coordinator.data.get("audio") or {}
    return (
        round(audio["volume"] * 100) if audio.get("available") and audio.get("volume") is not None else None
    )


def _warnings(entity):
    rows = entity.diagnostics.get("warnings")
    return None if rows is None else len(rows)


def _latest_warning(entity):
    rows = entity.diagnostics.get("warnings") or []
    return {"latest": rows[-1].get("message"), "latest_at": rows[-1].get("at")} if rows else {"latest": None}


SENDSPIN_STATUSES = [
    "not_running",
    "waiting_for_server",
    "connected",
    "pairing_required",
    "pairing_failed",
    "held",  # the speaker is off while a video app is in front
]
NOW_PLAYING_FIELDS = (
    "state",
    "artist",
    "album",
    "album_artist",
    "genre",
    "image_url",
    "position",
    "duration",
)


def _playing_app(entity):
    data = entity.coordinator.data
    if "now_playing" not in data:
        return None  # an older bridge does not say
    now = data["now_playing"]
    if not now:
        return "Nothing playing"
    return APP_NAMES.get(now.get("app"), "Other player")


def _now_playing_title(entity):
    title = (entity.coordinator.data.get("now_playing") or {}).get("title")
    return title[:255] if isinstance(title, str) and title else None


def _now_playing_attributes(entity):
    now = entity.coordinator.data.get("now_playing") or {}
    return {"app": APP_NAMES.get(now.get("app"), now.get("app"))} | {
        key: now.get(key) for key in NOW_PLAYING_FIELDS
    }


def sendspin(entity):
    """`snapshot.sendspin`, or {} when this bridge does not report it."""
    return entity.coordinator.data.get("sendspin") or {}


def _sendspin_status(entity):
    status = sendspin(entity).get("status")
    return status if status in SENDSPIN_STATUSES else None


def _sendspin_attributes(entity):
    state = sendspin(entity)
    keys = (
        "port",
        "listening",
        "server_address",
        "server_name",
        "player_id",
        "pairing_code",
        "pairing_error",
        "hold_reason",
    )
    return {key: state.get(key) for key in keys} | {
        "supervisor": (state.get("supervisor") or {}).get("state"),
        "exit_code": (state.get("supervisor") or {}).get("exit_code"),
        "last_log": state.get("last_log"),
    }


def entities(coordinator):
    found = [
        StatusSensor(
            coordinator,
            "version",
            "Bridge version",
            lambda e: (e.diagnostics.get("service") or {}).get("version"),
            icon="mdi:tag",
        ),
        StatusSensor(
            coordinator, "started", "Bridge started", _started, device_class=SensorDeviceClass.TIMESTAMP
        ),
        StatusSensor(
            coordinator,
            "clients",
            "Connected clients",
            lambda e: (e.diagnostics.get("websocket") or {}).get("clients"),
            icon="mdi:lan-connect",
            state_class=SensorStateClass.MEASUREMENT,
        ),
        StatusSensor(
            coordinator,
            "discovery",
            "Discovery",
            _discovery,
            icon="mdi:access-point-network",
            device_class=SensorDeviceClass.ENUM,
            options=["announced", "not_announced", "disabled"],
        ),
        StatusSensor(
            coordinator,
            "mqtt",
            "MQTT",
            _mqtt,
            icon="mdi:transit-connection-variant",
            device_class=SensorDeviceClass.ENUM,
            options=["online", "offline", "not_configured"],
        ),
        StatusSensor(
            coordinator,
            "volume",
            "Volume",
            _volume,
            icon="mdi:volume-high",
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
        ),
        StatusSensor(
            coordinator,
            "focused_app",
            "Focused app",
            lambda e: APP_NAMES.get(e.coordinator.data.get("active_app"), "Other window"),
            icon="mdi:application",
        ),
        StatusSensor(
            coordinator,
            "windows",
            "Windows",
            lambda e: (e.diagnostics.get("kwin") or {}).get("windows"),
            icon="mdi:window-restore",
            state_class=SensorStateClass.MEASUREMENT,
        ),
        StatusSensor(
            coordinator,
            "warnings",
            "Warnings",
            _warnings,
            icon="mdi:alert-outline",
            attributes=_latest_warning,
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ]
    found += [
        StatusSensor(
            coordinator,
            "playing_app",
            "Playing app",
            _playing_app,
            icon="mdi:play-box-outline",
            entity_category=None,
        ),
        StatusSensor(
            coordinator,
            "now_playing",
            "Now playing",
            _now_playing_title,
            icon="mdi:music-box-outline",
            attributes=_now_playing_attributes,
            entity_category=None,
        ),
    ]
    if "sendspin" in coordinator.data:
        found.append(
            StatusSensor(
                coordinator,
                "sendspin",
                "Sendspin",
                _sendspin_status,
                icon="mdi:speaker-wireless",
                attributes=_sendspin_attributes,
                device_class=SensorDeviceClass.ENUM,
                options=SENDSPIN_STATUSES,
            )
        )
    sections = light_sections(coordinator)
    if "ledfx" in sections:
        devices = lambda e: e.lights("ledfx").get("devices") or {}  # noqa: E731
        found.append(
            LightSensor(
                coordinator,
                "ledfx",
                "ledfx_devices",
                "LedFx devices online",
                lambda e: devices(e).get("online"),
                icon="mdi:led-strip-variant",
                attributes=lambda e: {
                    "total": devices(e).get("total"),
                    "offline": devices(e).get("offline", []),
                },
                state_class=SensorStateClass.MEASUREMENT,
            )
        )
    if "hyperhdr" in sections:
        found.append(
            LightSensor(
                coordinator,
                "hyperhdr",
                "hyperhdr_grabber",
                "HyperHDR grabber",
                lambda e: e.lights("hyperhdr").get("grabber") or "none",
                icon="mdi:video-input-hdmi",
                attributes=lambda e: {"last_error": e.lights("hyperhdr").get("last_error")},
            )
        )
    return found


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(entities(entry.runtime_data))
    components.async_add_when_present(entry, entry.runtime_data, async_add_entities, components.sensors)
    components.async_add_when_present(entry, entry.runtime_data, async_add_entities, overlay.sensors)
