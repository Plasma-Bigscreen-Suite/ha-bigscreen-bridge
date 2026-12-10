"""The Glance overlay on screen: a sensor that says which one, and buttons for a camera on it.

Glance reports the overlay on screen in `components.glance` (`state` and `active`) in every
snapshot, so these entities are right again after a reconnect or a restart, and unavailable while
the bridge is offline. A newer Glance also reports why the last overlay went away
(`last_dismissed`); with an older one those attributes are left out.
"""

from homeassistant.components.button import ButtonEntity
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.util import dt as dt_util

from .components import ComponentEntity

OVERLAY_STATES = ["none", "passive", "interactive", "fullscreen"]
ATTRIBUTES = ("overlay_id", "key", "content_type", "camera", "experience", "expandable")
DISMISSED = ("key", "content_type", "camera", "reason")


def active(state):
    """Glance's overlay on screen, or None."""
    found = state.get("active")
    return found if isinstance(found, dict) else None


def camera_on_screen(state):
    """The overlay on screen when it shows a camera, else None."""
    found = active(state)
    return found if found and found.get("content_type") == "camera" and found.get("overlay_id") else None


def expandable_camera(state):
    """The camera overlay on screen when it is passive and may be expanded, else None."""
    found = camera_on_screen(state)
    if found and found.get("presentation") == "passive" and found.get("expandable") is not False:
        return found
    return None


def overlay_state(state):
    """`none`, or the presentation of what Glance shows; None for a state this version does not know."""
    value = state.get("state")
    if value == "idle":
        return "none"
    return value if value in OVERLAY_STATES else None


def timestamp(value):
    """UTC seconds as a datetime; None for anything else."""
    if type(value) not in (int, float) or value <= 0:
        return None
    return dt_util.utc_from_timestamp(value)


def overlay_attributes(state):
    """What is on screen, and why the last overlay went away when the bridge reports it."""
    found = active(state) or {}
    attributes = {name: found.get(name) for name in ATTRIBUTES}
    expires = timestamp(found.get("expires_at"))
    attributes["expires_at"] = expires.isoformat() if expires else None
    attributes["queued"] = state.get("queued") if type(state.get("queued")) is int else None
    last = state.get("last_dismissed")
    if isinstance(last, dict):
        attributes.update({f"last_dismissed_{name}": last.get(name) for name in DISMISSED})
        at = timestamp(last.get("at"))
        attributes["last_dismissed_at"] = at.isoformat() if at else None
    return attributes


class OverlaySensor(ComponentEntity, SensorEntity):
    """Overlay on screen: none, passive, interactive or fullscreen, with what it shows."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = OVERLAY_STATES

    def __init__(self, coordinator, component):
        super().__init__(coordinator, component, "glance_overlay")

    @property
    def native_value(self):
        return overlay_state(self.component_state)

    @property
    def extra_state_attributes(self):
        return overlay_attributes(self.component_state)


class CameraButton(ComponentEntity, ButtonEntity):
    """Acts on the camera overlay on screen, by its id; unavailable while no camera is shown."""

    def __init__(self, coordinator, component, key, command, target):
        super().__init__(coordinator, component, key, needs=target)
        self._command, self._target = command, target

    async def async_press(self):
        found = self._target(self.component_state)
        if found:  # it may have gone between the state and the press
            await self.send(self._command, {"overlay_id": found["overlay_id"]})


def sensors(coordinator, name):
    return [OverlaySensor(coordinator, name)] if name == "glance" else []


def buttons(coordinator, name):
    if name != "glance":
        return []
    return [
        CameraButton(coordinator, name, "glance_dismiss_camera", "glance_dismiss", camera_on_screen),
        CameraButton(coordinator, name, "glance_expand_camera", "glance_expand", expandable_camera),
    ]
