"""Pinned TLS: the integration sends a token or a pairing code only to the TLS peer holding the
certificate it pinned, learns that certificate when pairing or, for older entries, at the address
already stored, and never falls back to plaintext for a pinned entry.

Every test makes real TLS handshakes against stand-in bridges on 127.0.0.1 with their own
self-signed certificates (fake_bridge.identity()).
"""

import asyncio

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.repairs import process_repair_fix_flow, start_repair_fix_flow

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import DEVICE_ID, TOKEN, FakeBridge, identity
from .test_config_flow import discovery, start_zeroconf
from .test_new_address import announce, issues

CODE = "7KQ4MXD2"
NEW = "n" * 48


@pytest.fixture
def tv_identity():
    return identity()


@pytest.fixture
def other_identity():
    return identity()


@pytest.fixture(autouse=True)
async def unload_everything(hass):
    yield
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def secure_bridge(fake_bridge, tv_identity):
    """The TV, offering TLS beside plaintext like a current bridge."""
    await fake_bridge.start_tls(tv_identity)
    return fake_bridge


async def another_bridge(found, tokens=(TOKEN,)):
    bridge = FakeBridge()
    bridge.tokens = set(tokens)
    await bridge.start()
    if found:
        await bridge.start_tls(found)
    return bridge


@pytest.fixture
async def rogue(socket_enabled, other_identity):
    """Another device announcing the TV's device id, with a certificate of its own."""
    bridge = await another_bridge(other_identity, tokens=())
    yield bridge
    await bridge.stop()


@pytest.fixture
async def moved(socket_enabled, tv_identity):
    """The TV after the router gave it another address: the same certificate."""
    bridge = await another_bridge(tv_identity)
    yield bridge
    await bridge.stop()


@pytest.fixture
def pinned_entry(hass, secure_bridge):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        title="Living room TV",
        data={"url": secure_bridge.secure_url, "token": TOKEN, "tls_fingerprint": secure_bridge.identity[1]},
    )
    entry.add_to_hass(hass)
    return entry


async def disconnect(bridge, coordinator):
    """The bridge closes the connection, and the coordinator has seen it."""
    await bridge.drop()
    async with asyncio.timeout(2):
        await coordinator.client.reader  # ends once the closed connection is read


async def set_up(hass, entry):
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def calls(requests):
    return [(method, path) for _, method, path, _ in requests]


def announced(bridge, **properties):
    return discovery(bridge, **({"tls_port": str(bridge.tls_port)} | properties))


def issue(hass, kind, entry):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"{kind}_{entry.entry_id}")


# -- pairing ---------------------------------------------------------------------


async def test_discovery_pairs_over_tls_and_pins_the_certificate(hass, secure_bridge):
    result = await start_zeroconf(hass, announced(secure_bridge))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "url": secure_bridge.secure_url,
        "token": TOKEN,
        "tls_fingerprint": secure_bridge.identity[1],
    }
    await hass.async_block_till_done()
    assert secure_bridge.plain_requests() == []
    assert calls(secure_bridge.secure_requests())[:2] == [("POST", "/pair"), ("GET", "/ws")]
    assert result["result"].state is ConfigEntryState.LOADED


async def test_a_bridge_offering_tls_is_never_paired_in_plaintext(hass, secure_bridge):
    await secure_bridge.stop_tls()  # announced, but the TLS port does not answer
    result = await start_zeroconf(hass, announced(secure_bridge))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert secure_bridge.requests == [] and secure_bridge.pair_requests == []


async def test_a_pairing_reply_naming_another_certificate_stores_nothing(hass, secure_bridge, other_identity):
    secure_bridge.pair_tls = {"port": secure_bridge.tls_port, "fingerprint": other_identity[1]}
    result = await start_zeroconf(hass, announced(secure_bridge))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["errors"] == {"base": "cannot_connect"}
    assert calls(secure_bridge.requests) == [("POST", "/pair")]
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_a_certificate_that_changes_after_the_probe_gets_no_code(
    hass, secure_bridge, other_identity, monkeypatch
):
    async def probe(url):
        return other_identity[1]

    monkeypatch.setattr("custom_components.bigscreen_bridge.config_flow.probe", probe)
    result = await start_zeroconf(hass, announced(secure_bridge))
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": CODE})
    assert result["errors"] == {"base": "cannot_connect"}
    assert secure_bridge.requests == [] and secure_bridge.pair_requests == []


async def test_an_http_address_typed_by_the_owner_is_secured_when_the_tv_offers_tls(hass, secure_bridge):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": secure_bridge.url, "code": CODE}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["url"] == secure_bridge.secure_url
    assert result["data"]["tls_fingerprint"] == secure_bridge.identity[1]
    assert calls(secure_bridge.plain_requests()) == [("GET", "/health")]
    await hass.async_block_till_done()


async def test_an_https_address_typed_by_the_owner_is_verified_as_usual(hass, secure_bridge):
    """A proxy with a real certificate: no pin, so the bridge's self-signed one is refused."""
    report = hass.loop.get_exception_handler()

    def handler(loop, context):
        # The stand-in's side of the handshake Home Assistant broke off; not the integration's.
        if not isinstance(context.get("exception"), ConnectionResetError):
            report(loop, context)

    hass.loop.set_exception_handler(handler)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"url": secure_bridge.secure_url, "code": TOKEN}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    assert secure_bridge.requests == []


# -- trust on first use, at the stored address only --------------------------------


async def test_an_entry_paired_before_tls_moves_to_tls_at_its_stored_address(hass, secure_bridge, entry):
    await set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {
        "url": secure_bridge.secure_url,
        "token": TOKEN,
        "tls_fingerprint": secure_bridge.identity[1],
    }
    assert entry.runtime_data.client.fingerprint == secure_bridge.identity[1]
    assert calls(secure_bridge.plain_requests()) == [("GET", "/ws")]
    assert calls(secure_bridge.secure_requests()) == [("GET", "/ws")]  # no reload after the upgrade
    assert secure_bridge.connections == 2
    assert len(secure_bridge.sockets) == 1


async def test_the_upgrade_is_tried_again_when_the_tls_port_did_not_answer(hass, secure_bridge, entry):
    await secure_bridge.stop_tls()
    await set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["url"] == secure_bridge.url and "tls_fingerprint" not in entry.data
    await secure_bridge.start_tls(secure_bridge.identity)
    await disconnect(secure_bridge, entry.runtime_data)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert entry.data["url"] == secure_bridge.secure_url
    assert entry.data["tls_fingerprint"] == secure_bridge.identity[1]


async def test_no_pin_when_the_tls_peer_shows_another_certificate(
    hass, secure_bridge, entry, other_identity, caplog
):
    secure_bridge.state["tls"] = {"port": secure_bridge.tls_port, "fingerprint": other_identity[1]}
    await set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data == {"url": secure_bridge.url, "token": TOKEN}
    assert secure_bridge.secure_requests() == []  # the handshake failed before anything was sent
    assert "TLS on port" in caplog.text and "BridgeIdentityError" in caplog.text


async def test_no_pin_when_the_tls_peer_is_another_device(hass, fake_bridge, entry, other_identity):
    impostor = await another_bridge(other_identity)
    try:
        impostor.state["device_id"] = "other"
        fake_bridge.state["tls"] = impostor.tls
        await set_up(hass, entry)
        assert entry.state is ConfigEntryState.LOADED
        assert entry.data == {"url": fake_bridge.url, "token": TOKEN}
        assert entry.runtime_data.client.fingerprint is None
    finally:
        await impostor.stop()


@pytest.mark.parametrize(
    "tls",
    [
        {"port": "1", "fingerprint": "ab" * 32},
        {"port": 0, "fingerprint": "ab" * 32},
        {"port": 1, "fingerprint": "AB" * 32},
        {"port": 1},
        "on",
    ],
)
async def test_a_malformed_tls_offer_is_ignored(hass, fake_bridge, entry, tls):
    fake_bridge.state["tls"] = tls
    await set_up(hass, entry)
    assert entry.data == {"url": fake_bridge.url, "token": TOKEN}
    assert fake_bridge.secure_requests() == []


async def test_a_newly_announced_address_is_never_pinned(hass, fake_bridge, entry, rogue):
    """An entry without a pin is asked about a new address, even one offering TLS (step 1)."""
    await set_up(hass, entry)
    await announce(hass, rogue)
    result = await start_zeroconf(hass, announced(rogue))
    await hass.async_block_till_done()
    assert result["reason"] == "already_configured"
    assert entry.data == {"url": fake_bridge.url, "token": TOKEN}
    assert rogue.requests == []
    assert [i.translation_key for i in issues(hass)] == ["new_address"]


# -- a pinned entry ----------------------------------------------------------------


async def test_a_pinned_entry_connects_only_over_tls(hass, secure_bridge, pinned_entry):
    await set_up(hass, pinned_entry)
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert secure_bridge.plain_requests() == []
    assert calls(secure_bridge.secure_requests()) == [("GET", "/ws")]


async def test_a_rogue_announcement_gets_nothing_from_a_pinned_entry(
    hass, secure_bridge, pinned_entry, rogue, caplog
):
    await set_up(hass, pinned_entry)
    await announce(hass, rogue)
    result = await start_zeroconf(hass, announced(rogue))
    await hass.async_block_till_done()
    assert result["reason"] == "already_configured"
    assert rogue.requests == []  # not even /health: the certificate was refused first
    assert pinned_entry.data["url"] == secure_bridge.secure_url
    assert issues(hass) == []
    assert "did not show its certificate" in caplog.text


async def test_a_pinned_tv_with_a_new_address_is_followed(hass, secure_bridge, pinned_entry, moved):
    """The router gave the TV another address while it was off: no prompt, no pairing."""
    await secure_bridge.stop()
    await set_up(hass, pinned_entry)
    assert pinned_entry.state is ConfigEntryState.SETUP_RETRY
    result = await start_zeroconf(hass, announced(moved))
    await hass.async_block_till_done()
    assert result["reason"] == "already_configured"
    assert pinned_entry.data["url"] == moved.secure_url
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert moved.plain_requests() == []
    assert [(m, p, a) for _, m, p, a in moved.secure_requests()] == [
        ("GET", "/health", None),
        ("GET", "/ws", "Bearer " + TOKEN),
    ]
    assert issues(hass) == []


async def test_a_connected_pinned_tv_is_followed_with_one_reload(hass, secure_bridge, pinned_entry, moved):
    await set_up(hass, pinned_entry)
    await start_zeroconf(hass, announced(moved))
    await hass.async_block_till_done()
    assert pinned_entry.data["url"] == moved.secure_url
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert moved.connections == 1


async def test_an_announcement_at_the_pinned_address_changes_nothing(hass, secure_bridge, pinned_entry):
    await set_up(hass, pinned_entry)
    await start_zeroconf(hass, announced(secure_bridge))
    await hass.async_block_till_done()
    assert calls(secure_bridge.secure_requests()) == [("GET", "/ws")]
    assert pinned_entry.data["url"] == secure_bridge.secure_url


async def test_a_regenerated_certificate_stops_the_entry_until_it_is_paired_again(
    hass, secure_bridge, pinned_entry, other_identity, repairs
):
    await secure_bridge.stop_tls()
    await secure_bridge.start_tls(other_identity)  # the TV's certificate files were lost
    await set_up(hass, pinned_entry)
    assert pinned_entry.state is ConfigEntryState.SETUP_ERROR
    assert secure_bridge.requests == []  # no token, and no plaintext instead
    found = issue(hass, "tls_mismatch", pinned_entry)
    assert found.severity is ir.IssueSeverity.ERROR and found.is_fixable
    assert found.translation_placeholders == {"name": "Living room TV", "url": secure_bridge.secure_url}

    flow = await start_repair_fix_flow(repairs, DOMAIN, found.issue_id)
    assert flow["step_id"] == "pair"
    assert flow["description_placeholders"] == {"name": "Living room TV", "url": secure_bridge.secure_url}
    secure_bridge.tokens, secure_bridge.pair_reply = {NEW}, (200, {"token": NEW})
    done = await process_repair_fix_flow(repairs, flow["flow_id"], {"code": CODE})
    assert done["type"] == "create_entry"
    await hass.async_block_till_done()
    assert pinned_entry.data == {
        "url": secure_bridge.secure_url,
        "token": NEW,
        "tls_fingerprint": other_identity[1],
    }
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert secure_bridge.plain_requests() == []
    assert issues(hass) == []


async def test_a_certificate_change_while_connected_stops_reconnecting(
    hass, secure_bridge, pinned_entry, other_identity
):
    await set_up(hass, pinned_entry)
    await secure_bridge.stop_tls()
    await secure_bridge.start_tls(other_identity)
    coordinator = pinned_entry.runtime_data
    await disconnect(secure_bridge, coordinator)
    await coordinator.async_refresh()
    assert coordinator.refused and not coordinator.last_update_success
    assert issue(hass, "tls_mismatch", pinned_entry) is not None
    before = list(secure_bridge.requests)
    await coordinator.async_refresh()
    assert secure_bridge.requests == before
    assert secure_bridge.plain_requests() == []


async def test_reauthentication_of_a_pinned_entry_pairs_over_tls(hass, secure_bridge, pinned_entry):
    secure_bridge.tokens = set()  # the token was revoked on the TV
    await set_up(hass, pinned_entry)
    (flow,) = hass.config_entries.flow.async_progress()
    secure_bridge.tokens, secure_bridge.pair_reply = {NEW}, (200, {"token": NEW})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"code": CODE})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert pinned_entry.data == {
        "url": secure_bridge.secure_url,
        "token": NEW,
        "tls_fingerprint": secure_bridge.identity[1],
    }
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert secure_bridge.plain_requests() == []


async def test_reauthentication_of_a_plain_entry_moves_it_to_tls(hass, secure_bridge, entry):
    secure_bridge.tokens = set()
    secure_bridge.advertise_tls = False  # not in the snapshot, so no upgrade before the reauth
    secure_bridge.advertise()
    await set_up(hass, entry)
    (flow,) = hass.config_entries.flow.async_progress()
    secure_bridge.advertise_tls = True
    secure_bridge.advertise()
    secure_bridge.tokens, secure_bridge.pair_reply = {NEW}, (200, {"token": NEW})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"code": CODE})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data["url"] == secure_bridge.secure_url
    assert entry.data["tls_fingerprint"] == secure_bridge.identity[1]


async def test_a_pinned_entry_never_falls_back_when_the_tls_port_is_closed(hass, secure_bridge, pinned_entry):
    await secure_bridge.stop_tls()
    await set_up(hass, pinned_entry)
    assert pinned_entry.state is ConfigEntryState.SETUP_RETRY
    assert secure_bridge.requests == []
    assert issues(hass) == []


async def test_a_tv_rolled_back_to_plaintext_is_paired_again_only_after_a_warning(
    hass, secure_bridge, pinned_entry, repairs
):
    await secure_bridge.stop_tls()
    secure_bridge.advertise_tls = False
    secure_bridge.advertise()
    await set_up(hass, pinned_entry)
    result = await start_zeroconf(hass, discovery(secure_bridge))  # announced without tls_port
    await hass.async_block_till_done()
    assert result["reason"] == "already_configured"
    assert secure_bridge.requests == []
    found = issue(hass, "tls_unavailable", pinned_entry)
    assert found.severity is ir.IssueSeverity.ERROR
    assert found.translation_placeholders == {"name": "Living room TV", "url": secure_bridge.url}
    assert pinned_entry.data["url"] == secure_bridge.secure_url

    flow = await start_repair_fix_flow(repairs, DOMAIN, found.issue_id)
    assert flow["step_id"] == "unencrypted"
    assert secure_bridge.requests == []
    flow = await process_repair_fix_flow(repairs, flow["flow_id"], {})
    assert flow["step_id"] == "pair"
    assert secure_bridge.requests == []
    done = await process_repair_fix_flow(repairs, flow["flow_id"], {"code": CODE})
    assert done["type"] == "create_entry"
    await hass.async_block_till_done()
    assert pinned_entry.data == {"url": secure_bridge.url, "token": TOKEN}
    assert pinned_entry.state is ConfigEntryState.LOADED
    assert issues(hass) == []


async def test_no_warning_about_plaintext_while_the_pinned_tv_works(hass, secure_bridge, pinned_entry):
    await set_up(hass, pinned_entry)
    await start_zeroconf(hass, discovery(secure_bridge))
    await hass.async_block_till_done()
    assert issues(hass) == []


def wrong_code(bridge):
    bridge.pair_reply = (403, {"error": {"code": "invalid_code"}})


def other_device(bridge):
    bridge.state["device_id"] = "other"


async def tv_off(bridge):
    await bridge.stop()


@pytest.mark.parametrize(
    ("break_it", "error"),
    [(wrong_code, "invalid_auth"), (other_device, "wrong_device"), (tv_off, "cannot_connect")],
)
async def test_pairing_again_reports_what_went_wrong(
    hass, secure_bridge, pinned_entry, other_identity, repairs, break_it, error
):
    await secure_bridge.stop_tls()
    await secure_bridge.start_tls(other_identity)
    await set_up(hass, pinned_entry)
    flow = await start_repair_fix_flow(repairs, DOMAIN, issue(hass, "tls_mismatch", pinned_entry).issue_id)
    result = break_it(secure_bridge)
    if result is not None:
        await result
    flow = await process_repair_fix_flow(repairs, flow["flow_id"], {"code": CODE})
    assert flow["type"] == "form" and flow["errors"] == {"base": error}
    assert pinned_entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize("kind", ["tls_mismatch", "tls_unavailable"])
async def test_pairing_again_for_a_removed_tv_stops(
    hass, secure_bridge, pinned_entry, other_identity, repairs, kind
):
    await secure_bridge.stop_tls()
    if kind == "tls_mismatch":
        await secure_bridge.start_tls(other_identity)
        await set_up(hass, pinned_entry)
    else:
        await set_up(hass, pinned_entry)
        await start_zeroconf(hass, discovery(secure_bridge))
    flow = await start_repair_fix_flow(repairs, DOMAIN, issue(hass, kind, pinned_entry).issue_id)
    await hass.config_entries.async_remove(pinned_entry.entry_id)
    await hass.async_block_till_done()
    assert issues(hass) == []
    done = await process_repair_fix_flow(
        repairs, flow["flow_id"], {"code": CODE} if kind == "tls_mismatch" else {}
    )
    assert done["type"] == "abort" and done["reason"] == "outdated"
