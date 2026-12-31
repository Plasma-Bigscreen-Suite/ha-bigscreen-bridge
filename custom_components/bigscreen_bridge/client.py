"""Small aiohttp protocol client, independent of Home Assistant internals."""

import asyncio
import contextlib
import hashlib
import json
import re
import ssl
import uuid
from urllib.parse import urlsplit

import aiohttp

COMMAND_TIMEOUT = 100


# An origin as Glance reports it: lower-case scheme and host, the port always written out.
ORIGIN = re.compile(r"https?://(?:[a-z0-9.-]{1,253}|\[[0-9a-f:.]{2,45}\]):[0-9]{1,5}")


def compact(message):
    """`message` as JSON in as few bytes as it takes: the bridge refuses a frame over 16384 bytes.

    Text goes as plain UTF-8; escaped, a letter outside ASCII would take up to three times the room.
    """
    text = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
    try:
        text.encode()
    except UnicodeEncodeError:  # half a surrogate pair has no UTF-8 form; escaped, it can be sent
        return json.dumps(message, separators=(",", ":"))
    return text


class BridgeClientError(Exception):
    def __init__(self, message, code=None, origin=None):
        super().__init__(message)
        self.code = code  # the bridge's machine-readable error code, when it sent one
        self.origin = origin  # for `untrusted`: the origin the television refused, when it said


# What a command can fail with.
ERRORS = (BridgeClientError, aiohttp.ClientError, TimeoutError)
# Refusals that say the television cannot do it now, not that the request was wrong.
NOT_NOW = ("busy", "locked", "not_ready", "unavailable", "unsupported")


def code_of(exc):
    """The code of a failed command; `unavailable` when the bridge gave none (a lost connection)."""
    return getattr(exc, "code", None) or "unavailable"


def status_of(code):
    """The `status` an assistant gets with this code."""
    return "unavailable" if code in NOT_NOW else "error"


def refused_origin(error):
    """The origin in an `untrusted` error, when a newer bridge and Glance name a well-formed one."""
    origin = error.get("origin") if error.get("code") == "untrusted" else None
    return origin if isinstance(origin, str) and ORIGIN.fullmatch(origin) else None


class BridgeAuthError(BridgeClientError):
    pass


class BridgeIdentityError(BridgeClientError):
    """The TLS peer offered another certificate than the one pinned; nothing was sent to it."""


# The SHA-256 digest of the bridge certificate's DER form, as 64 lower-case hex characters.
FINGERPRINT = re.compile(r"[0-9a-f]{64}")
# Only for reading the certificate a bridge offers (`probe`); nothing is ever sent with it.
NO_VERIFY = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
NO_VERIFY.check_hostname = False
NO_VERIFY.verify_mode = ssl.CERT_NONE


def tls_port(value):
    """A port number 1..65535 from a TXT record (text), a snapshot or a reply (number); else None."""
    if isinstance(value, str) and value.isdecimal() and value.isascii():
        value = int(value)
    return value if type(value) is int and 0 < value < 65536 else None


def tls_offer(value):
    """(port, fingerprint) of a `tls` object from a snapshot or a /pair reply; None if absent or bad."""
    if not isinstance(value, dict) or isinstance(value.get("port"), str):
        return None  # a number in JSON; only a TXT record writes it as text
    port, fingerprint = tls_port(value.get("port")), value.get("fingerprint")
    if port is None or not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint):
        return None
    return port, fingerprint


def pinned(fingerprint):
    """The aiohttp `ssl` argument that accepts only this certificate, checked before anything is sent."""
    return aiohttp.Fingerprint(bytes.fromhex(fingerprint))


def secure_url(url, port):
    """`https://<host of url>:<port>`."""
    host = urlsplit(url).hostname
    return f"https://{'[' + host + ']' if ':' in host else host}:{port}"


async def probe(url):
    """The fingerprint of the certificate offered at `url`, read without sending anything."""
    parts = urlsplit(url)
    async with asyncio.timeout(10):
        _, writer = await asyncio.open_connection(parts.hostname, parts.port, ssl=NO_VERIFY)
    try:
        certificate = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        return hashlib.sha256(certificate).hexdigest()
    finally:
        writer.close()
        with contextlib.suppress(OSError, ssl.SSLError):
            await writer.wait_closed()


async def offered_tls_port(session, url):
    """The TLS port a bridge at the plain `url` reports in /health; None for an older bridge."""
    try:
        async with asyncio.timeout(10), session.get(url + "/health") as response:
            body = await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None
    return tls_port(body.get("tls_port")) if isinstance(body, dict) else None


async def is_peer(session, url, fingerprint):
    """Whether the TLS peer at `url` holds the pinned certificate; only /health is asked, no token."""
    try:
        async with asyncio.timeout(10), session.get(url + "/health", ssl=pinned(fingerprint)):
            return True
    except (aiohttp.ClientError, TimeoutError):
        return False


PAIRING_CODE = re.compile(r"[23456789ABCDEFGHJKMNPQRSTVWXYZ]{8}")


def pairing_code(value):
    """The 8-character code shown on the TV, or None when `value` is something else (a token)."""
    code = re.sub(r"[\s-]", "", value or "").upper()
    return code if PAIRING_CODE.fullmatch(code) else None


async def pair(session, url, code, name="Home Assistant", fingerprint=None):
    """Exchange the code shown on the TV for this client's own token; pinned when `fingerprint` is set."""
    url = validate_url(url)
    try:
        async with asyncio.timeout(10):
            async with session.post(
                url + "/pair",
                json={"code": code, "name": name},
                ssl=pinned(fingerprint) if fingerprint else True,
            ) as response:
                try:
                    body = await response.json(content_type=None)
                except ValueError as exc:
                    raise BridgeClientError("Unexpected pairing reply") from exc
    except aiohttp.ServerFingerprintMismatch as exc:
        raise BridgeIdentityError("The bridge offered another certificate") from exc
    if response.status == 200 and isinstance(body, dict) and isinstance(body.get("token"), str):
        return body
    error = (body.get("error") or {}) if isinstance(body, dict) else {}
    if response.status in (403, 429):
        raise BridgeAuthError(error.get("message") or "Pairing was refused", error.get("code"))
    raise BridgeClientError(error.get("message") or "Pairing failed", error.get("code"))


def validate_url(value):
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise ValueError("Use an http(s) bridge address without credentials, path, or query")
    _ = parsed.port  # validate malformed/out-of-range ports
    return value.rstrip("/")


class BridgeClient:
    def __init__(
        self, session, url, token, on_state=None, on_disconnect=None, on_event=None, fingerprint=None
    ):
        self.session = session
        self.url = validate_url(url)
        self.token = token
        self.fingerprint = fingerprint  # set: only the TLS peer with this certificate gets the token
        self.on_state = on_state
        self.on_disconnect = on_disconnect
        self.on_event = on_event
        self.state = None
        self.ws = None
        self.reader = None
        self.pending = {}

    @property
    def connected(self):
        return self.ws is not None and not self.ws.closed

    async def connect(self):
        try:
            async with asyncio.timeout(10):
                self.ws = await self.session.ws_connect(
                    self.url + "/ws",
                    headers={"Authorization": "Bearer " + self.token},
                    heartbeat=20,
                    max_msg_size=1024 * 1024,
                    timeout=aiohttp.ClientWSTimeout(ws_close=5),
                    ssl=pinned(self.fingerprint) if self.fingerprint else True,
                )
        except aiohttp.ServerFingerprintMismatch as exc:
            raise BridgeIdentityError("The bridge offered another certificate") from exc
        except aiohttp.WSServerHandshakeError as exc:
            if exc.status == 401:
                raise BridgeAuthError("Bridge rejected the token") from exc
            raise BridgeClientError("Bridge handshake failed") from exc
        try:
            initial = await asyncio.wait_for(self.ws.receive_json(), 10)
            if (
                not isinstance(initial, dict)
                or initial.get("type") != "state"
                or initial.get("protocol") != 1
                or not isinstance(initial.get("device_id"), str)
                or not isinstance(initial.get("apps"), list)
            ):
                raise BridgeClientError("Unsupported bridge protocol")
            self.state = initial
        except BaseException:
            await self.ws.close()
            raise
        self.reader = asyncio.create_task(self._read())
        return self.state

    async def _read(self):
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    break
                data = msg.json()
                if not isinstance(data, dict):
                    raise ValueError("Expected a protocol object")
                if data.get("type") == "state":
                    self.state = data
                    if self.on_state:
                        self.on_state(data)
                elif data.get("type") == "event" and self.on_event:
                    self.on_event(data)
                elif data.get("type") == "result":
                    future = self.pending.get(data.get("id"))
                    if future and not future.done():
                        future.set_result(data)
        except (ValueError, TypeError, KeyError, aiohttp.ClientError, ConnectionError):
            # Treat malformed protocol data as a lost connection so HA reconnects.
            pass
        finally:
            await self.ws.close()
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(BridgeClientError("Bridge disconnected"))
            if self.on_disconnect:
                self.on_disconnect()

    async def command(self, command, **kwargs):
        if not self.connected:
            raise BridgeClientError("Bridge is disconnected")
        request_id = str(uuid.uuid4())
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        try:
            await self.ws.send_str(compact({"id": request_id, "command": command, **kwargs}))
            # A cold launch waits for a window, then readiness, then the navigation itself.
            response = await asyncio.wait_for(future, COMMAND_TIMEOUT)
            if not response["ok"]:
                error = response["error"]
                raise BridgeClientError(error["message"], error.get("code"), refused_origin(error))
            return response["result"]
        finally:
            self.pending.pop(request_id, None)

    async def close(self):
        self.on_disconnect = None
        if self.ws:
            await self.ws.close()
        if self.reader:
            self.reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.reader
