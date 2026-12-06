"""The protocol client against the stand-in bridge, with a plain aiohttp session."""

import asyncio
from unittest.mock import Mock

import aiohttp
import pytest

from custom_components.bigscreen_bridge.client import BridgeAuthError, BridgeClient, BridgeClientError, pair

from ..fake_bridge import TOKEN, Failure


class Recorded(list):
    """States the client passed on; `arrived` is set by the first."""

    def __init__(self):
        super().__init__()
        self.arrived = asyncio.Event()

    def append(self, item):
        super().append(item)
        self.arrived.set()


@pytest.fixture
async def session(socket_enabled):
    async with aiohttp.ClientSession() as session:
        yield session


async def test_connect_returns_the_snapshot_and_close_is_idempotent(fake_bridge, session):
    client = BridgeClient(session, fake_bridge.url + "/", TOKEN)
    assert client.url == fake_bridge.url
    assert await client.connect() == fake_bridge.state
    assert client.state == fake_bridge.state
    await client.close()
    await client.close()
    await fake_bridge.until_disconnected()


async def test_handshake_failures(fake_bridge, session):
    fake_bridge.tokens = set()
    with pytest.raises(BridgeAuthError, match="Bridge rejected the token"):
        await BridgeClient(session, fake_bridge.url, TOKEN).connect()
    fake_bridge.handshake_status = 500
    with pytest.raises(BridgeClientError, match="Bridge handshake failed") as caught:
        await BridgeClient(session, fake_bridge.url, TOKEN).connect()
    assert not isinstance(caught.value, BridgeAuthError)


@pytest.mark.parametrize(
    "first",
    [
        [],
        {"type": "result"},
        {"type": "state", "protocol": 2, "device_id": "d", "apps": []},
        {"type": "state", "protocol": 1, "device_id": 5, "apps": []},
        {"type": "state", "protocol": 1, "device_id": "d", "apps": {}},
    ],
)
async def test_an_unsupported_first_message_is_refused(fake_bridge, session, first):
    fake_bridge.first_message = first
    client = BridgeClient(session, fake_bridge.url, TOKEN)
    with pytest.raises(BridgeClientError, match="Unsupported bridge protocol"):
        await client.connect()
    assert client.ws.closed
    assert client.state is None


async def test_commands_resolve_by_id_and_errors_carry_the_code(fake_bridge, session):
    fake_bridge.results["focus"] = {"focused": True}
    fake_bridge.results["play"] = Failure("unsupported", "no")
    client = BridgeClient(session, fake_bridge.url, TOKEN)
    await client.connect()
    first, second = await asyncio.gather(client.command("focus", app="stremio"), client.command("get_state"))
    assert first == {"focused": True}
    assert second == fake_bridge.state
    with pytest.raises(BridgeClientError, match="no") as caught:
        await client.command("play", app="stremio")
    assert caught.value.code == "unsupported"
    assert client.pending == {}
    assert fake_bridge.commands == [
        {"command": "focus", "app": "stremio"},
        {"command": "get_state"},
        {"command": "play", "app": "stremio"},
    ]
    await client.close()


async def test_a_command_on_a_closed_connection_is_refused(fake_bridge, session):
    client = BridgeClient(session, fake_bridge.url, TOKEN)
    with pytest.raises(BridgeClientError, match="Bridge is disconnected"):
        await client.command("get_state")
    await client.connect()
    await client.close()
    with pytest.raises(BridgeClientError, match="Bridge is disconnected"):
        await client.command("get_state")


async def test_a_disconnect_fails_pending_commands_and_calls_back(fake_bridge, session):
    disconnected = Mock()

    async def never_answer(_request):
        await fake_bridge.drop()

    fake_bridge.results["slow"] = never_answer
    client = BridgeClient(session, fake_bridge.url, TOKEN, on_disconnect=disconnected)
    await client.connect()
    with pytest.raises(BridgeClientError, match="Bridge disconnected"):
        await client.command("slow")
    await client.reader
    disconnected.assert_called_once_with()
    await client.close()


@pytest.mark.parametrize("frame", [("text", "[]"), ("text", "{"), ("bytes", b"x")])
async def test_malformed_frames_count_as_a_disconnect(fake_bridge, session, frame):
    disconnected = Mock()
    client = BridgeClient(session, fake_bridge.url, TOKEN, on_disconnect=disconnected)
    await client.connect()
    kind, data = frame
    await (fake_bridge.send_text(data) if kind == "text" else fake_bridge.send_bytes(data))
    await client.reader
    disconnected.assert_called_once_with()
    assert client.ws.closed
    await client.close()


async def test_events_states_and_stray_frames(fake_bridge, session):
    states, events = Recorded(), []
    client = BridgeClient(session, fake_bridge.url, TOKEN, on_state=states.append, on_event=events.append)
    await client.connect()
    await fake_bridge.send_text('{"type": "event", "event": "ambient_started", "data": {}}')
    await fake_bridge.send_text('{"type": "result", "id": "nobody", "ok": true, "result": {}}')
    await fake_bridge.send_text('{"type": "something_new"}')
    await fake_bridge.push(active_app="stremio")
    async with asyncio.timeout(2):
        await states.arrived.wait()
    assert events == [{"type": "event", "event": "ambient_started", "data": {}}]
    assert states[0]["active_app"] == "stremio"
    assert client.state["active_app"] == "stremio"
    await client.close()


async def test_events_without_a_listener_are_ignored(fake_bridge, session):
    states = Recorded()
    client = BridgeClient(session, fake_bridge.url, TOKEN, on_state=states.append)
    await client.connect()
    await fake_bridge.send_text('{"type": "event", "event": "ambient_started", "data": {}}')
    await fake_bridge.push(active_app="flimmer")
    async with asyncio.timeout(2):
        await states.arrived.wait()
    assert states[0]["active_app"] == "flimmer"
    await client.close()


async def test_pair(fake_bridge, session):
    assert await pair(session, fake_bridge.url, "7KQ4MXD2") == {"token": TOKEN}
    assert fake_bridge.pair_requests == [{"code": "7KQ4MXD2", "name": "Home Assistant"}]

    fake_bridge.pair_reply = (403, {"error": {"code": "invalid_code", "message": "Wrong code"}})
    with pytest.raises(BridgeAuthError, match="Wrong code"):
        await pair(session, fake_bridge.url, "7KQ4MXD2")
    fake_bridge.pair_reply = (429, {"error": {"code": "rate_limited"}})
    with pytest.raises(BridgeAuthError, match="Pairing was refused") as caught:
        await pair(session, fake_bridge.url, "7KQ4MXD2")
    assert caught.value.code == "rate_limited"
    fake_bridge.pair_reply = (500, {"error": {}})
    with pytest.raises(BridgeClientError, match="Pairing failed") as caught:
        await pair(session, fake_bridge.url, "7KQ4MXD2")
    assert not isinstance(caught.value, BridgeAuthError)
    fake_bridge.pair_reply = (500, ["not", "an", "object"])
    with pytest.raises(BridgeClientError, match="Pairing failed"):
        await pair(session, fake_bridge.url, "7KQ4MXD2")
    fake_bridge.pair_reply = (200, "not json")
    with pytest.raises(BridgeClientError, match="Unexpected pairing reply"):
        await pair(session, fake_bridge.url, "7KQ4MXD2")
    fake_bridge.pair_reply = (200, {"ok": True})
    with pytest.raises(BridgeClientError, match="Pairing failed"):
        await pair(session, fake_bridge.url, "7KQ4MXD2")
    with pytest.raises(ValueError):
        await pair(session, "ftp://tv.local", "7KQ4MXD2")
