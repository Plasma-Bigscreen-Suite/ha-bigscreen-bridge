"""Actions for Glance overlays, Ambient, the assistant, Couchloom Cast and the fixed applications.

Registered once, in `async_setup`. Each action targets one or more Bigscreen devices (by device,
entity or area; with no target and exactly one television, that one), is validated here with
the bounds of the shared contract, and becomes one bridge command per television. Camera entities
are turned into signed sources first (`camera_sources.py`). Called for a response, an action
answers for each television with the bridge's result or the code of its refusal.
"""

from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations

from . import cards, live
from .camera_sources import fill_sources
from .client import ERRORS, BridgeClientError, code_of, status_of
from .const import AMBIENT_CHOICES, DOMAIN
from .context import build_context
from .lookup import MUSIC, lookup
from .media_player import couchside_music
from .playback import play
from .references import close_cards, store
from .validation import number, pattern, text, url

TARGET = ("device_id", "entity_id", "area_id")
TITLE = text(1, 200)
ID = pattern(r"[A-Za-z0-9_.:-]{1,128}")
KEY = pattern(r"[a-z0-9_.-]{1,64}")
LIFECYCLE = "overlay_lifecycle"  # in the snapshot's `features`: the bridge takes `key` itself
SHOWN, PAGED = 30, 120  # seconds a card stays; the second for one of several pages with `auto`
KEYED = ("glance_dismiss", "glance_expand", "glance_minimize")  # commands that take a `key`
CAMERA = vol.All(cv.entity_domain("camera"), pattern(r"camera\.[a-z0-9_]{1,255}"))
TARGET_FIELDS = {
    vol.Optional("device_id"): vol.All(cv.ensure_list, [cv.string]),
    vol.Optional("entity_id"): cv.entity_ids,
    vol.Optional("area_id"): vol.All(cv.ensure_list, [cv.string]),
}
SHOW_OPTIONS = {
    vol.Optional("presentation"): vol.In(["passive", "interactive", "fullscreen"]),
    vol.Optional("position"): vol.In(["top_right", "top_left", "bottom_right", "bottom_left", "center"]),
    vol.Optional("width"): number(0.1, 1.0),
    vol.Optional("aspect"): vol.In(["16:9", "4:3", "1:1", "auto"]),
    vol.Optional("margin"): number(0, 400),
    vol.Optional("radius"): number(0, 64),
    vol.Optional("opacity"): number(0.2, 1.0),
    vol.Optional("duration"): number(0, 3600),
    vol.Optional("priority"): number(0, 100, integer=True),
    vol.Optional("muted"): cv.boolean,
    vol.Optional("pause_media"): cv.boolean,
    vol.Optional("expandable"): cv.boolean,
    vol.Optional("animation"): vol.In(["fade", "slide", "none"]),
    vol.Optional("key"): KEY,
}
CONTENT = ("camera_entity", "image_url", "video_url", "notification", "sensor_items")
SENSOR_ITEM = vol.Schema(
    {
        vol.Required("label"): text(1, 64),
        vol.Required("value"): vol.Any(number(-1e308, 1e308), text(1, 64)),
        vol.Optional("unit"): text(1, 16),
    }
)

SENSOR_ITEMS = vol.All(cv.ensure_list, vol.Length(1, 8), [SENSOR_ITEM])


def _one_content(data):
    if sum(key in data for key in CONTENT) != 1:
        raise vol.Invalid("give exactly one of " + ", ".join(CONTENT))
    if "sensor_items" in data and "title" not in data:
        raise vol.Invalid("sensor_items need a title")
    return data


SHOW = vol.All(
    vol.Schema(
        {
            **TARGET_FIELDS,
            vol.Exclusive("camera_entity", "content"): CAMERA,
            vol.Exclusive("image_url", "content"): url,
            vol.Exclusive("video_url", "content"): url,
            vol.Exclusive("notification", "content"): vol.Schema(
                {
                    vol.Required("title"): TITLE,
                    vol.Optional("message"): text(1, 500),
                    vol.Optional("icon"): pattern(r"[A-Za-z0-9_.-]{1,128}"),
                }
            ),
            vol.Exclusive("sensor_items", "content"): SENSOR_ITEMS,
            vol.Optional("title"): TITLE,
            vol.Optional("snapshot_interval"): number(1, 60),
            **SHOW_OPTIONS,
        }
    ),
    _one_content,
)


def _show(data):
    title = {"title": data["title"]} if "title" in data else {}
    if "camera_entity" in data:
        content = {"type": "camera", "entity": data["camera_entity"], **title}
        if "snapshot_interval" in data:
            content["snapshot_interval"] = data["snapshot_interval"]
    elif "image_url" in data or "video_url" in data:
        kind = "image" if "image_url" in data else "video"
        content = {"type": kind, "url": data[f"{kind}_url"], **title}
    elif "notification" in data:
        content = {"type": "notification", **data["notification"]}
    else:
        content = {"type": "sensor", "title": data["title"], "items": data["sensor_items"]}
    options = {str(key): data[str(key)] for key in SHOW_OPTIONS if str(key) in data}
    return {"content": content, **options}


OPEN = vol.Schema(
    {
        **TARGET_FIELDS,
        vol.Required("experience"): ID,
        vol.Exclusive("camera_entity", "params"): CAMERA,
        vol.Exclusive("camera_entities", "params"): vol.All(cv.ensure_list, vol.Length(2, 6), [CAMERA]),
        vol.Exclusive("url", "params"): url,
        vol.Optional("presentation"): vol.In(["passive", "interactive", "fullscreen"]),
        vol.Optional("pause_media"): cv.boolean,
    }
)


def _open(data):
    arguments = {"experience": data["experience"]}
    if "camera_entity" in data:
        arguments["params"] = {"entity": data["camera_entity"]}
    elif "camera_entities" in data:
        arguments["params"] = {"cameras": [{"entity": entity} for entity in data["camera_entities"]]}
    elif "url" in data:
        arguments["params"] = {"url": data["url"]}
    arguments.update({key: data[key] for key in ("presentation", "pause_media") if key in data})
    return arguments


IDS = vol.All(cv.ensure_list, [ID])
DATE = vol.Any(None, vol.All(cv.date, lambda value: value.isoformat()))  # null: no limit
# Ambient's `configure` keys with Ambient's own ranges; the value sets are const.AMBIENT_CHOICES.
CONFIGURE_FIELDS = {
    vol.Optional("enabled"): cv.boolean,
    vol.Optional("collection"): ID,
    vol.Optional("interval"): number(5, 3600, integer=True),
    vol.Optional("show_clock"): cv.boolean,
    vol.Optional("show_date"): cv.boolean,
    vol.Optional("show_music"): cv.boolean,
    vol.Optional("idle_timeout"): number(30, 86400, integer=True),
    vol.Optional("albums"): vol.All(IDS, vol.Length(max=50)),
    vol.Optional("people"): vol.All(IDS, vol.Length(max=20)),
    vol.Optional("favorites"): cv.boolean,
    vol.Optional("tags"): vol.All(IDS, vol.Length(max=20)),
    vol.Optional("taken_after"): DATE,
    vol.Optional("taken_before"): DATE,
    vol.Optional("cache_limit_mb"): number(64, 65536, integer=True),
    vol.Optional("paused_video_timeout"): number(0, 86400, integer=True),
    vol.Optional("expose_photo_details"): cv.boolean,
    vol.Optional("overscan"): number(0, 10, integer=True),
    vol.Optional("relocate_minutes"): number(1, 60, integer=True),
    **{vol.Optional(key): vol.In(values) for key, values in AMBIENT_CHOICES.items()},
}
CONFIGURE = vol.All(
    vol.Schema({**TARGET_FIELDS, **CONFIGURE_FIELDS}),
    cv.has_at_least_one_key(*(str(key) for key in CONFIGURE_FIELDS)),
)


def _passthrough(data):
    return {key: value for key, value in data.items() if key not in TARGET}


def _plain(**fields):
    return vol.Schema({**TARGET_FIELDS, **{vol.Optional(key): check for key, check in fields.items()}})


def _key_alone(data):
    if "key" in data and "all" in data:
        raise vol.Invalid("give key or all, not both")
    return data


def _overlay(**fields):
    """An overlay command for the overlay on screen, one named by `overlay_id`, or one by `key`."""
    schema = {
        **TARGET_FIELDS,
        vol.Exclusive("overlay_id", "overlay"): ID,
        vol.Exclusive("key", "overlay"): KEY,
        **{vol.Optional(key): check for key, check in fields.items()},
    }
    return vol.All(vol.Schema(schema), _key_alone)


APPLICATIONS = ("couchside", "stremio", "flimmer", "vacuumtube")
# Couchloom Cast: the television's owner decides what Home Assistant may do (it may turn a
# `play_now` into a request on the TV, or refuse); the bridge and Cast check every argument again.
CAST_SEND = _plain(action=vol.In(["play_now", "ask"]), start_time=number(0, 172800)).extend(
    {vol.Required("url"): url}
)
CAST_ENQUEUE = _plain().extend({vol.Required("url"): url})
CAST_CONTROL = _plain().extend({vol.Required("action"): vol.In(["play", "pause", "next", "previous"])})
# action -> (bridge command, schema, data -> bridge arguments)
ACTIONS = {
    "show_overlay": ("glance_show", SHOW, _show),
    "open_experience": ("glance_open", OPEN, _open),
    "expand_overlay": ("glance_expand", _overlay(), _passthrough),
    "minimize_overlay": ("glance_minimize", _overlay(), _passthrough),
    "dismiss_overlay": ("glance_dismiss", _overlay(all=cv.boolean), _passthrough),
    "start_ambient": ("ambient_start", _plain(reason=pattern(r"[a-z_]{1,32}")), _passthrough),
    "stop_ambient": ("ambient_stop", _plain(), _passthrough),
    "configure_ambient": ("ambient_configure", CONFIGURE, _passthrough),
    "activate_assistant": (
        "assist_activate",
        _plain(mode=vol.In(["listen", "hold"])),
        lambda data: {"source": "home_assistant", **({"mode": data["mode"]} if "mode" in data else {})},
    ),
    "toggle_assistant": ("assist_toggle", _plain(), lambda data: {"source": "home_assistant"}),
    "finish_assistant": ("assist_finish", _plain(), _passthrough),
    "cancel_assistant": ("assist_cancel", _plain(), _passthrough),
    "cast_send": ("cast_send", CAST_SEND, _passthrough),
    "cast_enqueue": ("cast_enqueue", CAST_ENQUEUE, _passthrough),
    "cast_stop": ("cast_stop", _plain(), _passthrough),
    "cast_control": ("cast_control", CAST_CONTROL, _passthrough),
    "launch_application": (
        "focus",
        vol.Schema({**TARGET_FIELDS, vol.Required("application"): vol.In(APPLICATIONS)}),
        lambda data: {"app": data["application"]},
    ),
}


def loaded(hass):
    """Coordinators of the televisions that are set up."""
    return [
        entry.runtime_data
        for entry in hass.config_entries.async_entries(DOMAIN)
        if getattr(entry, "runtime_data", None) is not None
    ]


def _targeted_devices(hass, data):
    """The bridge device ids the call's target names."""
    devices, entities = dr.async_get(hass), er.async_get(hass)
    device_ids = set(data.get("device_id", []))
    for entity_id in data.get("entity_id", []):
        entry = entities.async_get(entity_id)
        if entry and entry.device_id:
            device_ids.add(entry.device_id)
    for area_id in data.get("area_id", []):
        device_ids |= {device.id for device in dr.async_entries_for_area(devices, area_id)}
        device_ids |= {e.device_id for e in er.async_entries_for_area(entities, area_id) if e.device_id}
    found = set()
    for device_id in device_ids:
        device = devices.async_get(device_id)
        if device:
            found |= {value for domain, value in device.identifiers if domain == DOMAIN}
    return found


def coordinators(hass, data):
    """The televisions an action is for; ServiceValidationError when that is none or unclear."""
    available = loaded(hass)
    if not any(data.get(key) for key in TARGET):
        if len(available) == 1:
            return available
    else:
        wanted = _targeted_devices(hass, data)
        chosen = [c for c in available if c.data and c.data.get("device_id") in wanted]
        if chosen:
            return chosen
    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_target")


def offline(entry):
    return {"status": "unavailable", "code": "tv_offline", "tv": entry.title}


def one_tv(hass, data):
    """The one television an assistant's action is for, or the answer that says why there is none.

    The answer names the televisions to choose from, so the assistant can ask.
    """
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False, include_disabled=False)
    chosen = entries
    if any(data.get(key) for key in TARGET):
        wanted = _targeted_devices(hass, data)
        chosen = [entry for entry in entries if entry.unique_id in wanted]
    if len(chosen) != 1:
        names = [entry.title for entry in chosen or entries]
        return {"status": "error", "code": "tv_required", "televisions": names}
    coordinator = getattr(chosen[0], "runtime_data", None)
    if coordinator is None or not coordinator.last_update_success:
        return offline(chosen[0])
    return coordinator


def failure(exc, origin=None):
    """The translated error for a refused command; `origin` is the one sent, if the TV does not say."""
    code = code_of(exc)
    if code == "unsupported":
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="component_unavailable",
            translation_placeholders={"code": code},
        )
    origin = getattr(exc, "origin", None) or origin
    if code == "untrusted" and origin:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="untrusted_origin",
            translation_placeholders={"origin": origin},
        )
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key="command_failed", translation_placeholders={"code": code}
    )


def origin_of(url):
    """`scheme://host:port` as Glance writes it (lower case, the port always given)."""
    parts = urlsplit(url)
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}:{parts.port or (443 if parts.scheme == 'https' else 80)}"


def first_origin(value):
    """The origin of the first `url` in a request: what an older television refused without saying."""
    if isinstance(value, dict):
        if isinstance(value.get("url"), str):
            return origin_of(value["url"])
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            if found := first_origin(item):
                return found
    return None


def by_key(coordinator, command, arguments):
    """Arguments for this television of an overlay command that may name a `key`; None: nothing to do.

    A bridge with `overlay_lifecycle` takes the key itself. For an older bridge the key becomes
    the id of the overlay on screen with that key. With none on screen a dismiss has nothing to
    do, and an expand or minimize is refused as the newer bridge refuses it (`not_found`).
    """
    data = coordinator.data or {}
    if command not in KEYED or "key" not in arguments or LIFECYCLE in (data.get("features") or []):
        return arguments
    active = ((data.get("components") or {}).get("glance") or {}).get("active")
    rest = {name: value for name, value in arguments.items() if name != "key"}
    if isinstance(active, dict) and active.get("key") == arguments["key"] and active.get("overlay_id"):
        return {**rest, "overlay_id": active["overlay_id"]}
    if command == "glance_dismiss":
        return None
    raise HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key="command_failed",
        translation_placeholders={"code": "not_found"},
    )


async def send(hass, coordinator, command, arguments):
    """One bridge command to one television, with camera sources filled in and errors translated.

    Returns the bridge's result; {} when there was nothing to do.
    """
    arguments = by_key(coordinator, command, arguments)
    if arguments is None:
        return {}
    filled, cameras = await fill_sources(hass, coordinator.entry, command, arguments)
    references, entry_id, key = store(hass), coordinator.entry.entry_id, filled.get("key")
    # From here on the key may belong to this overlay, and no longer to a card with references.
    shows = command in ("glance_show", "glance_open")
    replaced = references.replaced(entry_id, key) if shows else []
    try:
        result = await coordinator.client.command(command, **filled)
    except ERRORS as exc:
        if command == "glance_dismiss" and "key" in filled and getattr(exc, "code", None) == "not_found":
            return {}  # dismissed already: by the person, by its timeout, or never shown
        if isinstance(exc, BridgeClientError) and exc.code not in (None, "command_timeout"):
            references.restore(replaced)  # refused, so the card is still there
            close_cards(hass, coordinator, references.dead_cards(entry_id))
        raise failure(exc, first_origin(filled)) from exc
    # Signed URLs for these may be renewed when the television asks (glance_request).
    coordinator.sent_cameras |= cameras
    overlay_id = result.get("overlay_id") if shows and isinstance(result, dict) else None
    if isinstance(overlay_id, str):
        references.shown(entry_id, key, overlay_id, cards.references(filled.get("content")))
        close_cards(hass, coordinator, references.dead_cards(entry_id))  # retired while it was sent
    return result


def error_code(exc):
    """The machine-readable code of an error that `send` raised."""
    return (exc.translation_placeholders or {}).get("code") or exc.translation_key


def _handler(hass, command, build):
    async def handle(call):
        data = dict(call.data)
        arguments = build(data)
        rows = []
        for coordinator in coordinators(hass, data):
            row = {"tv": coordinator.entry.title}
            try:
                result = await send(hass, coordinator, command, arguments)
                rows.append({**row, "ok": True, "result": result})
            except HomeAssistantError as exc:
                if not call.return_response:
                    raise
                rows.append({**row, "ok": False, "error": {"code": error_code(exc)}})
        return {"televisions": rows} if call.return_response else None

    return handle


def _one_card(data):
    if ("card" in data) == ("builtin" in data):
        raise vol.Invalid("give exactly one of card, builtin")
    if ("result_set" in data) != (data.get("builtin") == "media_results"):
        raise vol.Invalid("result_set belongs to the built-in card media_results, which needs it")
    return data


SHOW_CARD = vol.All(
    vol.Schema(
        {
            **TARGET_FIELDS,
            vol.Optional("card"): cards.CARD,
            vol.Optional("builtin"): vol.In(["now_playing", "audio_diagnostics", "media_results"]),
            vol.Optional("result_set"): cards.REF,
            **{key: SHOW_OPTIONS[key] for key in ("position", "duration", "key")},
            # `auto`: passive while the card fits one page. A passive card shows its first page only.
            vol.Optional("presentation"): vol.In(["auto", "passive", "interactive", "fullscreen"]),
        }
    ),
    _one_card,
)


def _refusal(code):
    """The answer of `show_card` when nothing is shown."""
    status = "unavailable" if code in cards.UNAVAILABLE else status_of(code)
    return {"status": status, "code": code, "overlay_id": None, "items": 0, "pages": 0}


async def _card_words(hass):
    """The fixed text of the built-in cards by key, in Home Assistant's language, else in English."""
    found = await async_get_translations(hass, hass.config.language, "selector", [DOMAIN])
    prefix = f"component.{DOMAIN}.selector.card_text.options."
    return {key.removeprefix(prefix): said for key, said in found.items() if key.startswith(prefix)}


def _builtin_card(hass, coordinator, data, words):
    if data["builtin"] == "audio_diagnostics":
        return cards.audio_card(build_context(coordinator.data), words)
    if data["builtin"] == "media_results":
        references = store(hass)
        rows = references.listing(data["result_set"], coordinator.entry.entry_id)
        expires = references.remaining(data["result_set"])
        if not rows or expires < cards.SHORTEST:
            raise cards.Refused("unknown_reference")
        return cards.results_card(rows, expires, words)
    card = cards.now_playing_card(coordinator.data, couchside_music(hass, coordinator.data), words)
    if card is None:
        raise cards.Refused("nothing_playing")
    return card


LIVE = vol.Schema(
    {
        **TARGET_FIELDS,
        vol.Required("kind"): vol.In(live.KINDS),
        vol.Optional("show", default=False): cv.boolean,
    }
)


async def _live_summary(hass, coordinator, call):
    """What the owner's sources of one kind say, also shown when asked for and there is something."""
    kind, entry = call.data["kind"], coordinator.entry
    words = await _card_words(hass)
    answer, card = live.summary(hass, entry.options, kind, words)
    if answer["code"] == "not_configured":
        option = f"component.{DOMAIN}.options.step.live_sources.data.{live.OPTION[kind]}"
        labels = await async_get_translations(hass, hass.config.language, "options", [DOMAIN])
        answer["configure"] = labels.get(option)
    if card is None or not call.data["show"]:
        return answer
    try:
        if kind == "radar":
            content = live.radar_picture(hass, entry, answer, words)
        elif code := cards.supported(coordinator.data, card["layout"]):
            raise cards.Refused(code)
        else:
            content = cards.encode(card)
        request = {"content": content, "presentation": "passive", "duration": live.SHOWN, "key": "couchloom"}
        await send(hass, coordinator, "glance_show", request)
    except cards.Refused as exc:
        return {**answer, "show_code": exc.code}
    except HomeAssistantError as exc:
        return {**answer, "show_code": error_code(exc)}
    return {**answer, "shown": True}


async def _show_card(hass, coordinator, call):
    data = call.data
    choice = data.get("builtin") == "media_results"
    presentation = data.get("presentation", "interactive" if choice else "passive")
    try:
        if "card" in data:
            card = data["card"]
        else:
            card = _builtin_card(hass, coordinator, data, await _card_words(hass))
        if isinstance(card, cards.Refused):  # another version's card, or one that is too large
            raise card
        if code := cards.supported(coordinator.data, card["layout"]):
            raise cards.Refused(code)
        content = cards.encode(card)
        duration = 0 if choice else SHOWN
        if presentation == "auto":
            paged = cards.pages(card) > 1
            presentation = "interactive" if paged else "passive"
            duration = PAGED if paged and not choice else duration
        request = {
            "content": content,
            "presentation": presentation,
            # 0 is until dismissed, which would outlive references on the card: then as long as they
            # work. That is the default for results, as choosing one takes time.
            "duration": data.get("duration", duration) or card.get("expires", 0),
            "key": data.get("key", "couchloom"),
            **({"position": data["position"]} if "position" in data else {}),
        }
        result = await send(hass, coordinator, "glance_show", request)
    except cards.Refused as exc:
        return _refusal(exc.code)
    except HomeAssistantError as exc:
        return _refusal(error_code(exc))
    return {
        "status": "shown",
        "code": None,
        "overlay_id": result.get("overlay_id"),
        "items": len(card.get("items", [])),
        "pages": cards.pages(card),
    }


def _episode_numbers(data):
    given = [key in data for key in ("season", "episode")]
    if any(given) != (data["kind"] == "episode") or any(given) != all(given):
        raise vol.Invalid("season and episode belong to the kind episode, which needs both")
    return data


LOOKUP = vol.All(
    vol.Schema(
        {
            **TARGET_FIELDS,
            vol.Required("kind"): vol.In(["movie", "series", "episode", "youtube", "channel", *MUSIC]),
            vol.Required("query"): TITLE,
            vol.Optional("limit", default=5): number(1, 8, integer=True),
            vol.Optional("season"): number(1, 999, integer=True),
            vol.Optional("episode"): number(1, 999, integer=True),
        }
    ),
    _episode_numbers,
)


async def _lookup_media(hass, coordinator, call):
    wanted = _passthrough(call.data)
    return await lookup(hass, coordinator, call.context.user_id, **wanted, context=call.context)


PLAY = vol.Schema(
    {**TARGET_FIELDS, vol.Required("ref"): cards.REF, vol.Optional("resume", default=False): cv.boolean}
)


async def _play_reference(hass, coordinator, call):
    ref, resume = call.data["ref"], call.data["resume"]
    return await play(hass, coordinator, call.context.user_id, ref, resume, context=call.context)


async def _get_context(hass, coordinator, call):
    return {**build_context(coordinator.data), "tv": coordinator.entry.title}


# The assistant's actions, each for one television: action -> (schema, handler). A refusal the
# assistant can act on is an answer with a `status` and a `code`, not an error.
ANSWERS = {
    "get_context": (_plain(), _get_context),
    "live_summary": (LIVE, _live_summary),
    "lookup_media": (LOOKUP, _lookup_media),
    "play_reference": (PLAY, _play_reference),
    "show_card": (SHOW_CARD, _show_card),
}


def _answer(hass, answer):
    async def handle(call):
        coordinator = one_tv(hass, call.data)
        if isinstance(coordinator, dict):
            return coordinator
        return await answer(hass, coordinator, call)

    return handle


def async_register(hass):
    """Register every action once."""
    for action, (command, schema, build) in ACTIONS.items():
        if not hass.services.has_service(DOMAIN, action):
            hass.services.async_register(
                DOMAIN,
                action,
                _handler(hass, command, build),
                schema=schema,
                supports_response=SupportsResponse.OPTIONAL,
            )
    for action, (schema, answer) in ANSWERS.items():
        if not hass.services.has_service(DOMAIN, action):
            hass.services.async_register(
                DOMAIN,
                action,
                _answer(hass, answer),
                schema=schema,
                supports_response=SupportsResponse.OPTIONAL,
            )
