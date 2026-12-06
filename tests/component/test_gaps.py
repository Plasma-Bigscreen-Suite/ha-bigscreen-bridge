"""Paths the bridge repository's tests against the real bridge do not reach."""

import copy
from unittest.mock import AsyncMock

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.bigscreen_bridge.client import BridgeAuthError
from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.media_player import music_assistant_entity_id

from ..fake_bridge import DEVICE_ID
from ..snapshots import LIGHTS, app, snapshot
from . import push


def entity_id(hass, domain, key):
    found = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{DEVICE_ID}_{key}")
    assert found, key
    return found


async def setup(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def unload(hass, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def lights(**changes):
    """LIGHTS with `section.key` values replaced, e.g. lights(**{"hyperhdr.available": False})."""
    state = copy.deepcopy(LIGHTS)
    for path, value in changes.items():
        section, key = path.split(".")
        state[section][key] = value
    return state


def music_assistant(hass, player_id="local-ma-player"):
    return er.async_get(hass).async_get_or_create("media_player", "music_assistant", player_id).entity_id


async def test_hyperhdr_output_is_unavailable_while_hyperhdr_is_down(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(lights=lights(**{"hyperhdr.available": False}))
    await setup(hass, entry)
    output = entity_id(hass, "binary_sensor", "hyperhdr_output")
    assert hass.states.get(output).state == STATE_UNAVAILABLE

    await push(hass, fake_bridge, entry, lights=LIGHTS)
    assert hass.states.get(output).state == "off"
    await unload(hass, entry)


async def test_light_sensors_follow_their_service(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(lights=LIGHTS)
    await setup(hass, entry)
    devices = entity_id(hass, "sensor", "ledfx_devices")
    state = hass.states.get(devices)
    assert state.state == "6"
    assert state.attributes["total"] == 7
    assert state.attributes["offline"] == ["right-controller"]

    await push(hass, fake_bridge, entry, lights=lights(**{"ledfx.available": False}))
    assert hass.states.get(devices).state == STATE_UNAVAILABLE
    await unload(hass, entry)


async def test_a_scene_disappears_with_its_ledfx_scene(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(lights=LIGHTS)
    fake_bridge.results["ledfx_scene"] = {}
    await setup(hass, entry)
    scene = entity_id(hass, "scene", "ledfx_scene_blade-scene")
    assert hass.states.get(scene).state != STATE_UNAVAILABLE

    await hass.services.async_call("scene", "turn_on", {"entity_id": scene}, blocking=True)
    assert fake_bridge.commands[-1] == {"command": "ledfx_scene", "scene": "blade-scene", "active": True}

    await push(hass, fake_bridge, entry, lights=lights(**{"ledfx.scenes": []}))
    assert hass.states.get(scene).state == STATE_UNAVAILABLE
    await unload(hass, entry)


async def test_diagnostics_auth_failure_starts_reauthentication(hass, fake_bridge, setup_entry, monkeypatch):
    coordinator = setup_entry.runtime_data
    monkeypatch.setattr(coordinator.client, "command", AsyncMock(side_effect=BridgeAuthError("revoked")))
    with pytest.raises(BridgeAuthError):
        await coordinator.refresh_diagnostics()

    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert coordinator.last_update_success is False
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_music_assistant_player_is_found_in_the_registry(hass):
    created = music_assistant(hass)
    assert music_assistant_entity_id(hass, "local-ma-player") == created
    assert music_assistant_entity_id(hass, "someone-else") is None


async def test_couchside_shows_music_assistants_album_artist_and_position_time(hass, fake_bridge, entry):
    music = music_assistant(hass)
    updated = dt_util.utcnow().replace(microsecond=0)
    hass.states.async_set(
        music,
        "playing",
        {
            "media_title": "Be Mine",
            "media_album_artist": "Ofenbach",
            "media_position_updated_at": updated,
            "supported_features": 0,
        },
    )
    fake_bridge.state = snapshot(
        active_app="couchside",
        apps=[app("couchside", running=True, ma_player_id="local-ma-player")],
    )
    await setup(hass, entry)
    tv = hass.states.get(entity_id(hass, "media_player", "active"))
    assert tv.state == "playing"
    assert tv.attributes["media_title"] == "Be Mine"
    assert tv.attributes["media_album_artist"] == "Ofenbach"
    assert tv.attributes["media_position_updated_at"] == updated
    await unload(hass, entry)


async def test_entity_picture_falls_back_to_the_players_own(hass, fake_bridge, entry):
    media = {"state": "playing", "title": "Film", "type": "movie", "poster": "http://tv.local/p.jpg"}
    fake_bridge.state = snapshot(
        active_app="stremio",
        apps=[app("stremio", running=True, control_available=True, media=media, album_artist=None)],
    )
    await setup(hass, entry)
    tv = hass.states.get(entity_id(hass, "media_player", "active"))
    assert tv.state == "playing"
    assert tv.attributes["entity_picture"].startswith("/api/media_player_proxy/")
    assert "media_album_artist" not in tv.attributes
    await unload(hass, entry)


async def test_an_app_player_refuses_other_apps_media(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(
        apps=[
            app("stremio", running=True, control_available=True, content_types=["stremio_movie", "special"])
        ]
    )
    await setup(hass, entry)
    stremio = entity_id(hass, "media_player", "stremio")
    sent = len(fake_bridge.commands)
    for media_type, media_id, message in (
        ("app", "flimmer", "Unsupported app for this player"),
        ("flimmer_channel", "arte", "Unsupported media type for this app player"),
        ("special", "x", "Unsupported media type for this app player"),
    ):
        with pytest.raises(HomeAssistantError, match=message):
            await hass.services.async_call(
                "media_player",
                "play_media",
                {"entity_id": stremio, "media_content_type": media_type, "media_content_id": media_id},
                blocking=True,
            )
    assert len(fake_bridge.commands) == sent
    await unload(hass, entry)
