"""Camera on screen: the select that shows a camera on the television, and refused origins."""

import copy

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.bigscreen_bridge import camera_sources
from custom_components.bigscreen_bridge.components import CAMERA_KEY
from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.diagnostics import async_get_config_entry_diagnostics

from ..fake_bridge import DEVICE_ID, Failure
from ..snapshots import snapshot
from . import entity_id, push, setup

GLANCE = {
    "protocol": 1,
    "component": "glance",
    "version": "1.0.0",
    "ready": True,
    "state": "idle",
    "capabilities": ["show", "open", "expand", "minimize", "dismiss", "toggle", "get_state"],
    "active": None,
    "queued": 0,
    "experience": None,
    "experiences": [{"id": "camera", "presentations": ["passive"], "params": ["entity"]}],
    "interruption": False,
}


def glance(**changes):
    return {**copy.deepcopy(GLANCE), **changes}


def on_screen(entity="camera.front_door", key=CAMERA_KEY, **extra):
    """Glance's `active` while it shows one camera; `entity=None` leaves `camera` out (older Glance)."""
    active = {
        "overlay_id": "t-1",
        "key": key,
        "content_type": "camera",
        "presentation": "passive",
        "title": None,
        "priority": 50,
        "expandable": True,
        "expires_at": None,
        **extra,
    }
    if entity is not None:
        active["camera"] = entity
    return glance(state="passive", active=active)


@pytest.fixture
def cameras(hass, monkeypatch):
    hass.states.async_set("camera.front_door", "idle", {"friendly_name": "Front door"})
    hass.states.async_set("camera.garden", "idle", {"friendly_name": "Garden"})
    hass.states.async_set("camera.yard", "idle", {"friendly_name": "Garden"})
    hass.states.async_set("camera.nothing", "idle", {"friendly_name": "None"})
    hass.config.internal_url = "http://ha.local:8123"

    async def sources(hass_, base, entity, expires):
        return [{"kind": "snapshot", "url": f"{base}/api/camera_proxy/{entity}?authSig=x"}]

    # Signing needs Home Assistant's http component; the sources themselves are tested elsewhere.
    monkeypatch.setattr(camera_sources, "camera_sources", sources)


@pytest.fixture
async def picker(hass, fake_bridge, entry, cameras):
    fake_bridge.state = snapshot(components={"glance": glance()})
    fake_bridge.results["glance_show"] = {"overlay_id": "t-1"}
    fake_bridge.results["glance_dismiss"] = {}
    await setup(hass, entry)
    return entity_id(hass, "select", "glance_camera")


async def choose(hass, select, option):
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select, "option": option}, blocking=True
    )


def has_select(hass):
    return er.async_get(hass).async_get_entity_id("select", DOMAIN, f"{DEVICE_ID}_glance_camera")


@pytest.mark.parametrize(
    "components",
    [
        {},
        {"glance": glance(experiences=[])},
        {"glance": glance(capabilities=["get_state"])},
        {"glance": glance(experiences=None)},
        {"glance": glance(experiences=["camera"])},
    ],
)
async def test_no_select_without_the_glance_camera_feature(hass, fake_bridge, entry, components):
    fake_bridge.state = snapshot(components=components)
    await setup(hass, entry)
    assert has_select(hass) is None


async def test_the_select_appears_when_glance_reports_cameras(hass, fake_bridge, entry, cameras):
    fake_bridge.state = snapshot(components={"glance": glance(experiences=[])})
    await setup(hass, entry)
    assert has_select(hass) is None
    await push(hass, fake_bridge, entry, components={"glance": glance()})
    select = has_select(hass)
    assert select and hass.states.get(select).state == "none"
    await push(hass, fake_bridge, entry, components={"glance": glance(state="passive")})
    assert (
        len(
            [
                e
                for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
                if e.domain == "select"
            ]
        )
        == 1
    )


async def test_options_are_names_with_the_entity_ids_behind_them(hass, picker):
    state = hass.states.get(picker)
    assert state.attributes["options"] == [
        "none",
        "Front door",
        "Garden (camera.garden)",
        "None (camera.nothing)",
        "Garden (camera.yard)",
    ]
    assert state.attributes["cameras"] == {
        "Front door": "camera.front_door",
        "Garden (camera.garden)": "camera.garden",
        "None (camera.nothing)": "camera.nothing",
        "Garden (camera.yard)": "camera.yard",
    }
    assert state.state == "none"


async def test_television_cameras_limit_the_options(hass, fake_bridge, entry, cameras):
    hass.config_entries.async_update_entry(
        entry, options={"television_cameras": ["camera.yard", "camera.gone"]}
    )
    fake_bridge.state = snapshot(components={"glance": glance()})
    await setup(hass, entry)
    state = hass.states.get(entity_id(hass, "select", "glance_camera"))
    # A listed camera that no longer exists keeps its entity id as its name.
    assert state.attributes["options"] == ["none", "Garden", "camera.gone"]


async def test_choosing_a_camera_shows_it_with_the_televisions_defaults(hass, fake_bridge, entry, picker):
    fake_bridge.commands.clear()
    await choose(hass, picker, "Front door")
    sent = [c for c in fake_bridge.commands if c["command"] != "get_state"]
    assert sent == [
        {
            "command": "glance_show",
            "content": {
                "type": "camera",
                "entity": "camera.front_door",
                "sources": [
                    {
                        "kind": "snapshot",
                        "url": "http://ha.local:8123/api/camera_proxy/camera.front_door?authSig=x",
                    }
                ],
            },
            "key": CAMERA_KEY,
        }
    ]
    assert entry.runtime_data.sent_cameras == {"camera.front_door"}
    # The option follows what Glance reports, and returns to None when the overlay goes.
    assert hass.states.get(picker).state == "none"
    await push(hass, fake_bridge, entry, components={"glance": on_screen()})
    assert hass.states.get(picker).state == "Front door"
    await push(hass, fake_bridge, entry, components={"glance": glance()})
    assert hass.states.get(picker).state == "none"


async def test_a_camera_shown_by_an_automation_is_the_current_option(hass, fake_bridge, entry, picker):
    await push(hass, fake_bridge, entry, components={"glance": on_screen("camera.garden", key="doorbell")})
    assert hass.states.get(picker).state == "Garden (camera.garden)"
    # One that is not offered is added while it shows.
    await push(hass, fake_bridge, entry, components={"glance": on_screen("camera.attic", key="doorbell")})
    state = hass.states.get(picker)
    assert state.state == "camera.attic" and state.attributes["options"][-1] == "camera.attic"
    for odd in ("not-a-camera", 5):
        await push(hass, fake_bridge, entry, components={"glance": on_screen(odd)})
        assert hass.states.get(picker).state == "none"
    await push(
        hass,
        fake_bridge,
        entry,
        components={"glance": glance(state="passive", active={"content_type": "image"})},
    )
    assert hass.states.get(picker).state == "none"


async def test_an_older_glance_is_followed_by_the_overlay_key(hass, fake_bridge, entry, picker):
    await push(hass, fake_bridge, entry, components={"glance": on_screen(None)})
    assert hass.states.get(picker).state == "none"  # nothing chosen here yet
    await choose(hass, picker, "Front door")
    await push(hass, fake_bridge, entry, components={"glance": on_screen(None, active_note=1)})
    assert hass.states.get(picker).state == "Front door"
    await push(hass, fake_bridge, entry, components={"glance": on_screen(None, key="doorbell")})
    assert hass.states.get(picker).state == "none"


async def test_none_closes_the_camera_and_nothing_else(hass, fake_bridge, entry, picker):
    fake_bridge.commands.clear()
    await choose(hass, picker, "none")
    assert [c for c in fake_bridge.commands if c["command"] != "get_state"] == []
    await push(hass, fake_bridge, entry, components={"glance": on_screen()})
    await choose(hass, picker, "none")
    assert {"command": "glance_dismiss", "overlay_id": "t-1"} in fake_bridge.commands


async def test_a_refused_origin_is_named_and_the_select_stays_none(hass, fake_bridge, entry, picker):
    fake_bridge.results["glance_show"] = Failure("untrusted", "not trusted", origin="http://ha.local:8123")
    with pytest.raises(HomeAssistantError) as caught:
        await choose(hass, picker, "Front door")
    assert caught.value.translation_key == "untrusted_origin"
    assert caught.value.translation_placeholders == {"origin": "http://ha.local:8123"}
    assert str(caught.value) == (
        "The television does not trust http://ha.local:8123 yet. "
        "On the television open Glance Settings → Sources and allow it"  # Home Assistant drops the "."
    )
    assert hass.states.get(picker).state == "none"
    assert entry.runtime_data.sent_cameras == set()


@pytest.mark.parametrize(
    "television_url,origin",
    [
        ("https://ha.example", "https://ha.example:443"),
        ("http://HA.local:8123", "http://ha.local:8123"),
        ("http://[fd00::1]:8123", "http://[fd00::1]:8123"),
    ],
)
async def test_an_older_bridge_refusal_names_the_address_that_was_sent(
    hass, fake_bridge, entry, picker, television_url, origin
):
    hass.config_entries.async_update_entry(entry, options={"television_url": television_url})
    await hass.async_block_till_done()
    select = entity_id(hass, "select", "glance_camera")
    fake_bridge.results["glance_show"] = Failure("untrusted", origin="javascript:alert(1)")
    with pytest.raises(HomeAssistantError) as caught:
        await choose(hass, select, "Front door")
    assert caught.value.translation_placeholders == {"origin": origin}


async def test_the_actions_name_the_refused_origin_too(hass, fake_bridge, entry, picker):
    fake_bridge.results["glance_show"] = Failure("untrusted")
    with pytest.raises(HomeAssistantError) as caught:
        await hass.services.async_call(
            DOMAIN, "show_overlay", {"image_url": "https://pictures.example/a.jpg"}, blocking=True
        )
    assert caught.value.translation_placeholders == {"origin": "https://pictures.example:443"}
    with pytest.raises(HomeAssistantError) as caught:
        await hass.services.async_call(
            DOMAIN, "show_overlay", {"camera_entity": "camera.garden"}, blocking=True
        )
    assert caught.value.translation_placeholders == {"origin": "http://ha.local:8123"}
    # Without any address there is nothing to name.
    with pytest.raises(HomeAssistantError) as caught:
        await hass.services.async_call(
            DOMAIN, "show_overlay", {"notification": {"title": "Washer"}}, blocking=True
        )
    assert caught.value.translation_key == "command_failed"
    fake_bridge.results["glance_show"] = Failure("busy")
    with pytest.raises(HomeAssistantError) as caught:
        await choose(hass, picker, "Front door")
    assert caught.value.translation_placeholders == {"code": "busy"}


async def test_diagnostics_redact_the_camera_on_screen(hass, fake_bridge, entry, picker):
    await push(hass, fake_bridge, entry, components={"glance": on_screen()})
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["state"]["components"]["glance"]["active"]["camera"] == "**REDACTED**"
    assert "camera.front_door" not in str(result["state"])
