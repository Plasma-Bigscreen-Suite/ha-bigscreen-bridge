"""The television's player and the Stremio, Flimmer and YouTube players."""

import json

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature as F
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_platform
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import DEVICE_ID, Failure
from ..snapshots import SENDSPIN, app, snapshot
from . import entity_id, music_assistant, push, setup, unload

PLAYING = {
    "state": "playing",
    "title": "Show",
    "type": "series",
    "episode": "S02E05",
    "poster": "http://tv.local/p.jpg",
    "position": 10,
    "duration": 100,
    "updated_at": "2026-12-06T10:00:00+00:00",
    "content_id": "tt1",
    "volume": 0.7,
    "muted": False,
}
TRANSPORT = ["play", "pause", "stop", "seek", "volume_set", "volume_mute"]


def apps(**per_app):
    """The four applications, with per-application overrides."""
    return [app(i, **per_app.get(i, {})) for i in ("couchside", "stremio", "flimmer", "vacuumtube")]


def stremio_playing(**extra):
    return {
        "running": True,
        "control_available": True,
        "capabilities": TRANSPORT,
        "media": dict(PLAYING),
        **extra,
    }


@pytest.fixture
async def loaded(hass, fake_bridge, entry):
    async def started(state):
        fake_bridge.state = state
        await setup(hass, entry)
        return entry

    yield started
    if entry.state is ConfigEntryState.LOADED:
        await unload(hass, entry)


def player(hass, key="active"):
    return hass.states.get(entity_id(hass, "media_player", key))


async def call(hass, service, target, **data):
    await hass.services.async_call("media_player", service, {"entity_id": target, **data}, blocking=True)


def recorder(hass, services):
    """Stand-in media_player services of Music Assistant; returns the calls they receive."""
    calls = []

    async def record(call: ServiceCall):
        calls.append((call.service, dict(call.data)))

    for service in services:
        hass.services.async_register("media_player", service, record)
    return calls


async def test_tv_player_state_and_features(hass, fake_bridge, loaded):
    entry = await loaded(snapshot())
    tv = player(hass)
    assert tv.state == "off"  # nothing in front
    features = F(tv.attributes["supported_features"])
    for feature in (F.VOLUME_SET, F.VOLUME_MUTE, F.TURN_ON, F.TURN_OFF, F.SELECT_SOURCE, F.BROWSE_MEDIA):
        assert feature in features
    assert tv.attributes["source_list"] == ["Couchside", "Stremio TV", "Flimmer", "VacuumTube"]

    await push(hass, fake_bridge, entry, active_app="flimmer")
    assert player(hass).state == "idle"
    assert player(hass).attributes["volume_level"] == 0.4
    assert player(hass).attributes["is_volume_muted"] is False
    for media_state in ("playing", "paused", "buffering"):
        flimmer = {"running": True, "control_available": True, "media": {"state": media_state}}
        await push(hass, fake_bridge, entry, apps=apps(flimmer=flimmer))
        assert player(hass).state == media_state

    await push(hass, fake_bridge, entry, power={"display": {"display_on": False}, "capabilities": []})
    assert player(hass).state == "off"
    await push(hass, fake_bridge, entry, audio={}, power={})
    features = F(player(hass).attributes["supported_features"])
    assert F.VOLUME_SET not in features
    assert F.TURN_ON not in features
    await push(hass, fake_bridge, entry, available=False)
    assert player(hass).state == STATE_UNAVAILABLE


async def test_app_player_availability_and_state(hass, fake_bridge, loaded):
    entry = await loaded(snapshot(apps=apps(vacuumtube={"installed": False})))
    assert entity_id(hass, "media_player", "stremio")
    assert player(hass, "stremio").state == "off"
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("media_player", DOMAIN, f"{DEVICE_ID}_vacuumtube") is None

    await push(hass, fake_bridge, entry, apps=apps(stremio={"hook_installed": False}))
    assert player(hass, "stremio").state == STATE_UNAVAILABLE
    await push(hass, fake_bridge, entry, apps=apps(stremio={"running": True}))
    assert player(hass, "stremio").state == STATE_UNAVAILABLE  # running, but cannot be controlled
    await push(hass, fake_bridge, entry, apps=apps(stremio={"running": True, "control_available": True}))
    assert player(hass, "stremio").state == "idle"

    await push(hass, fake_bridge, entry, active_app="stremio", apps=apps(stremio=stremio_playing()))
    own = F(player(hass, "stremio").attributes["supported_features"])
    for feature in (F.PLAY, F.PAUSE, F.STOP, F.SEEK, F.VOLUME_SET, F.VOLUME_MUTE, F.TURN_ON, F.PLAY_MEDIA):
        assert feature in own
    assert F.SELECT_SOURCE not in own
    tv = F(player(hass).attributes["supported_features"])
    assert F.PLAY in tv
    assert player(hass).attributes["volume_level"] == 0.4  # the system volume, not the app's
    assert player(hass, "stremio").attributes["volume_level"] == 0.7
    assert player(hass, "stremio").attributes["source"] == "Stremio TV"


@pytest.mark.parametrize("key", ["active", "vacuumtube"])
async def test_pause_without_its_capability_is_exposed_for_a_paused_player_that_offers_play(
    hass, fake_bridge, loaded, key
):
    """The one exception to "expose a feature only when the bridge reports the matching capability".
    What the bridge paused for an interruption becomes the viewer's pause by a pause of its own.
    VacuumTube offers `pause` only while it plays, and refuses it once paused."""

    def youtube(state, *capabilities):
        media = {"state": state, "title": "Cats"}
        shown = {"running": True, "control_available": True, "capabilities": list(capabilities)}
        return {"active_app": "vacuumtube", "apps": apps(vacuumtube={**shown, "media": media})}

    def features():
        return F(player(hass, key).attributes["supported_features"])

    entry = await loaded(snapshot(**youtube("paused", "play", "stop")))
    target = entity_id(hass, "media_player", key)
    assert F.PAUSE in features()
    fake_bridge.results["pause"] = Failure("unsupported")
    await call(hass, "media_pause", target)
    assert fake_bridge.commands[-1] == {"command": "pause", "app": "vacuumtube"}
    fake_bridge.results["pause"] = Failure("command_timeout", "no answer")
    with pytest.raises(HomeAssistantError, match="no answer"):  # any other failure is said
        await call(hass, "media_pause", target)

    await push(hass, fake_bridge, entry, **youtube("playing", "pause", "stop"))
    fake_bridge.results["pause"] = Failure("unsupported")
    with pytest.raises(HomeAssistantError, match="refused"):  # it plays on
        await call(hass, "media_pause", target)


@pytest.mark.parametrize("key", ["active", "vacuumtube"])
@pytest.mark.parametrize(
    ("state", "capabilities", "more"),
    [
        ("idle", ["play", "stop"], {}),
        ("off", ["play"], {"running": False}),
        ("playing", ["play", "stop"], {}),
        ("buffering", ["play", "stop"], {}),
        ("paused", ["stop", "seek"], {}),  # paused, but `play` is not offered
        ("paused", [], {"control_available": False}),
    ],
)
async def test_pause_without_its_capability_is_not_exposed_otherwise(
    hass, fake_bridge, loaded, key, state, capabilities, more
):
    shown = {"running": True, "control_available": True, "capabilities": capabilities, **more}
    shown["media"] = {"state": state, "title": "Cats"}
    await loaded(snapshot(active_app="vacuumtube", apps=apps(vacuumtube=shown)))
    assert F.PAUSE not in F(player(hass, key).attributes["supported_features"])


async def test_media_attributes_per_app(hass, fake_bridge, loaded):
    entry = await loaded(snapshot(active_app="stremio", apps=apps(stremio=stremio_playing())))
    tv = player(hass).attributes
    assert tv["media_title"] == "Show"
    assert tv["media_series_title"] == "Show"
    assert (tv["media_season"], tv["media_episode"]) == (2, 5)
    assert tv["media_content_type"] == "tvshow"
    assert tv["media_content_id"] == "tt1"
    assert (tv["media_position"], tv["media_duration"]) == (10, 100)
    assert tv["media_position_updated_at"] == dt_util.parse_datetime("2026-12-06T10:00:00+00:00")

    channel = {"id": "arte", "name": "ARTE", "current": {"title": "Doku"}}
    flimmer = {"running": True, "control_available": True, "media": {"state": "playing", "channel": channel}}
    await push(hass, fake_bridge, entry, active_app="flimmer", apps=apps(flimmer=flimmer))
    tv = player(hass).attributes
    assert tv["media_title"] == "Doku"
    assert tv["media_channel"] == "ARTE"
    assert tv["media_content_id"] == "arte"
    assert tv["media_content_type"] == "channel"
    assert tv["flimmer_channel"] == channel

    flimmer["media"]["channel"] = {"name": "ARTE"}
    await push(hass, fake_bridge, entry, apps=apps(flimmer=flimmer))
    assert player(hass).attributes["media_title"] == "ARTE"

    view = {"type": "search", "id": "cats"}
    youtube = {
        "running": True,
        "control_available": True,
        "view": view,
        "media": {"state": "paused", "type": "video", "title": "Cats"},
    }
    await push(hass, fake_bridge, entry, active_app="vacuumtube", apps=apps(vacuumtube=youtube))
    tv = player(hass).attributes
    assert tv["youtube_view"] == view
    assert tv["media_content_type"] == "video"
    assert "media_season" not in tv


async def test_couchside_without_music_assistant_uses_sendspin(hass, fake_bridge, loaded):
    now = {
        "app": "couchside",
        "title": "Be Mine",
        "artist": "Ofenbach",
        "album": "A",
        "album_artist": "O",
        "state": "playing",
    }
    await loaded(snapshot(active_app="couchside", now_playing=now))
    tv = player(hass)
    assert tv.state == "playing"
    assert tv.attributes["media_title"] == "Be Mine"
    assert tv.attributes["media_artist"] == "Ofenbach"
    assert tv.attributes["media_album_name"] == "A"
    assert tv.attributes["media_album_artist"] == "O"
    assert tv.attributes["media_content_type"] == "music"
    assert tv.attributes["playing_app"] == "couchside"
    assert tv.attributes["music_assistant_entity_id"] is None


async def test_couchside_with_music_assistant_forwards_playback(hass, fake_bridge, loaded):
    music = music_assistant(hass)
    supported = int(F.PLAY | F.PAUSE | F.STOP | F.NEXT_TRACK | F.PREVIOUS_TRACK | F.SEEK)
    attributes = {
        "media_title": "Be Mine",
        "media_artist": "Ofenbach",
        "media_album_name": "A",
        "media_position": 30,
        "media_duration": 180,
        "entity_picture": "/api/media_player_proxy/ma",
        "supported_features": supported,
    }
    hass.states.async_set(music, "paused", attributes)
    entry = await loaded(snapshot(active_app="couchside", sendspin=SENDSPIN))  # player id from Sendspin
    # Registered after setup, so they replace the media_player component's own services.
    calls = recorder(
        hass, ["media_play", "media_pause", "media_stop", "media_next_track", "media_previous_track"]
    )
    calls_seek = recorder(hass, ["media_seek"])
    tv = player(hass)
    assert tv.state == "paused"
    assert tv.attributes["media_title"] == "Be Mine"
    assert tv.attributes["media_album_name"] == "A"
    assert tv.attributes["entity_picture"] == "/api/media_player_proxy/ma"
    assert tv.attributes["music_assistant_entity_id"] == music
    assert F.NEXT_TRACK in F(tv.attributes["supported_features"])

    target = entity_id(hass, "media_player", "active")
    entity = next(e for e in platform_entities(hass) if e.entity_id == target)
    sent = len(fake_bridge.commands)
    await entity.async_media_play()
    await entity.async_media_pause()
    await entity.async_media_stop()
    await entity.async_media_next_track()
    await entity.async_media_previous_track()
    await entity.async_media_seek(30)
    assert [c[0] for c in calls if c[1]["entity_id"] == music] == [
        "media_play",
        "media_pause",
        "media_stop",
        "media_next_track",
        "media_previous_track",
    ]
    assert calls_seek == [("media_seek", {"entity_id": music, "seek_position": 30})]
    assert len(fake_bridge.commands) == sent

    hass.states.async_set(music, "playing", attributes)
    await hass.async_block_till_done()
    assert player(hass).state == "playing"  # the change shows at once

    hass.states.async_set(music, "weird", attributes)
    await hass.async_block_till_done()
    assert player(hass).state == "idle"

    hass.states.async_set(music, STATE_UNAVAILABLE, {})
    await hass.async_block_till_done()
    with pytest.raises(HomeAssistantError, match="next and previous"):
        await entity.async_media_next_track()  # no longer forwarded
    assert len(calls) == 5
    await push(hass, fake_bridge, entry)


async def test_transport_commands_reach_the_app(hass, fake_bridge, loaded):
    for command in TRANSPORT:
        fake_bridge.results[command] = {}
    await loaded(snapshot(active_app="stremio", apps=apps(stremio=stremio_playing())))
    tv = entity_id(hass, "media_player", "active")
    stremio = entity_id(hass, "media_player", "stremio")
    await call(hass, "media_play", tv)
    assert fake_bridge.commands[-1] == {"command": "play", "app": "stremio"}
    await call(hass, "media_pause", stremio)
    assert fake_bridge.commands[-1] == {"command": "pause", "app": "stremio"}
    await call(hass, "media_stop", tv)
    assert fake_bridge.commands[-1] == {"command": "stop", "app": "stremio"}
    await call(hass, "media_seek", tv, seek_position=42)
    assert fake_bridge.commands[-1] == {"command": "seek", "app": "stremio", "position": 42}
    await call(hass, "volume_set", stremio, volume_level=0.5)
    assert fake_bridge.commands[-1] == {"command": "volume_set", "app": "stremio", "volume_level": 0.5}
    await call(hass, "volume_mute", stremio, is_volume_muted=True)
    assert fake_bridge.commands[-1] == {"command": "volume_mute", "app": "stremio", "muted": True}


async def test_transport_refusals(hass, fake_bridge, loaded):
    entry = await loaded(snapshot(active_app="stremio", apps=apps(stremio=stremio_playing())))
    tv = entity_id(hass, "media_player", "active")
    entity = next(e for e in platform_entities(hass) if e.entity_id == tv)
    sent = len(fake_bridge.commands)
    # Home Assistant offers neither service here; the entity refuses them all the same.
    with pytest.raises(HomeAssistantError, match="next and previous"):
        await entity.async_media_next_track()
    with pytest.raises(HomeAssistantError, match="next and previous"):
        await entity.async_media_previous_track()
    await push(hass, fake_bridge, entry, active_app="couchside")
    with pytest.raises(HomeAssistantError, match="does not support playback control"):
        await entity.async_media_play()
    assert len(fake_bridge.commands) == sent


def platform_entities(hass):
    platforms = entity_platform.async_get_platforms(hass, DOMAIN)
    return [e for p in platforms if p.domain == "media_player" for e in p.entities.values()]


async def test_power_volume_and_sources(hass, fake_bridge, loaded):
    for command in ("screen_on", "screen_off", "focus", "set_volume", "mute", "unmute"):
        fake_bridge.results[command] = {}
    await loaded(snapshot(apps=apps(flimmer={"installed": False})))
    tv = entity_id(hass, "media_player", "active")
    stremio = entity_id(hass, "media_player", "stremio")
    await call(hass, "turn_on", tv)
    assert fake_bridge.commands[-1] == {"command": "screen_on"}
    await call(hass, "turn_off", tv)
    assert fake_bridge.commands[-1] == {"command": "screen_off"}
    await call(hass, "turn_on", stremio)
    assert fake_bridge.commands[-1] == {"command": "focus", "app": "stremio"}
    entity = next(e for e in platform_entities(hass) if e.entity_id == stremio)
    with pytest.raises(HomeAssistantError, match="main Bigscreen player"):
        await entity.async_turn_off()
    await call(hass, "volume_set", tv, volume_level=0.3)
    assert fake_bridge.commands[-1] == {"command": "set_volume", "volume_level": 0.3}
    await call(hass, "volume_mute", tv, is_volume_muted=True)
    assert fake_bridge.commands[-1] == {"command": "mute"}
    await call(hass, "volume_mute", tv, is_volume_muted=False)
    assert fake_bridge.commands[-1] == {"command": "unmute"}
    assert player(hass).attributes["source_list"] == ["Couchside", "Stremio TV", "VacuumTube"]
    await call(hass, "select_source", tv, source="VacuumTube")
    assert fake_bridge.commands[-1] == {"command": "focus", "app": "vacuumtube"}
    with pytest.raises(HomeAssistantError, match="Unknown or uninstalled source"):
        await call(hass, "select_source", tv, source="Flimmer")
    with pytest.raises(HomeAssistantError, match="Select sources on the main Bigscreen player"):
        await entity.async_select_source("Couchside")


ALL_TYPES = {
    "stremio": ["stremio_movie", "stremio_episode"],
    "flimmer": ["flimmer_channel"],
    "vacuumtube": ["youtube_video"],
    "couchside": ["couchside_album", "couchside_now_playing"],
}
EPISODE = {"series_id": "tt2", "video_id": "tt2:1:1"}


def opened(app_id, content_type, content_id, **extra):
    return {"command": "open", "app": app_id, "content_type": content_type, "content_id": content_id, **extra}


@pytest.mark.parametrize(
    ("media_type", "media_id", "extra", "sent"),
    [
        ("bigscreen_uri", "stremio:///d/tt1", None, {"command": "open_uri", "uri": "stremio:///d/tt1"}),
        ("app", "flimmer", None, {"command": "focus", "app": "flimmer"}),
        ("youtube_video", "M7lc1UVf-VE", None, opened("vacuumtube", "video", "M7lc1UVf-VE")),
        ("flimmer_channel", "arte", None, opened("flimmer", "channel", "arte")),
        ("stremio_movie", "tt1", {"resume": True}, opened("stremio", "movie", "tt1", resume=True)),
        ("stremio_episode", json.dumps(EPISODE), None, opened("stremio", "episode", EPISODE, resume=False)),
        ("couchside_album", "library://album/1", None, opened("couchside", "album", "library://album/1")),
    ],
)
async def test_play_media_routes(hass, fake_bridge, loaded, media_type, media_id, extra, sent):
    fake_bridge.results.update({"open": {}, "open_uri": {}, "focus": {}})
    await loaded(snapshot(apps=[app(i, content_types=t) for i, t in ALL_TYPES.items()]))
    data = {"media_content_type": media_type, "media_content_id": media_id}
    if extra:
        data["extra"] = extra
    await call(hass, "play_media", entity_id(hass, "media_player", "active"), **data)
    assert fake_bridge.commands[-1] == sent


async def test_play_media_on_an_app_player(hass, fake_bridge, loaded):
    fake_bridge.results.update({"open": {}, "open_uri": {}, "focus": {}})
    await loaded(snapshot(apps=[app(i, content_types=t) for i, t in ALL_TYPES.items()]))
    stremio = entity_id(hass, "media_player", "stremio")
    await call(
        hass, "play_media", stremio, media_content_type="bigscreen_uri", media_content_id="stremio:///x"
    )
    assert fake_bridge.commands[-1] == {"command": "open_uri", "uri": "stremio:///x", "app": "stremio"}
    await call(hass, "play_media", stremio, media_content_type="app", media_content_id="stremio")
    assert fake_bridge.commands[-1] == {"command": "focus", "app": "stremio"}


@pytest.mark.parametrize(
    ("media_type", "media_id", "message"),
    [
        ("app", "nothing", "Unknown or uninstalled app"),
        ("youtube_playlist", "PL1", "VacuumTube does not advertise"),
        ("stremio_series", "tt1", "Stremio does not advertise"),
        ("stremio_episode", "not json", "Episode ID must be JSON"),
        ("couchside_artist", "a", "Couchside does not advertise"),
        ("weird", "x", "Unsupported media content type"),
    ],
)
async def test_play_media_refusals(hass, fake_bridge, loaded, media_type, media_id, message):
    await loaded(snapshot(apps=[app(i, content_types=t) for i, t in ALL_TYPES.items()]))
    sent = len(fake_bridge.commands)
    with pytest.raises(HomeAssistantError, match=message):
        await call(
            hass,
            "play_media",
            entity_id(hass, "media_player", "active"),
            media_content_type=media_type,
            media_content_id=media_id,
        )
    assert len(fake_bridge.commands) == sent


async def test_play_media_refusals_without_flimmer_channels(hass, fake_bridge, loaded):
    await loaded(snapshot())
    with pytest.raises(HomeAssistantError, match="Flimmer does not advertise channel control"):
        await call(
            hass,
            "play_media",
            entity_id(hass, "media_player", "active"),
            media_content_type="flimmer_channel",
            media_content_id="arte",
        )


async def test_couchside_music_plays_through_music_assistant(hass, fake_bridge, loaded):
    fake_bridge.results["open"] = {}
    music = music_assistant(hass)
    hass.states.async_set(music, "idle", {"supported_features": 0})
    couchside = app("couchside", content_types=ALL_TYPES["couchside"], ma_player_id="local-ma-player")
    entry = await loaded(snapshot(apps=[couchside]))
    calls = recorder(hass, ["play_media"])
    tv = entity_id(hass, "media_player", "active")
    entity = next(e for e in platform_entities(hass) if e.entity_id == tv)
    await entity.async_play_media("couchside_album", "library://album/1")
    assert calls == [
        (
            "play_media",
            {"entity_id": music, "media_content_id": "library://album/1", "media_content_type": "music"},
        )
    ]
    assert fake_bridge.commands[-1] == {
        "command": "open",
        "app": "couchside",
        "content_type": "now_playing",
        "content_id": "",
    }

    sent = len(fake_bridge.commands)
    couchside["content_types"] = ["couchside_album"]
    await push(hass, fake_bridge, entry, apps=[couchside])
    await entity.async_play_media("couchside_album", "library://album/2")
    assert len(calls) == 2
    assert len(fake_bridge.commands) == sent  # no now-playing view to open on this Couchside


async def test_browse_media(hass, fake_bridge, loaded):
    def browse(request):
        if "app" not in request:
            return {
                "items": [{"id": "flimmer", "title": "Flimmer"}, {"id": "vacuumtube", "title": "VacuumTube"}]
            }
        if request["app"] == "flimmer":
            return {"items": [{"id": "arte", "name": "ARTE"}], "next_offset": 50}
        return {
            "items": [
                {"path": "movies", "name": "Movies"},
                {"id": "tt1", "name": "Film", "media_content_type": "stremio_movie"},
            ]
        }

    fake_bridge.results["browse"] = browse
    entry = await loaded(snapshot(apps=apps(stremio={"browse": True})))
    entities = {e.entity_id: e for e in platform_entities(hass)}
    tv = entities[entity_id(hass, "media_player", "active")]
    stremio = entities[entity_id(hass, "media_player", "stremio")]
    flimmer = entities[entity_id(hass, "media_player", "flimmer")]

    root = await tv.async_browse_media()
    assert [(c.media_content_id, c.can_expand) for c in root.children] == [
        ("flimmer", True),
        ("vacuumtube", False),
    ]
    assert fake_bridge.commands[-1] == {"command": "browse"}

    channels = await tv.async_browse_media("flimmer_channels", "flimmer")
    assert fake_bridge.commands[-1] == {"command": "browse", "app": "flimmer", "offset": 0, "limit": 50}
    assert channels.title == "Flimmer channels"
    assert [(c.title, c.media_content_type, c.media_class) for c in channels.children] == [
        ("ARTE", "flimmer_channel", "channel"),
        ("More channels", "flimmer_channels", "directory"),
    ]
    assert channels.children[1].media_content_id == "flimmer:50"

    library = await stremio.async_browse_media()  # an app player opens its own library
    assert fake_bridge.commands[-1] == {"command": "browse", "app": "stremio", "offset": 0, "limit": 50}
    assert library.title == "Stremio TV library"
    assert [(c.media_content_id, c.media_class) for c in library.children] == [
        ("stremio/movies", "directory"),
        ("tt1", "movie"),
    ]
    await tv.async_browse_media("stremio_library", "stremio/movies:50")
    assert fake_bridge.commands[-1] == {
        "command": "browse",
        "app": "stremio",
        "offset": 50,
        "limit": 50,
        "path": "movies",
    }
    assert (await flimmer.async_browse_media()).title == "Flimmer channels"

    with pytest.raises(HomeAssistantError, match="Unsupported media catalogue"):
        await tv.async_browse_media("app", "vacuumtube")
    with pytest.raises(HomeAssistantError, match="Unsupported catalogue for this app player"):
        await stremio.async_browse_media("flimmer_channels", "flimmer")

    fake_bridge.results["browse"] = lambda _: {"items": [], "loading": True}
    with pytest.raises(HomeAssistantError, match="loading"):
        await tv.async_browse_media("flimmer_channels", "flimmer")
    await push(hass, fake_bridge, entry)
