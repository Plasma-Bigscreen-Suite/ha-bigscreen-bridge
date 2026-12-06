"""Pure functions of the integration, called with plain objects: no `hass`, no sockets."""

from types import SimpleNamespace


def entity(data=None, diagnostics=None):
    """What the value functions of the sensors read: an entity with its coordinator."""
    data = data or {}
    return SimpleNamespace(
        coordinator=SimpleNamespace(data=data, diagnostics=diagnostics),
        diagnostics=diagnostics or {},
        lights=lambda name: (data.get("lights") or {}).get(name) or {},
    )
