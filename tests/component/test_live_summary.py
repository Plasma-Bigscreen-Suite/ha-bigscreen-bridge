"""The `live_summary` action: answers and cards from the entities the owner chose, and no others."""

import json
from datetime import timedelta
from pathlib import Path

import pytest
from homeassistant.components.image import ImageEntity
from homeassistant.components.image.const import DATA_COMPONENT
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.bigscreen_bridge import live
from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.diagnostics import async_get_config_entry_diagnostics

from ..fake_bridge import Failure
from ..snapshots import LIVE_ALERT, LIVE_FEED, LIVE_TEAM, LIVE_TRAVEL, cards_state
from . import setup, unload
from .test_assist_tools import assist_api, call

LABELS = json.loads((Path(live.__file__).parent / "strings.json").read_text())["options"]["step"]
OPTIONS = {
    "television_url": "http://ha.local:8123",
    "live_alerts": ["binary_sensor.storm"],
    "live_radar": "image.radar",
    "live_news": ["event.daily"],
    "live_scores": ["sensor.team"],
    "live_traffic": ["sensor.commute"],
}


@pytest.fixture
async def tv(hass, fake_bridge, entry):
    fake_bridge.state = cards_state()
    fake_bridge.results["glance_show"] = {"overlay_id": "o-1"}
    assert await async_setup_component(hass, "http", {})
    await setup(hass, entry)
    fake_bridge.commands.clear()
    yield entry
    await unload(hass, entry)


@pytest.fixture
async def sources(hass, fake_bridge, tv):
    """Every kind with one source that says something now."""
    hass.states.async_set("binary_sensor.storm", "on", LIVE_ALERT)
    hass.states.async_set("image.radar", dt_util.utcnow().isoformat(), {"friendly_name": "Rain"})
    hass.states.async_set("event.daily", dt_util.utcnow().isoformat(), LIVE_FEED)
    hass.states.async_set("sensor.team", "IN", LIVE_TEAM)
    hass.states.async_set("sensor.commute", "34", LIVE_TRAVEL)
    hass.config_entries.async_update_entry(tv, options=OPTIONS)
    await hass.async_block_till_done()
    fake_bridge.commands.clear()
    return tv


async def ask(hass, kind, **data):
    return await hass.services.async_call(
        DOMAIN, "live_summary", {"kind": kind, **data}, blocking=True, return_response=True
    )


@pytest.mark.parametrize("kind", live.KINDS)
async def test_nothing_selected_names_the_option(hass, fake_bridge, tv, kind):
    hass.states.async_set("sensor.team", "IN", LIVE_TEAM)  # an entity nobody chose is not used
    found = await ask(hass, kind, show=True)
    assert (found["status"], found["code"], found["shown"]) == ("unavailable", "not_configured", False)
    assert found["configure"] == LABELS["live_sources"]["data"][f"live_{kind}"]
    assert found["items"] == []
    assert fake_bridge.commands == []


@pytest.mark.parametrize("kind", live.KINDS)
async def test_without_show_nothing_is_sent(hass, fake_bridge, sources, kind):
    found = await ask(hass, kind)
    assert (found["status"], found["code"], found["shown"]) == ("ok", None, False)
    assert found["items"] and found["as_of"] and found["configure"] is None
    assert fake_bridge.commands == []


async def test_alerts_card_is_shown(hass, fake_bridge, sources):
    found = await ask(hass, "alerts", show=True)
    assert (found["status"], found["code"], found["shown"]) == ("ok", None, True)
    (sent,) = fake_bridge.commands
    assert (sent["command"], sent["presentation"], sent["duration"], sent["key"]) == (
        "glance_show",
        "passive",
        30,
        "couchloom",
    )
    content = sent["content"]
    assert (content["type"], content["layout"], content["title"]) == ("card", "list", "Weather alerts")
    assert content["items"][0]["label"] == "Orange wind warning"
    assert content["summary"].startswith("Updated ")


@pytest.mark.parametrize(("kind", "layout"), [("news", "list"), ("scores", "list"), ("traffic", "key_value")])
async def test_the_other_cards_are_shown(hass, fake_bridge, sources, kind, layout):
    assert (await ask(hass, kind, show=True))["shown"] is True
    content = fake_bridge.commands[-1]["content"]
    assert (content["type"], content["layout"]) == ("card", layout)
    assert content["summary"].startswith("Updated ")


async def test_radar_uses_a_signed_picture(hass, fake_bridge, sources):
    found = await ask(hass, "radar", show=True)
    assert found["shown"] is True
    (sent,) = fake_bridge.commands
    content = sent["content"]
    assert content["type"] == "image"
    assert content["url"].startswith("http://ha.local:8123/api/image_proxy/image.radar?authSig=")
    assert content["title"].startswith("Radar. Updated ")
    assert "authSig" not in json.dumps(found)


async def test_signed_image_url_is_readable_without_login(hass, fake_bridge, sources, hass_client_no_auth):
    class Radar(ImageEntity):
        _attr_name = "Radar"
        _attr_unique_id = "radar"
        _attr_content_type = "image/png"
        _attr_image_last_updated = dt_util.utcnow()

        def __init__(self):
            super().__init__(hass)

        async def async_image(self):
            return b"picture"

    assert await async_setup_component(hass, "image", {})
    await hass.data[DATA_COMPONENT].async_add_entities([Radar()])
    (radar,) = set(hass.states.async_entity_ids("image")) - {"image.radar"}
    hass.config_entries.async_update_entry(sources, options={**OPTIONS, "live_radar": radar})
    await hass.async_block_till_done()
    assert (await ask(hass, "radar", show=True))["shown"] is True
    address = fake_bridge.commands[-1]["content"]["url"]
    assert address.startswith(f"http://ha.local:8123/api/image_proxy/{radar}?authSig=")
    client = await hass_client_no_auth()
    path = address.removeprefix("http://ha.local:8123")
    answer = await client.get(path)
    assert (answer.status, await answer.read()) == (200, b"picture")
    assert (await client.get(path.partition("?")[0])).status in (401, 403)


async def test_an_old_source_shows_no_card(hass, fake_bridge, sources):
    old = (dt_util.utcnow() - timedelta(hours=25)).isoformat()
    hass.states.async_set("event.daily", old, LIVE_FEED)
    found = await ask(hass, "news", show=True)
    assert (found["status"], found["code"], found["shown"]) == ("unavailable", "stale", False)
    hass.states.async_set("image.radar", "unavailable")
    found = await ask(hass, "radar", show=True)
    assert (found["status"], found["code"]) == ("unavailable", "source_offline")
    assert fake_bridge.commands == []


async def test_what_cannot_be_shown_is_still_answered(hass, fake_bridge, sources):
    fake_bridge.results["glance_show"] = Failure("locked")
    for kind in ("scores", "radar"):
        found = await ask(hass, kind, show=True)
        assert (found["status"], found["code"], found["shown"]) == ("ok", None, False)
        assert (found["show_code"], len(found["items"])) == ("locked", 1)
    fake_bridge.state = cards_state()
    fake_bridge.state["components"]["glance"]["card_layouts"] = ["text"]
    await sources.runtime_data.async_refresh()
    found = await ask(hass, "scores", show=True)
    assert (found["show_code"], found["shown"], len(found["items"])) == ("layout_unsupported", False, 1)


async def test_a_refused_show_does_not_hide_that_sources_are_missing(hass, fake_bridge, sources):
    chosen = {**OPTIONS, "live_scores": ["sensor.team", "sensor.gone"]}
    hass.config_entries.async_update_entry(sources, options=chosen)
    await hass.async_block_till_done()
    fake_bridge.results["glance_show"] = Failure("locked")
    found = await ask(hass, "scores", show=True)
    assert (found["code"], found["show_code"], found["shown"]) == ("partial", "locked", False)


async def test_radar_without_an_address_for_the_television_is_not_shown(hass, fake_bridge, sources):
    options = {key: value for key, value in OPTIONS.items() if key != "television_url"}
    hass.config_entries.async_update_entry(sources, options=options)
    await hass.async_block_till_done()
    hass.config.internal_url = hass.config.external_url = hass.config.api = None
    fake_bridge.commands.clear()
    found = await ask(hass, "radar", show=True)
    assert (found["show_code"], found["shown"]) == ("no_television_url", False)
    assert fake_bridge.commands == []


async def test_live_options_are_redacted_in_diagnostics(hass, fake_bridge, sources):
    options = {**OPTIONS, "channel_aliases": {"mum's channel": "News"}, "camera_duration": 20}
    hass.config_entries.async_update_entry(sources, options=options)
    await hass.async_block_till_done()
    found = (await async_get_config_entry_diagnostics(hass, sources))["options"]
    assert found == {**dict.fromkeys(options, "**REDACTED**"), "camera_duration": 20}


async def test_live_script_reads_and_shows(hass, hass_admin_user, fake_bridge, sources):
    api = await assist_api(hass, hass_admin_user, "couchloom_live")
    found = await call(api, "couchloom_live", kind="scores")
    assert (found["items"][0]["label"], found["shown"]) == ("OWL 21 - 14 FOX", False)
    assert fake_bridge.commands == []
    assert (await call(api, "couchloom_live", kind="traffic", show=True))["shown"] is True
