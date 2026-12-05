"""Camera entities turned into short-lived URLs the television can play.

Glance holds no Home Assistant token. For each camera it is given ordered `sources`: the
camera's HLS stream when it has one (its URL carries its own token), then a signed MJPEG
stream and a signed snapshot, signed as Home Assistant's read-only content user. Every URL is
prefixed with the address the television uses to reach Home Assistant.
"""

import asyncio
import copy
from datetime import timedelta

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .const import DOMAIN

MARGIN, LIMIT = 60, 3600  # seconds a signed URL outlives the overlay; the longest it lives
HLS_TIMEOUT = 10  # seconds to wait for a camera's stream to start


def lifetime(duration):
    """Overlay duration plus a margin, at most an hour; until-dismissed overlays get the hour."""
    if type(duration) not in (int, float) or duration <= 0:
        return timedelta(seconds=LIMIT)
    return timedelta(seconds=min(duration + MARGIN, LIMIT))


def television_url(hass, entry):
    """The Home Assistant address the television uses, without a trailing slash."""
    configured = entry.options.get("television_url")
    if configured:
        return configured.rstrip("/")
    try:
        return get_url(hass, allow_external=False, allow_cloud=False).rstrip("/")
    except NoURLAvailableError as exc:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_television_url") from exc


async def camera_sources(hass, base, entity_id, expires):
    """Ordered `sources` for one camera: HLS when it streams, then signed MJPEG and snapshot."""
    # Imported here: this module must load without the camera and http components set up.
    from homeassistant.components.camera import async_request_stream
    from homeassistant.components.http.auth import async_sign_path

    sources = []
    try:
        async with asyncio.timeout(HLS_TIMEOUT):
            stream = await async_request_stream(hass, entity_id, fmt="hls")
        sources.append({"kind": "hls", "url": base + stream})
    except (HomeAssistantError, TimeoutError):
        pass  # no stream support, camera off: the signed sources remain
    for kind, view in (("mjpeg", "camera_proxy_stream"), ("snapshot", "camera_proxy")):
        path = async_sign_path(hass, f"/api/{view}/{entity_id}", expires, use_content_user=True)
        sources.append({"kind": kind, "url": base + path})
    return sources


def camera_objects(command, arguments):
    """The camera objects in a `glance_show` or `glance_open` request, as references."""
    found = []
    if command == "glance_show":
        content = arguments.get("content")
        if isinstance(content, dict) and content.get("type") == "camera":
            found.append(content)
        elif isinstance(content, dict) and content.get("type") == "experience":
            found += _experience(content.get("experience"), content.get("params"))
    elif command == "glance_open":
        found += _experience(arguments.get("experience"), arguments.get("params"))
    return [item for item in found if isinstance(item, dict) and isinstance(item.get("entity"), str)]


def _experience(experience, params):
    if experience == "camera":
        return [params]
    if experience == "cameras" and isinstance(params, dict) and isinstance(params.get("cameras"), list):
        return list(params["cameras"])
    return []


async def fill_sources(hass, entry, command, arguments):
    """`arguments` with `sources` in every camera object that has none, and the cameras used."""
    arguments = copy.deepcopy(arguments)
    cameras = [item for item in camera_objects(command, arguments) if "sources" not in item]
    if not cameras:
        return arguments, set()
    base = television_url(hass, entry)
    expires = lifetime(arguments.get("duration"))
    for item in cameras:
        if hass.states.get(item["entity"]) is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="camera_not_found",
                translation_placeholders={"entity_id": item["entity"]},
            )
        item["sources"] = await camera_sources(hass, base, item["entity"], expires)
    return arguments, {item["entity"] for item in cameras}
