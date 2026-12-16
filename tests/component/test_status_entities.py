"""Every status sensor and binary sensor of a television that reports everything."""

from ..snapshots import LIGHTS, SENDSPIN, snapshot
from . import entity_id, push, setup, unload


async def test_status_entities(hass, fake_bridge, entry):
    now_playing = {"app": "couchside", "title": "Be Mine", "artist": "Ofenbach", "state": "playing"}
    fake_bridge.state = snapshot(lights=LIGHTS, sendspin=SENDSPIN, now_playing=now_playing)
    await setup(hass, entry)

    def state(domain, key):
        return hass.states.get(entity_id(hass, domain, key))

    assert state("sensor", "version").state == "0.4.0"
    assert state("sensor", "started").state == "2026-12-05T09:00:00+00:00"
    assert state("sensor", "clients").state == "1"
    assert state("sensor", "discovery").state == "announced"
    assert state("sensor", "mqtt").state == "not_configured"
    assert state("sensor", "volume").state == "40"
    assert state("sensor", "focused_app").state == "Other window"
    assert state("sensor", "windows").state == "2"
    warnings = state("sensor", "warnings")
    assert warnings.state == "1"
    assert warnings.attributes["latest"] == "w"
    assert state("sensor", "playing_app").state == "Couchside"
    playing = state("sensor", "now_playing")
    assert playing.state == "Be Mine"
    assert playing.attributes["app"] == "Couchside"
    assert playing.attributes["artist"] == "Ofenbach"
    sendspin = state("sensor", "sendspin")
    assert sendspin.state == "connected"
    assert sendspin.attributes["server_name"] == "Music Assistant"
    assert sendspin.attributes["supervisor"] == "running"
    assert state("sensor", "ledfx_devices").state == "6"
    grabber = state("sensor", "hyperhdr_grabber")
    assert grabber.state == "V4L2:USB capture"
    assert grabber.attributes["last_error"] == "VIDIOC_QBUF error"

    assert state("binary_sensor", "health").state == "off"
    assert state("binary_sensor", "display").state == "on"
    assert state("binary_sensor", "sendspin_connection").state == "on"
    assert state("binary_sensor", "sendspin_stream").state == "off"
    assert state("binary_sensor", "ledfx_service").state == "on"
    assert state("binary_sensor", "hyperhdr_service").state == "on"
    assert state("binary_sensor", "hyperhdr_output").state == "off"

    without_grabber = {**LIGHTS, "hyperhdr": {**LIGHTS["hyperhdr"], "grabber": None}}
    await push(hass, fake_bridge, entry, active_app="stremio", lights=without_grabber)
    assert state("sensor", "focused_app").state == "Stremio TV"
    held = {**SENDSPIN, "status": "held", "hold_reason": "stremio", "supervisor": {"state": "held"}}
    await push(hass, fake_bridge, entry, sendspin=held)
    assert state("sensor", "sendspin").state == "held"
    assert state("sensor", "sendspin").attributes["hold_reason"] == "stremio"
    assert state("sensor", "hyperhdr_grabber").state == "none"
    await unload(hass, entry)
