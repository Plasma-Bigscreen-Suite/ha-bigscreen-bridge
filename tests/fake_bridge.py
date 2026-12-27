"""A stand-in for bigscreen-bridge on loopback: protocol 1 over WebSocket, and pairing.

It answers from canned data and records what it is asked, so a test can check the exact
requests the integration sends. Like the bridge, it can serve the same routes over TLS too,
with a self-signed certificate (`identity()`), and say so in /health, /pair and its snapshot.
"""

import asyncio
import copy
import hashlib
import json
import ssl
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aiohttp import WSMsgType, web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from . import snapshots

TOKEN = "t" * 48
DEVICE_ID = snapshots.DEVICE_ID
MAX_MESSAGE = 16384  # bytes of a WebSocket message the bridge accepts; it closes on a larger one


def identity():
    """A new certificate like the bridge's (self-signed, EC P-256): (server context, fingerprint).

    Call it outside the event loop (a plain fixture): it writes the key to a temporary file.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bigscreen-bridge")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as folder:
        cert_file, key_file = Path(folder, "tls.crt"), Path(folder, "tls.key")
        cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key_file.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        context.load_cert_chain(cert_file, key_file)
    return context, hashlib.sha256(certificate.public_bytes(serialization.Encoding.DER)).hexdigest()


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
        self.frames = []  # the text of every request, as it was sent
        self.tokens = {TOKEN}
        self.handshake_status = None
        self.first_message = None
        self.pair_reply = (200, {"token": TOKEN})
        self.pair_requests = []
        self.connections = 0
        self.authorizations = []  # the Authorization header of every /ws request, accepted or not
        self.requests = []  # (over TLS, method, path, Authorization header) of every request
        self.identity = None  # (context, fingerprint) of the TLS listener, once started
        self.tls_port = None
        self.advertise_tls = True  # say in /health, /pair and the snapshot that TLS is offered
        self.pair_tls = None  # a `tls` object for /pair replies instead of the real one
        self._tls_site = None
        self.sockets = set()
        self.idle = asyncio.Event()  # set while no socket is open
        self.idle.set()
        self.host = "127.0.0.1"
        self.port = None
        self._runner = None

    @property
    def url(self):
        return f"http://{self.host}:{self.port}"

    @property
    def secure_url(self):
        return f"https://{self.host}:{self.tls_port}"

    @property
    def tls(self):
        """What the bridge says about its TLS listener, or None."""
        if self.identity is None or not self.advertise_tls:
            return None
        return {"port": self.tls_port, "fingerprint": self.identity[1]}

    def secure_requests(self):
        return [r for r in self.requests if r[0]]

    def plain_requests(self):
        return [r for r in self.requests if not r[0]]

    async def start(self):
        @web.middleware
        async def record(request, handler):
            self.requests.append(
                (request.secure, request.method, request.path, request.headers.get("Authorization"))
            )
            return await handler(request)

        app = web.Application(middlewares=[record])
        app.router.add_get("/ws", self._ws)
        app.router.add_post("/pair", self._pair)
        app.router.add_get("/health", self._health)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port or 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def start_tls(self, found):
        """Serve TLS with `found` (from identity()), on the same port as before if there was one."""
        self.identity = found
        site = web.TCPSite(self._runner, self.host, self.tls_port or 0, ssl_context=found[0])
        await site.start()
        self.tls_port = site._server.sockets[0].getsockname()[1]
        self._tls_site = site
        self.advertise()

    async def stop_tls(self):
        """Close the TLS listener; what the bridge says about it stays as it was."""
        if self._tls_site:
            await self._tls_site.stop()
            self._tls_site = None

    def advertise(self):
        """Put what the bridge says about TLS into its snapshot."""
        self.state.pop("tls", None)
        if self.tls:
            self.state["tls"] = self.tls

    async def stop(self):
        """Stop listening; a test may stop it early to play a television that is off."""
        await self.stop_tls()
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

    async def _health(self, request):
        reply = {"ok": True, "protocol": 1}
        if self.tls:
            reply["tls_port"] = self.tls_port
        return web.json_response(reply)

    async def _pair(self, request):
        self.pair_requests.append(await request.json())
        status, body = self.pair_reply
        if isinstance(body, str):
            return web.Response(status=status, text=body)
        if status == 200 and (self.pair_tls or self.tls):
            body = {**body, "tls": self.pair_tls or self.tls}
        return web.json_response(body, status=status)

    async def _ws(self, request):
        self.authorizations.append(request.headers.get("Authorization"))
        if self.handshake_status is not None:
            return web.Response(status=self.handshake_status)
        header = request.headers.get("Authorization", "")
        if header.removeprefix("Bearer ") not in self.tokens:
            return web.Response(status=401)
        ws = web.WebSocketResponse(max_msg_size=MAX_MESSAGE)
        await ws.prepare(request)
        self.connections += 1
        self.sockets.add(ws)
        self.idle.clear()
        try:
            await ws.send_json(self.state if self.first_message is None else self.first_message)
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                self.frames.append(msg.data)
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
