"""A stand-in for bigscreen-bridge on loopback: protocol 1 over WebSocket, and pairing.

It answers from canned data and records what it is asked, so a test can check the exact
requests the integration sends.
"""

import asyncio
import copy
import json

from aiohttp import WSMsgType, web

from . import snapshots

TOKEN = "t" * 48
DEVICE_ID = snapshots.DEVICE_ID


class Failure:
    """A reply `{"ok": false, "error": {"code", "message", ...extra}}`."""

    def __init__(self, code, message="refused", **extra):
        self.code, self.message, self.extra = code, message, extra


class FakeBridge:
    def __init__(self):
        self.state = snapshots.snapshot()
        self.results = {
            "get_state": lambda _: self.state,
            "diagnostics": copy.deepcopy(snapshots.DIAGNOSTICS),
        }
        self.commands = []
        self.tokens = {TOKEN}
        self.handshake_status = None
        self.first_message = None
        self.pair_reply = (200, {"token": TOKEN})
        self.pair_requests = []
        self.connections = 0
        self.authorizations = []  # the Authorization header of every /ws request, accepted or not
        self.sockets = set()
        self.idle = asyncio.Event()  # set while no socket is open
        self.idle.set()
        self.host = "127.0.0.1"
        self.port = None
        self._runner = None

    @property
    def url(self):
        return f"http://{self.host}:{self.port}"

    async def start(self):
        app = web.Application()
        app.router.add_get("/ws", self._ws)
        app.router.add_post("/pair", self._pair)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port or 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self):
        """Stop listening; a test may stop it early to play a television that is off."""
        if self._runner:
            await self.drop()
            await self._runner.cleanup()
            self._runner = None

    async def push(self, **changes):
        self.state.update(changes)
        for ws in list(self.sockets):
            await ws.send_json(self.state)

    async def send_text(self, text):
        for ws in list(self.sockets):
            await ws.send_str(text)

    async def send_bytes(self, data):
        for ws in list(self.sockets):
            await ws.send_bytes(data)

    async def drop(self):
        for ws in list(self.sockets):
            await ws.close()

    async def until_disconnected(self):
        async with asyncio.timeout(2):
            await self.idle.wait()

    async def _pair(self, request):
        self.pair_requests.append(await request.json())
        status, body = self.pair_reply
        if isinstance(body, str):
            return web.Response(status=status, text=body)
        return web.json_response(body, status=status)

    async def _ws(self, request):
        self.authorizations.append(request.headers.get("Authorization"))
        if self.handshake_status is not None:
            return web.Response(status=self.handshake_status)
        header = request.headers.get("Authorization", "")
        if header.removeprefix("Bearer ") not in self.tokens:
            return web.Response(status=401)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.connections += 1
        self.sockets.add(ws)
        self.idle.clear()
        try:
            await ws.send_json(self.state if self.first_message is None else self.first_message)
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                request_data = json.loads(msg.data)
                if not isinstance(request_data, dict):
                    break
                request_id = request_data.pop("id", None)
                self.commands.append(request_data)
                result = self.results.get(request_data["command"], Failure("unsupported"))
                if callable(result):
                    result = result(request_data)
                if asyncio.iscoroutine(result):
                    result = await result
                if result is None:
                    continue  # never answered
                if isinstance(result, Failure):
                    reply = {"code": result.code, "message": result.message, **result.extra}
                    await ws.send_json({"type": "result", "id": request_id, "ok": False, "error": reply})
                else:
                    await ws.send_json({"type": "result", "id": request_id, "ok": True, "result": result})
        finally:
            self.sockets.discard(ws)
            if not self.sockets:
                self.idle.set()
            await ws.close()
        return ws
