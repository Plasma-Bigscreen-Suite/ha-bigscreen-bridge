"""Refused origins and the Glance camera feature, as plain functions."""

import pytest

from custom_components.bigscreen_bridge.client import BridgeClientError, refused_origin
from custom_components.bigscreen_bridge.components import shows_cameras
from custom_components.bigscreen_bridge.services import failure, first_origin, origin_of


@pytest.mark.parametrize(
    "error,origin",
    [
        ({"code": "untrusted", "origin": "http://ha.local:8123"}, "http://ha.local:8123"),
        ({"code": "untrusted", "origin": "http://[fd00::1]:8123"}, "http://[fd00::1]:8123"),
        ({"code": "untrusted", "origin": "http://HA.local:8123"}, None),
        ({"code": "untrusted", "origin": "http://ha.local:8123/x"}, None),
        ({"code": "untrusted", "origin": ["http://ha.local:8123"]}, None),
        ({"code": "untrusted"}, None),
        ({"code": "busy", "origin": "http://ha.local:8123"}, None),
    ],
)
def test_only_a_wellformed_untrusted_origin_is_kept(error, origin):
    assert refused_origin(error) == origin


@pytest.mark.parametrize(
    "url,origin",
    [
        ("http://ha.local:8123/api/x?authSig=1", "http://ha.local:8123"),
        ("https://HA.example/a.jpg", "https://ha.example:443"),
        ("http://ha.example", "http://ha.example:80"),
        ("http://[FD00::1]:8123/x", "http://[fd00::1]:8123"),
    ],
)
def test_origins_are_written_as_glance_writes_them(url, origin):
    assert origin_of(url) == origin


def test_the_first_url_of_a_request_names_the_origin():
    camera = {
        "type": "camera",
        "entity": "camera.a",
        "sources": [{"kind": "hls", "url": "http://ha.lan:8123/x"}],
    }
    assert first_origin({"content": camera, "key": "k"}) == "http://ha.lan:8123"
    grid = {"experience": "cameras", "params": {"cameras": [{"entity": "camera.a"}, camera]}}
    assert first_origin(grid) == "http://ha.lan:8123"
    assert (
        first_origin({"content": {"type": "image", "url": "https://p.example/a"}}) == "https://p.example:443"
    )
    assert first_origin({"content": {"type": "notification", "title": "x", "url": 5}}) is None
    assert first_origin({}) is None


def test_failures_are_translated():
    named = failure(BridgeClientError("m", "untrusted", "http://ha.lan:8123"), "http://other.lan:80")
    assert named.translation_key == "untrusted_origin"
    assert named.translation_placeholders == {"origin": "http://ha.lan:8123"}
    assert failure(BridgeClientError("m", "untrusted"), "http://other.lan:80").translation_placeholders == {
        "origin": "http://other.lan:80"
    }
    assert failure(BridgeClientError("m", "untrusted")).translation_key == "command_failed"
    assert failure(BridgeClientError("m", "unsupported")).translation_key == "component_unavailable"
    assert failure(TimeoutError()).translation_placeholders == {"code": "unavailable"}


@pytest.mark.parametrize(
    "state,expected",
    [
        ({"capabilities": ["show"], "experiences": [{"id": "camera"}]}, True),
        ({"capabilities": ["show"], "experiences": [{"id": "cameras"}, "camera"]}, False),
        ({"capabilities": ["open"], "experiences": [{"id": "camera"}]}, False),
        ({"capabilities": "show", "experiences": [{"id": "camera"}]}, False),
        ({"capabilities": ["show"]}, False),
        ({}, False),
    ],
)
def test_the_camera_feature(state, expected):
    assert shows_cameras(state) is expected
