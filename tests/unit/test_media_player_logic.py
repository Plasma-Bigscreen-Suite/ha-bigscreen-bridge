"""Which applications have a library, and which browse ids are accepted."""

import pytest

from custom_components.bigscreen_bridge.media_player import _BROWSE_ID, _browsable


def test_browsable():
    assert _browsable({"id": "stremio", "browse": True}) is True
    assert _browsable({"id": "flimmer", "browse": False, "hook_installed": True}) is False
    # A bridge from before the shared library contract only knew Flimmer's catalogue.
    assert _browsable({"id": "flimmer", "hook_installed": True}) is True
    assert _browsable({"id": "flimmer"}) is False
    assert _browsable({"id": "stremio", "hook_installed": True}) is False


@pytest.mark.parametrize("value", ["flimmer", "stremio/library:50", "couchside/albums", "flimmer:100"])
def test_browse_ids_accepted(value):
    assert _BROWSE_ID.fullmatch(value)


@pytest.mark.parametrize(
    "value", ["vacuumtube", "flimmer:", "stremio/UPPER", "stremio/a/b", "flimmer:12345678"]
)
def test_browse_ids_refused(value):
    assert _BROWSE_ID.fullmatch(value) is None
