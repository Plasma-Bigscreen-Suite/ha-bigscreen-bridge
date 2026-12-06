"""The stand-in bridge speaks the protocol the integration expects."""

import aiohttp
import pytest

from ..fake_bridge import TOKEN, Failure

AUTH = {"Authorization": "Bearer " + TOKEN}


async def test_a_valid_token_gets_the_snapshot_first(fake_bridge):
    async with (
        aiohttp.ClientSession() as session,
        session.ws_connect(fake_bridge.url + "/ws", headers=AUTH) as ws,
    ):
        first = await ws.receive_json()
    assert first == fake_bridge.state
    assert first["type"] == "state"
    assert first["protocol"] == 1


async def test_a_wrong_token_is_refused_with_401(fake_bridge):
    async with aiohttp.ClientSession() as session:
        with pytest.raises(aiohttp.WSServerHandshakeError) as caught:
            await session.ws_connect(fake_bridge.url + "/ws", headers={"Authorization": "Bearer nope"})
    assert caught.value.status == 401


async def test_a_command_is_recorded_and_answered(fake_bridge):
    fake_bridge.results["focus"] = {"focused": True}
    async with (
        aiohttp.ClientSession() as session,
        session.ws_connect(fake_bridge.url + "/ws", headers=AUTH) as ws,
    ):
        await ws.receive_json()
        await ws.send_json({"id": "1", "command": "focus", "app": "stremio"})
        reply = await ws.receive_json()
    assert reply == {"type": "result", "id": "1", "ok": True, "result": {"focused": True}}
    assert fake_bridge.commands == [{"command": "focus", "app": "stremio"}]


async def test_an_unknown_command_is_unsupported(fake_bridge):
    fake_bridge.results["busy"] = Failure("busy", "later")
    async with (
        aiohttp.ClientSession() as session,
        session.ws_connect(fake_bridge.url + "/ws", headers=AUTH) as ws,
    ):
        await ws.receive_json()
        await ws.send_json({"id": "1", "command": "nonsense"})
        unknown = await ws.receive_json()
        await ws.send_json({"id": "2", "command": "busy"})
        busy = await ws.receive_json()
    assert unknown["ok"] is False
    assert unknown["error"]["code"] == "unsupported"
    assert busy["error"] == {"code": "busy", "message": "later"}


async def test_push_sends_the_new_state(fake_bridge):
    async with (
        aiohttp.ClientSession() as session,
        session.ws_connect(fake_bridge.url + "/ws", headers=AUTH) as ws,
    ):
        await ws.receive_json()
        await fake_bridge.push(active_app="stremio")
        pushed = await ws.receive_json()
    assert pushed["active_app"] == "stremio"


async def test_pair_returns_the_configured_reply(fake_bridge):
    body = {"code": "7KQ4MXD2", "name": "Home Assistant"}
    async with (
        aiohttp.ClientSession() as session,
        session.post(fake_bridge.url + "/pair", json=body) as response,
    ):
        reply = await response.json()
    assert (response.status, reply) == fake_bridge.pair_reply
    assert fake_bridge.pair_requests == [body]
