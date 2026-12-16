"""What the status sensors, binary sensors and the config flow make of the bridge's data."""

from datetime import UTC, datetime

from custom_components.bigscreen_bridge import binary_sensor, sensor
from custom_components.bigscreen_bridge.client import BridgeAuthError, BridgeClientError
from custom_components.bigscreen_bridge.config_flow import failure

from ..snapshots import DIAGNOSTICS, SENDSPIN
from . import entity


def test_discovery_states():
    assert sensor._discovery(entity()) is None
    assert sensor._discovery(entity(diagnostics={"discovery": {"enabled": False}})) == "disabled"
    assert sensor._discovery(entity(diagnostics={"discovery": {"enabled": True, "announced": True}})) == (
        "announced"
    )
    assert sensor._discovery(entity(diagnostics={"discovery": {"enabled": True}})) == "not_announced"


def test_mqtt_states():
    assert sensor._mqtt(entity()) is None
    assert sensor._mqtt(entity(diagnostics={"mqtt": {"configured": False}})) == "not_configured"
    assert sensor._mqtt(entity(diagnostics={"mqtt": {"configured": True, "connected": True}})) == "online"
    assert sensor._mqtt(entity(diagnostics={"mqtt": {"configured": True, "connected": False}})) == "offline"


def test_latest_warning():
    assert sensor._latest_warning(entity(diagnostics=DIAGNOSTICS)) == {
        "latest": "w",
        "latest_at": "2026-12-05T10:00:00+00:00",
    }
    assert sensor._latest_warning(entity(diagnostics={"warnings": []})) == {"latest": None}
    assert sensor._warnings(entity(diagnostics=DIAGNOSTICS)) == 1
    assert sensor._warnings(entity(diagnostics={"service": {}})) is None


def test_volume_started_and_now_playing_values():
    assert sensor._volume(entity({"audio": {"available": True, "volume": 0.4}})) == 40
    assert sensor._volume(entity({"audio": {"available": False, "volume": 0.4}})) is None
    assert sensor._volume(entity({"audio": {"available": True, "volume": None}})) is None
    assert sensor._started(entity(diagnostics=DIAGNOSTICS)) == datetime(2026, 12, 5, 9, tzinfo=UTC)
    assert sensor._started(entity(diagnostics={"service": {}})) is None
    assert sensor._playing_app(entity({})) is None
    assert sensor._playing_app(entity({"now_playing": None})) == "Nothing playing"
    assert sensor._playing_app(entity({"now_playing": {"app": "stremio"}})) == "Stremio TV"
    assert sensor._playing_app(entity({"now_playing": {"app": "spotify"}})) == "Other player"
    assert sensor._now_playing_title(entity({"now_playing": {"title": "x" * 300}})) == "x" * 255
    assert sensor._now_playing_title(entity({"now_playing": {"title": ""}})) is None
    assert sensor._now_playing_title(entity({"now_playing": None})) is None


def test_sendspin_status_is_one_of_the_known_values():
    assert sensor._sendspin_status(entity({"sendspin": SENDSPIN})) == "connected"
    assert sensor._sendspin_status(entity({"sendspin": {**SENDSPIN, "status": "weird"}})) is None
    attributes = sensor._sendspin_attributes(entity({"sendspin": SENDSPIN}))
    assert attributes["supervisor"] == "running"
    assert attributes["exit_code"] is None
    assert attributes["player_id"] == "local-ma-player"
    assert sensor._sendspin_attributes(entity({}))["supervisor"] is None


def test_the_speaker_held_for_a_video_app_is_a_known_status():
    held = {**SENDSPIN, "status": "held", "hold_reason": "vacuumtube", "supervisor": {"state": "held"}}
    assert sensor._sendspin_status(entity({"sendspin": held})) == "held"
    attributes = sensor._sendspin_attributes(entity({"sendspin": held}))
    assert attributes["hold_reason"] == "vacuumtube"
    assert attributes["supervisor"] == "held"
    assert sensor._sendspin_attributes(entity({"sendspin": SENDSPIN}))["hold_reason"] is None  # older bridge


def test_health_and_display():
    assert binary_sensor._health(entity()) is None
    assert binary_sensor._health(entity(diagnostics=DIAGNOSTICS)) is False
    assert binary_sensor._health(entity(diagnostics={"service": {"health": "degraded"}})) is True
    assert binary_sensor._display(entity({"power": {"display": {"display_on": True}}})) is True
    assert binary_sensor._display(entity({})) is None


def test_failure_maps_errors_to_form_keys():
    assert failure(BridgeAuthError("x", "rate_limited")) == "too_many_attempts"
    assert failure(BridgeAuthError("x")) == "invalid_auth"
    assert failure(BridgeClientError("x")) == "cannot_connect"
