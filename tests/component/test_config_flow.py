"""Adding a television: by address, by discovery, and replacing a rejected token."""

from ipaddress import ip_address

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import DEVICE_ID, TOKEN


def discovery(fake_bridge, port=None, **properties):
    return ZeroconfServiceInfo(
        ip_address=ip_address("127.0.0.1"),
        ip_addresses=[ip_address("127.0.0.1")],
        hostname="tv.local.",
        name="TV._bigscreen-bridge._tcp.local.",
        port=fake_bridge.port if port is None else port,
        type="_bigscreen-bridge._tcp.local.",
        properties={"device_id": DEVICE_ID, "protocol": "1", "name": "Living room", **properties},
    )


async def unload_created(hass, result):
    entry = result["result"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def start_user(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def test_user_flow_with_a_token_creates_the_entry(hass, fake_bridge):
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": fake_bridge.url + "/", "code": TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Living room TV"
    assert result["data"] == {"url": fake_bridge.url, "token": TOKEN}
    assert result["result"].unique_id == DEVICE_ID
    assert fake_bridge.pair_requests == []
    await hass.async_block_till_done()
    await unload_created(hass, result)


async def test_user_flow_with_a_pairing_code_exchanges_it(hass, fake_bridge):
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": fake_bridge.url, "code": "7kq4-mxd2"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake_bridge.pair_requests == [{"code": "7KQ4MXD2", "name": "Home Assistant"}]
    assert result["data"]["token"] == TOKEN
    await hass.async_block_till_done()
    await unload_created(hass, result)


def refuse_token(bridge):
    bridge.tokens = set()


def rate_limit(bridge):
    bridge.pair_reply = (429, {"error": {"code": "rate_limited", "message": "slow down"}})


def wrong_code(bridge):
    bridge.pair_reply = (403, {"error": {"code": "invalid_code"}})


def pairing_breaks(bridge):
    bridge.pair_reply = (500, {"error": {}})


def newer_protocol(bridge):
    bridge.first_message = {"type": "state", "protocol": 2}


@pytest.mark.parametrize(
    ("break_it", "url", "code", "error"),
    [
        (None, "ftp://tv.local", TOKEN, "invalid_url"),
        (refuse_token, None, TOKEN, "invalid_auth"),
        (rate_limit, None, "7KQ4MXD2", "too_many_attempts"),
        (wrong_code, None, "7KQ4MXD2", "invalid_auth"),
        (newer_protocol, None, TOKEN, "cannot_connect"),
        (pairing_breaks, None, "7KQ4MXD2", "cannot_connect"),
    ],
)
async def test_user_flow_errors(hass, fake_bridge, break_it, url, code, error):
    saved = (set(fake_bridge.tokens), fake_bridge.pair_reply)
    if break_it:
        break_it(fake_bridge)
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": url or fake_bridge.url, "code": code}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}

    fake_bridge.tokens, fake_bridge.pair_reply = saved
    fake_bridge.first_message = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": fake_bridge.url, "code": TOKEN}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    await unload_created(hass, result)


async def test_user_flow_cannot_reach_a_stopped_bridge(hass, fake_bridge):
    await fake_bridge.stop()
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": fake_bridge.url, "code": TOKEN}
    )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_aborts_for_a_configured_tv(hass, fake_bridge, entry):
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": fake_bridge.url, "code": TOKEN}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    await fake_bridge.until_disconnected()


async def start_zeroconf(hass, info):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=info
    )


async def test_zeroconf_then_pair_creates_the_entry(hass, fake_bridge):
    result = await start_zeroconf(hass, discovery(fake_bridge))
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"
    assert result["description_placeholders"] == {"url": fake_bridge.url, "name": "Living room"}
    flow = next(f for f in hass.config_entries.flow.async_progress() if f["flow_id"] == result["flow_id"])
    assert flow["context"]["title_placeholders"] == {"name": "Living room"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": TOKEN})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"url": fake_bridge.url, "token": TOKEN}
    await hass.async_block_till_done()
    await unload_created(hass, result)


@pytest.mark.parametrize(
    ("properties", "port"),
    [({"device_id": ""}, None), ({"protocol": "2"}, None), ({}, 99999)],
)
async def test_zeroconf_ignores_what_it_cannot_use(hass, fake_bridge, properties, port):
    result = await start_zeroconf(hass, discovery(fake_bridge, port, **properties))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"


async def test_zeroconf_keeps_an_https_address(hass, fake_bridge, entry):
    """A bridge behind TLS announces its plain port; following it would send the token in clear."""
    hass.config_entries.async_update_entry(entry, data={**entry.data, "url": "https://tv.local"})
    result = await start_zeroconf(hass, discovery(fake_bridge))
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data["url"] == "https://tv.local"


async def test_zeroconf_name_falls_back_to_the_host(hass, fake_bridge):
    result = await start_zeroconf(hass, discovery(fake_bridge, name=""))
    assert result["description_placeholders"]["name"] == "127.0.0.1"


async def test_zeroconf_brackets_an_ipv6_host(hass, fake_bridge):
    info = discovery(fake_bridge)
    info.ip_address = ip_address("::1")
    result = await start_zeroconf(hass, info)
    assert result["description_placeholders"]["url"] == f"http://[::1]:{fake_bridge.port}"


def other_device(bridge):
    bridge.state["device_id"] = "other"


def broken_handshake(bridge):
    bridge.handshake_status = 500


def not_json_pairing(bridge):
    bridge.pair_reply = (200, "not json")


@pytest.mark.parametrize(
    ("break_it", "code", "error"),
    [
        (other_device, TOKEN, "wrong_device"),
        (broken_handshake, TOKEN, "cannot_connect"),
        (refuse_token, TOKEN, "invalid_auth"),
        (not_json_pairing, "7KQ4MXD2", "cannot_connect"),
    ],
)
async def test_pair_step_errors(hass, fake_bridge, break_it, code, error):
    result = await start_zeroconf(hass, discovery(fake_bridge))
    break_it(fake_bridge)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": code})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pair"
    assert result["errors"] == {"base": error}
    await fake_bridge.until_disconnected()


async def test_pair_step_cannot_reach_a_stopped_bridge(hass, fake_bridge):
    result = await start_zeroconf(hass, discovery(fake_bridge))
    await fake_bridge.stop()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": TOKEN})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth_replaces_the_token(hass, fake_bridge, setup_entry, caplog):
    new = "n" * 48
    fake_bridge.tokens.add(new)
    result = await setup_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": new})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert setup_entry.data["token"] == new
    # One connection to check the token, then a single reload.
    assert fake_bridge.connections == 3
    assert "update listener" not in caplog.text


@pytest.mark.parametrize(
    ("break_it", "code", "error"),
    [
        (other_device, TOKEN, "wrong_device"),
        (refuse_token, TOKEN, "invalid_auth"),
        (not_json_pairing, "7KQ4MXD2", "cannot_connect"),
    ],
)
async def test_reauth_errors(hass, fake_bridge, setup_entry, break_it, code, error):
    result = await setup_entry.start_reauth_flow(hass)
    break_it(fake_bridge)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": code})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error}
    assert setup_entry.data["token"] == TOKEN


async def test_reauth_cannot_reach_a_stopped_bridge(hass, fake_bridge, setup_entry):
    result = await setup_entry.start_reauth_flow(hass)
    await fake_bridge.stop()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": TOKEN})
    assert result["errors"] == {"base": "cannot_connect"}


async def options_step(hass, entry, step):
    """The options flow with the form of one entry of its menu open."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert step in result["menu_options"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": step})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, step)
    return result


async def save(hass, entry, step, data):
    result = await options_step(hass, entry, step)
    result = await hass.config_entries.options.async_configure(result["flow_id"], data)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_options_set_the_television_address_and_cameras(hass, fake_bridge, setup_entry):
    result = await options_step(hass, setup_entry, "television")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"television_url": "ftp://ha.local", "television_cameras": []}
    )
    assert result["errors"] == {"television_url": "invalid_url"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"television_url": " http://ha.local:8123/ ", "television_cameras": ["camera.door"]},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert setup_entry.options == {
        "television_url": "http://ha.local:8123",
        "television_cameras": ["camera.door"],
    }
    await hass.async_block_till_done()

    # An empty address removes it; the cameras field defaults to the saved list.
    result = await options_step(hass, setup_entry, "television")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert setup_entry.options == {"television_cameras": ["camera.door"]}
    await hass.async_block_till_done()


async def test_options_set_how_long_a_chosen_camera_stays(hass, fake_bridge, setup_entry):
    result = await options_step(hass, setup_entry, "television")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"camera_duration": 0.0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert setup_entry.options == {"television_cameras": [], "camera_duration": 0}
    await hass.async_block_till_done()
    # Left empty, the television's default applies again.
    result = await options_step(hass, setup_entry, "television")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert setup_entry.options == {"television_cameras": []}
    await hass.async_block_till_done()


async def test_options_menu_keeps_every_other_option(hass, fake_bridge, setup_entry):
    """Each form saves its own options and leaves those of the others, and unknown ones, alone."""
    aliases = {"the news": "News One HD"}
    hass.config_entries.async_update_entry(setup_entry, options={"other": 1})
    await hass.async_block_till_done()
    await save(hass, setup_entry, "channel_aliases", {"channel_aliases": aliases})
    await save(hass, setup_entry, "television", {"television_url": "http://ha.local:8123"})
    television = {"television_url": "http://ha.local:8123", "television_cameras": []}
    assert setup_entry.options == {"other": 1, "channel_aliases": aliases, **television}
    await save(hass, setup_entry, "television", {})
    assert setup_entry.options == {"other": 1, "channel_aliases": aliases, "television_cameras": []}
    await save(hass, setup_entry, "channel_aliases", {"channel_aliases": {}})
    assert setup_entry.options == {"other": 1, "television_cameras": []}


async def test_existing_options_keep_their_keys_and_values(hass, fake_bridge, setup_entry):
    options = {
        "television_url": "http://ha.local:8123",
        "television_cameras": ["camera.door"],
        "camera_duration": 45,
    }
    hass.config_entries.async_update_entry(setup_entry, options=options)
    await hass.async_block_till_done()
    result = await options_step(hass, setup_entry, "television")
    shown = {
        str(key): key.description["suggested_value"] if key.description else key.default()
        for key in result["data_schema"].schema
    }
    assert shown == options
    await save(hass, setup_entry, "television", options)
    assert setup_entry.options == options


@pytest.mark.parametrize(
    "aliases",
    [
        {str(n): "News" for n in range(101)},
        {"x" * 65: "News"},
        {"news": "x" * 65},
        {"news": ""},
        {"": "News"},
        {"?!": "News"},
        {"news": 1},
        {1: "News"},
        {"news": {"a": 1}},
        {"news": "a\u0000b"},
        {"The news": "One", "the  NEWS": "Two"},
        ["news"],
        "news",
    ],
)
async def test_aliases_are_bounded(hass, fake_bridge, setup_entry, aliases):
    result = await options_step(hass, setup_entry, "channel_aliases")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"channel_aliases": aliases}
    )
    assert result["errors"] == {"channel_aliases": "invalid_aliases"}
    most = {f"alias {n}": "News" for n in range(99)} | {"x" * 64: "y" * 64}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"channel_aliases": most})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert setup_entry.options == {"channel_aliases": most}
    await hass.async_block_till_done()


async def test_live_sources_are_chosen_and_removed(hass, fake_bridge, setup_entry):
    chosen = {
        "live_alerts": ["binary_sensor.storm"],
        "live_radar": "image.radar",
        "live_news": ["event.news"],
        "live_scores": ["sensor.team"],
        "live_traffic": ["sensor.commute"],
    }
    hass.config_entries.async_update_entry(setup_entry, options={"channel_aliases": {"a": "B"}})
    await hass.async_block_till_done()
    await save(hass, setup_entry, "live_sources", chosen)
    assert setup_entry.options == {"channel_aliases": {"a": "B"}, **chosen}
    await save(hass, setup_entry, "television", {"television_cameras": ["camera.door"]})
    assert setup_entry.options == {
        "channel_aliases": {"a": "B"},
        "television_cameras": ["camera.door"],
        **chosen,
    }
    await save(hass, setup_entry, "live_sources", {"live_alerts": [], "live_radar": "image.radar"})
    assert setup_entry.options == {
        "channel_aliases": {"a": "B"},
        "television_cameras": ["camera.door"],
        "live_radar": "image.radar",
    }


async def test_a_camera_cannot_be_the_radar(hass, fake_bridge, setup_entry):
    """It does not say when its picture was made, so nobody could tell an old one."""
    result = await options_step(hass, setup_entry, "live_sources")
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(result["flow_id"], {"live_radar": "camera.radar"})
    assert setup_entry.options == {}
