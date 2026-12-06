"""LedFx and HyperHDR lights, and the LedFx and music auto-pause switches."""

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError

from ..snapshots import LIGHTS, SENDSPIN, snapshot
from . import entity_id, lights, push, setup, unload


@pytest.fixture
async def loaded(hass, fake_bridge, entry):
    fake_bridge.state = snapshot(lights=LIGHTS, sendspin=SENDSPIN)
    for command in ("ledfx_light", "hyperhdr_light", "ledfx_pause", "set_music_auto_pause"):
        fake_bridge.results[command] = {}
    await setup(hass, entry)
    yield entry
    await unload(hass, entry)


async def call(hass, domain, service, target, **data):
    await hass.services.async_call(domain, service, {"entity_id": target, **data}, blocking=True)


async def test_ledfx_light_state(hass, loaded):
    backlight = hass.states.get(entity_id(hass, "light", "ledfx_tv-backlight"))
    assert backlight.state == "on"
    assert backlight.attributes["brightness"] == 204
    assert backlight.attributes["effect"] == "Pitch Spectrum"
    assert backlight.attributes["effect_list"] == ["Fire", "Pitch Spectrum", "Single Color"]
    desk = hass.states.get(entity_id(hass, "light", "ledfx_desk"))
    assert desk.state == "off"
    assert desk.attributes.get("rgb_color") is None  # attributes of a light that is off are empty


async def test_ledfx_light_commands(hass, fake_bridge, loaded):
    backlight = entity_id(hass, "light", "ledfx_tv-backlight")
    await call(hass, "light", "turn_on", backlight, effect="Fire", brightness=128, rgb_color=(255, 128, 0))
    assert fake_bridge.commands[-1] == {
        "command": "ledfx_light",
        "virtual": "tv-backlight",
        "on": True,
        "effect": "fire",
        "brightness": 0.502,
        "color": "#ff8000",
    }
    await call(hass, "light", "turn_on", backlight)
    assert fake_bridge.commands[-1] == {"command": "ledfx_light", "virtual": "tv-backlight", "on": True}
    await call(hass, "light", "turn_off", backlight)
    assert fake_bridge.commands[-1] == {"command": "ledfx_light", "virtual": "tv-backlight", "on": False}
    sent = len(fake_bridge.commands)
    with pytest.raises(HomeAssistantError, match="Unknown LedFx effect"):
        await call(hass, "light", "turn_on", backlight, effect="Disco")
    assert len(fake_bridge.commands) == sent


async def test_ledfx_desk_colour(hass, fake_bridge, loaded):
    virtuals = [dict(v, active=True) for v in LIGHTS["ledfx"]["virtuals"]]
    await push(hass, fake_bridge, loaded, lights=lights(**{"ledfx.virtuals": virtuals}))
    desk = hass.states.get(entity_id(hass, "light", "ledfx_desk"))
    assert desk.state == "on"
    assert desk.attributes["rgb_color"] == (255, 128, 0)
    assert desk.attributes["brightness"] == 255


async def test_ledfx_lights_go_unavailable(hass, fake_bridge, loaded):
    backlight = entity_id(hass, "light", "ledfx_tv-backlight")
    await push(hass, fake_bridge, loaded, lights=lights(**{"ledfx.virtuals": []}))
    assert hass.states.get(backlight).state == STATE_UNAVAILABLE
    await push(hass, fake_bridge, loaded, lights=LIGHTS)
    assert hass.states.get(backlight).state == "on"
    await push(hass, fake_bridge, loaded, lights=lights(**{"ledfx.available": False}))
    assert hass.states.get(backlight).state == STATE_UNAVAILABLE
    assert hass.states.get(entity_id(hass, "switch", "ledfx_playing")).state == STATE_UNAVAILABLE


async def test_hyperhdr_light(hass, fake_bridge, loaded):
    tv = entity_id(hass, "light", "hyperhdr_0")
    wall = entity_id(hass, "light", "hyperhdr_1")
    assert hass.states.get(tv).state == "on"
    assert hass.states.get(tv).attributes["effect_list"] == ["Video", "Candle", "Rainbow swirl"]
    assert hass.states.get(wall).state == "off"

    await call(hass, "light", "turn_on", tv, rgb_color=(1, 2, 3), effect="Candle", brightness=255)
    assert fake_bridge.commands[-1] == {
        "command": "hyperhdr_light",
        "instance": 0,
        "on": True,
        "color": [1, 2, 3],
        "effect": "Candle",
        "brightness": 1.0,
    }
    await call(hass, "light", "turn_off", tv)
    assert fake_bridge.commands[-1] == {"command": "hyperhdr_light", "instance": 0, "on": False}

    instances = LIGHTS["hyperhdr"]["instances"][:1]
    await push(hass, fake_bridge, loaded, lights=lights(**{"hyperhdr.instances": instances}))
    assert hass.states.get(wall).state == STATE_UNAVAILABLE
    assert hass.states.get(tv).state == "on"


async def test_ledfx_switch(hass, fake_bridge, loaded):
    switch = entity_id(hass, "switch", "ledfx_playing")
    assert hass.states.get(switch).state == "on"
    await call(hass, "switch", "turn_off", switch)
    assert fake_bridge.commands[-1] == {"command": "ledfx_pause", "paused": True}
    await call(hass, "switch", "turn_on", switch)
    assert fake_bridge.commands[-1] == {"command": "ledfx_pause", "paused": False}
    await push(hass, fake_bridge, loaded, lights=lights(**{"ledfx.paused": True}))
    assert hass.states.get(switch).state == "off"


async def test_music_auto_pause_switch(hass, fake_bridge, loaded):
    switch = entity_id(hass, "switch", "music_auto_pause")
    assert hass.states.get(switch).state == "on"
    await call(hass, "switch", "turn_off", switch)
    assert fake_bridge.commands[-1] == {"command": "set_music_auto_pause", "enabled": False}
    await call(hass, "switch", "turn_on", switch)
    assert fake_bridge.commands[-1] == {"command": "set_music_auto_pause", "enabled": True}
    await push(hass, fake_bridge, loaded, sendspin={**SENDSPIN, "auto_pause": False})
    assert hass.states.get(switch).state == "off"
    await push(hass, fake_bridge, loaded, sendspin={**SENDSPIN, "auto_pause": None})
    assert hass.states.get(switch).state == STATE_UNAVAILABLE
