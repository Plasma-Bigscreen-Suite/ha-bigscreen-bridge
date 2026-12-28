"""The example scripts as a conversation agent meets them: tools of the Assist API with results."""

import asyncio
import copy
import functools
import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context, SupportsResponse
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.bigscreen_bridge.const import DOMAIN

from ..fake_bridge import Failure
from ..snapshots import INTERRUPTION, LIGHTS, app, cards_state, dune, library, playing
from . import entity_id, push, setup, unload
from .test_camera_picker import cameras  # noqa: F401  (a fixture)

FILE = Path(__file__).parents[2] / "examples" / "scripts.yaml"
SCRIPTS = yaml.safe_load(FILE.read_text())
OWN = {
    "camera.replace_me_1": "camera.front_door",
    "camera.replace_me_2": "camera.garden",
    "climate.replace_me_1": "climate.upstairs",
    "climate.replace_me_2": "climate.downstairs",
}


async def assist_api(hass, user, *exposed):
    """The Assist API as the default agent gets it, with these scripts of the example file exposed."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "llm", {})
    filled = FILE.read_text()
    for part, own in OWN.items():  # the parts that are the owner's to fill in
        assert part in filled
        filled = filled.replace(part, own)
    assert await async_setup_component(hass, "script", {"script": yaml.safe_load(filled)})
    await hass.async_block_till_done()
    for name in SCRIPTS:
        async_expose_entity(hass, "conversation", f"script.{name}", name in exposed)
    context = llm.LLMContext(
        platform="test",
        context=Context(user_id=user.id),
        language="en",
        assistant="conversation",
        device_id=None,
    )
    return await llm.async_get_api(hass, llm.LLM_API_ASSIST, context)


async def call(api, script, **arguments):
    """What the agent gets back from the tool of `script`."""
    found = await api.async_call_tool(llm.ToolInput(tool_name=f"script__{script}", tool_args=arguments))
    return found.data["result"]


@pytest.fixture
async def tv(hass, fake_bridge, entry):
    """A television playing Dune in Stremio, which does what it is told."""
    fake_bridge.state = {**playing(dune()), "lights": copy.deepcopy(LIGHTS)}

    def does(change):
        async def answer(request):
            change(fake_bridge.state, request)
            await fake_bridge.push()
            return {}

        return answer

    def media(snapshot, state):
        snapshot["apps"][0]["media"]["state"] = snapshot["now_playing"]["state"] = state

    fake_bridge.results.update(
        {
            "set_volume": does(lambda s, r: s["audio"].update(volume=r["volume_level"])),
            "mute": does(lambda s, r: s["audio"].update(muted=True)),
            "unmute": does(lambda s, r: s["audio"].update(muted=False)),
            "screen_on": does(lambda s, r: s["power"]["display"].update(display_on=True)),
            "screen_off": does(lambda s, r: s["power"]["display"].update(display_on=False)),
            "play": does(lambda s, r: media(s, "playing")),
            "pause": does(lambda s, r: media(s, "paused")),
            "stop": does(lambda s, r: media(s, "idle")),
            "seek": {},
            "ledfx_light": {},
            "hyperhdr_light": {},
            "focus": {"focused": True},
        }
    )
    await setup(hass, entry)
    fake_bridge.commands.clear()
    yield entry
    await unload(hass, entry)


async def test_exposed_script_returns_the_bridge_result_to_the_tool_caller(hass, hass_admin_user, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_context")
    tool = next(t for t in api.tools if t.name == "script__couchloom_tv_context")
    # Home Assistant adds the entity's aliases, by default its name, to the script's description.
    assert tool.description.startswith(SCRIPTS["couchloom_tv_context"]["description"])
    assert {str(key) for key in tool.parameters.schema} == {"area"}
    found = await call(api, "couchloom_tv_context")
    assert found["now_playing"]["title"] == "Dune"


async def test_unexposed_script_and_raw_actions_are_not_tools(hass, hass_admin_user, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_context")
    names = {tool.name for tool in api.tools}
    assert not any(DOMAIN in name for name in names)
    assert {name for name in names if name.startswith("script__")} == {"script__couchloom_tv_context"}


@pytest.mark.parametrize("name", SCRIPTS)
async def test_every_shipped_script_is_a_tool_with_description_and_typed_fields(
    hass, hass_admin_user, tv, name
):
    api = await assist_api(hass, hass_admin_user, name)
    tool = next(t for t in api.tools if t.name == f"script__{name}")
    description = SCRIPTS[name]["description"]
    assert tool.description.startswith(description)
    assert 20 <= len(description) <= 300
    fields = SCRIPTS[name]["fields"]
    assert {str(key) for key in tool.parameters.schema} == set(fields)
    assert "area" in fields
    for field in fields.values():
        assert field["selector"] and field["description"]


def recorder(hass):
    """A stub over `get_context` that records how it is called."""
    calls = []

    async def handle(service_call):
        calls.append(service_call)
        return {"status": "ok"}

    hass.services.async_register(DOMAIN, "get_context", handle, supports_response=SupportsResponse.OPTIONAL)
    return calls


async def test_script_passes_the_calling_user_to_the_action(hass, hass_admin_user, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_context")
    calls = recorder(hass)
    await call(api, "couchloom_tv_context")
    assert [c.context.user_id for c in calls] == [hass_admin_user.id]
    assert dict(calls[0].data) == {}


async def test_area_name_reaches_the_action_as_an_area_id(hass, hass_admin_user, tv):
    area = ar.async_get(hass).async_create("Living room")
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_context")
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, tv.entry_id):
        registry.async_update_device(device.id, area_id=area.id)
    assert (await call(api, "couchloom_tv_context", area="living room"))["tv"] == "Living room TV"
    calls = recorder(hass)
    await call(api, "couchloom_tv_context", area="Living room")
    assert dict(calls[0].data) == {"area_id": area.id}


async def test_pause_script_captures_metadata_before_pausing(hass, hass_admin_user, fake_bridge, tv):
    async def pause(request):
        fake_bridge.state["apps"][0]["media"] = {}
        await fake_bridge.push(now_playing=None)
        return {}

    fake_bridge.results["pause"] = pause
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_pause")
    found = await call(api, "couchloom_tv_pause")
    assert found["status"] == "paused"
    assert found["was_playing"]["title"] == "Dune"
    assert found["was_playing"]["imdb_id"] == "tt1160419"
    assert [c["command"] for c in fake_bridge.commands if c["command"] in ("play", "pause")] == ["pause"]
    # Nothing is on now: asking again sends nothing.
    assert (await call(api, "couchloom_tv_pause"))["status"] == "nothing_playing"
    assert [c["command"] for c in fake_bridge.commands if c["command"] in ("play", "pause")] == ["pause"]


async def show(entry, fake_bridge, state, *interruptions):
    """What is on is in this state, and these interruptions hold it."""
    fake_bridge.state["apps"][0]["media"]["state"] = fake_bridge.state["now_playing"]["state"] = state
    fake_bridge.state.update(features=["interruption_list"], interruptions=list(interruptions))
    await entry.runtime_data.async_refresh()
    fake_bridge.commands.clear()


def sent(fake_bridge):
    """Every command the television got, without the reads."""
    return [c for c in fake_bridge.commands if c["command"] not in ("get_state", "diagnostics")]


@pytest.mark.parametrize("held", [[INTERRUPTION], []], ids=["interruption", "viewer"])
@pytest.mark.parametrize("state", ["playing", "buffering", "paused"])
async def test_pause_is_sent_whatever_paused_the_film_before(
    hass, hass_admin_user, fake_bridge, tv, state, held
):
    """The voice turn has paused the film before the agent asks. Only a pause of its own makes the
    bridge leave the film paused after the answer; one more does nothing to a film the viewer paused."""
    await show(tv, fake_bridge, state, *held)
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_pause", "couchloom_tv_context")
    context = await call(api, "couchloom_tv_context")
    assert [row["owner"] for row in context["audio"]["interruptions"]] == [row["owner"] for row in held]
    # The whole result, as the agent receives it from the tool.
    assert await call(api, "couchloom_tv_pause") == {
        "status": "paused",
        "tv": "Living room TV",
        "was_playing": context["now_playing"],
    }
    assert (context["now_playing"]["title"], context["now_playing"]["state"]) == ("Dune", state)
    assert sent(fake_bridge) == [{"command": "pause", "app": "stremio"}]


async def test_a_loaded_title_that_is_idle_is_nothing_to_pause(hass, hass_admin_user, fake_bridge, tv):
    await show(tv, fake_bridge, "idle", INTERRUPTION)
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_pause")
    found = await call(api, "couchloom_tv_pause")
    assert (found["status"], found["was_playing"]["state"]) == ("nothing_playing", "idle")
    assert sent(fake_bridge) == []


@pytest.mark.parametrize(
    ("script", "arguments", "status"),
    [("couchloom_tv_pause", {}, "paused"), ("couchloom_tv_playback", {"command": "pause"}, "ok")],
)
@pytest.mark.parametrize("app_id", ["vacuumtube", "flimmer"])
async def test_a_pause_reaches_an_application_that_offers_none_while_paused(
    hass, hass_admin_user, fake_bridge, tv, script, arguments, status, app_id
):
    """VacuumTube and Flimmer offer `pause` only while they play and refuse it otherwise. The bridge
    has already noted the viewer's pause by then."""
    video = dune()["media"] | {"state": "paused"}
    loaded = {"running": True, "control_available": True, "capabilities": ["focus", "play", "stop"]}
    shown = playing(app(app_id, **loaded, media=video))
    fake_bridge.state.update(shown, features=["interruption_list"], interruptions=[INTERRUPTION])
    fake_bridge.results["pause"] = Failure("unsupported")
    await tv.runtime_data.async_refresh()
    fake_bridge.commands.clear()
    api = await assist_api(hass, hass_admin_user, script)
    assert (await call(api, script, **arguments))["status"] == status
    assert sent(fake_bridge) == [{"command": "pause", "app": app_id}]


def without_pause(app_id, state, **entry):
    """A television whose player cannot be told to pause what is on."""
    shown = app(app_id, running=True, capabilities=["focus"], **entry)
    if not entry:  # only seen as a player of the desktop: the application itself says nothing
        return playing(shown, state=state, title="Mine", source="mpris")
    return playing(shown, title="Mine")


def buffering(app_id):
    media = {"state": "buffering", "title": "Mine"}
    shown = without_pause(app_id, "buffering", control_available=True, media=media)
    shown["apps"][0]["capabilities"].append("stop")
    return shown


@pytest.mark.parametrize("script", ["couchloom_tv_pause", "couchloom_tv_playback"])
@pytest.mark.parametrize(
    ("shown", "status", "state"),
    [
        # Already paused, and nothing here can pause it again.
        (without_pause("couchside", "paused"), "nothing_playing", "paused"),
        (without_pause("couchside", "playing"), "error", "playing"),
        # May be held by an interruption and play on: that has to be said.
        (without_pause("vacuumtube", "paused"), "error", "paused"),
        (buffering("vacuumtube"), "error", "buffering"),
        (buffering("flimmer"), "error", "buffering"),
    ],
    ids=[
        "music paused, no Music Assistant player",
        "music playing, no Music Assistant player",
        "VacuumTube paused, seen only through MPRIS",
        "VacuumTube buffering",
        "Flimmer buffering",
    ],
)
async def test_a_player_that_cannot_pause_is_an_answer_with_what_is_on(
    hass, hass_admin_user, fake_bridge, tv, script, shown, status, state
):
    fake_bridge.state.update(copy.deepcopy(shown))
    await tv.runtime_data.async_refresh()
    fake_bridge.commands.clear()
    api = await assist_api(hass, hass_admin_user, script, "couchloom_tv_context")
    context = await call(api, "couchloom_tv_context")
    assert (context["now_playing"]["title"], context["now_playing"]["state"]) == ("Mine", state)
    found = await call(api, script, **ARGUMENTS[script])
    more = {"code": "pause_unsupported"} if status == "error" else {}
    if script == "couchloom_tv_playback":
        more["state"] = state  # as in every other answer of this script
    assert found == {"status": status, **more, "tv": "Living room TV", "was_playing": context["now_playing"]}
    assert sent(fake_bridge) == []


@pytest.mark.parametrize("script", ["couchloom_tv_pause", "couchloom_tv_playback"])
async def test_pause_with_nothing_on_is_an_answer(hass, hass_admin_user, fake_bridge, tv, script):
    fake_bridge.state.update(playing(app("stremio", running=True)), now_playing=None)
    await tv.runtime_data.async_refresh()
    fake_bridge.commands.clear()
    api = await assist_api(hass, hass_admin_user, script)
    found = await call(api, script, **ARGUMENTS[script])
    more = {"state": "idle"} if script == "couchloom_tv_playback" else {}
    assert found == {"status": "nothing_playing", "tv": "Living room TV", "was_playing": None, **more}
    assert sent(fake_bridge) == []


@pytest.mark.parametrize(
    ("command", "capability"), [("play", "play"), ("stop", "stop"), ("next", None), ("previous", None)]
)
async def test_playback_answers_when_the_player_lacks_the_command(
    hass, hass_admin_user, fake_bridge, tv, command, capability
):
    offered = [c for c in ("play", "pause", "stop") if c != capability]
    fake_bridge.state["apps"][0]["capabilities"] = offered
    await show(tv, fake_bridge, "paused")
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_playback", "couchloom_tv_context")
    context = await call(api, "couchloom_tv_context")
    found = await call(api, "couchloom_tv_playback", command=command)
    assert found == {
        "status": "error",
        "code": f"{command}_unsupported",
        "tv": "Living room TV",
        "was_playing": context["now_playing"],
        "state": "paused",
    }
    await push(hass, fake_bridge, tv, **{**playing(app("stremio", running=True)), "now_playing": None})
    found = await call(api, "couchloom_tv_playback", command=command)
    assert (found["status"], found["state"]) == ("nothing_playing", "idle")
    assert sent(fake_bridge) == []


@pytest.mark.parametrize("command", ["resume", "", None, ["play"]])
async def test_a_playback_command_that_is_none_sends_nothing(hass, hass_admin_user, fake_bridge, tv, command):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_playback")
    found = await call(api, "couchloom_tv_playback", command=command)
    assert (found["status"], found["code"]) == ("error", "invalid_command")
    assert sent(fake_bridge) == []


async def test_a_title_that_cannot_be_moved_in_is_an_answer(hass, hass_admin_user, fake_bridge, tv):
    fake_bridge.state["apps"][0]["capabilities"] = ["play", "pause", "stop"]
    await show(tv, fake_bridge, "playing")
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_seek")
    found = await call(api, "couchloom_tv_seek", position=90)
    assert found == {"status": "error", "code": "seek_unsupported", "tv": "Living room TV"}
    assert sent(fake_bridge) == []


@pytest.mark.parametrize("move", [{"position": 90}, {"offset": 30}])
async def test_with_nothing_on_there_is_nothing_to_move_in(hass, hass_admin_user, fake_bridge, tv, move):
    await push(hass, fake_bridge, tv, **{**playing(app("stremio", running=True)), "now_playing": None})
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_seek")
    found = await call(api, "couchloom_tv_seek", **move)
    assert found == {
        "status": "nothing_playing",
        "tv": "Living room TV",
        "was_playing": None,
        "state": "idle",
    }
    assert sent(fake_bridge) == []


async def test_play_for_what_already_plays_is_done(hass, hass_admin_user, fake_bridge, tv):
    """Flimmer offers `play` only while it is paused."""
    fake_bridge.state["apps"][0]["capabilities"] = ["pause", "stop"]
    await show(tv, fake_bridge, "playing")
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_playback")
    found = await call(api, "couchloom_tv_playback", command="play")
    assert (found["status"], found["state"], found["was_playing"]["state"]) == ("ok", "playing", "playing")
    assert "code" not in found and sent(fake_bridge) == []


async def until_answered(hass, asking):
    """The answer of a tool that waits for the television, with the pauses between its reads skipped."""
    for _ in range(300):
        if asking.done():
            return await asking
        await asyncio.sleep(0.01)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    raise AssertionError("the tool did not answer")


async def display_off(entry, fake_bridge):
    """The display goes off while the film plays on."""
    fake_bridge.state["power"]["display"]["display_on"] = False
    await entry.runtime_data.async_refresh()


async def test_pause_with_the_display_off_is_paused_only_when_read_back(
    hass, hass_admin_user, fake_bridge, tv
):
    """The player entity is `off` with the display, whatever plays: that is no evidence."""
    await display_off(tv, fake_bridge)
    assert hass.states.get(entity_id(hass, "media_player", "active")).state == "off"
    does_pause, fake_bridge.results["pause"] = fake_bridge.results["pause"], {}  # says yes, plays on
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_pause")
    asking = hass.async_create_task(call(api, "couchloom_tv_pause"))
    found = await until_answered(hass, asking)
    assert (found["status"], found["was_playing"]["title"]) == ("requested", "Dune")
    assert [c["command"] for c in fake_bridge.commands].count("pause") == 1
    fake_bridge.results["pause"] = does_pause
    assert (await call(api, "couchloom_tv_pause"))["status"] == "paused"


async def test_a_pause_that_shows_later_is_still_read_back(hass, hass_admin_user, fake_bridge, tv):
    does_pause, fake_bridge.results["pause"] = fake_bridge.results["pause"], {}
    await display_off(tv, fake_bridge)
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_pause")
    asking = hass.async_create_task(call(api, "couchloom_tv_pause"))
    await asyncio.sleep(0.1)
    assert not asking.done()
    await does_pause({})
    assert (await until_answered(hass, asking))["status"] == "paused"


@pytest.mark.parametrize("command", ["pause", "stop"])
async def test_playback_with_the_display_off_needs_evidence(hass, hass_admin_user, fake_bridge, tv, command):
    await display_off(tv, fake_bridge)
    does, fake_bridge.results[command] = fake_bridge.results[command], {}
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_playback")
    asking = hass.async_create_task(call(api, "couchloom_tv_playback", command=command))
    found = await until_answered(hass, asking)
    assert (found["status"], found["state"]) == ("requested", "playing")
    fake_bridge.results[command] = does
    assert (await call(api, "couchloom_tv_playback", command=command))["status"] == "ok"


@pytest.mark.parametrize(
    ("script", "arguments"), [("couchloom_tv_pause", {}), ("couchloom_tv_playback", {"command": "pause"})]
)
async def test_a_television_lost_after_the_request_is_not_called_paused(
    hass, hass_admin_user, fake_bridge, tv, script, arguments
):
    async def pause(request):
        asyncio.get_running_loop().call_later(0.05, lambda: hass.async_create_task(fake_bridge.stop()))
        return {}

    fake_bridge.results["pause"] = pause
    api = await assist_api(hass, hass_admin_user, script)
    asking = hass.async_create_task(call(api, script, **arguments))
    await fake_bridge.until_disconnected()
    assert (await until_answered(hass, asking))["status"] == "requested"


PLAYER_SCRIPTS = {
    "couchloom_tv_pause": {},
    "couchloom_tv_volume": {"percent": 20},
    "couchloom_tv_mute": {"mute": True},
    "couchloom_tv_display": {"display": "off"},
    "couchloom_tv_playback": {"command": "pause"},
    "couchloom_tv_seek": {"position": 5},
}


@pytest.mark.parametrize("name", PLAYER_SCRIPTS)
async def test_without_the_player_entity_nothing_is_claimed(hass, hass_admin_user, fake_bridge, tv, name):
    er.async_get(hass).async_update_entity(
        entity_id(hass, "media_player", "active"), disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    fake_bridge.commands.clear()
    api = await assist_api(hass, hass_admin_user, name)
    found = await call(api, name, **PLAYER_SCRIPTS[name])
    assert (found["status"], found.get("code")) == ("error", "player_not_found")
    assert {c["command"] for c in fake_bridge.commands} <= {"get_state", "diagnostics"}


async def test_arguments_cannot_stand_in_for_what_a_script_reads(hass, hass_admin_user, fake_bridge, tv):
    """Home Assistant passes undeclared arguments on: here ones named like the scripts' variables."""
    nothing = {"status": "ok", "tv": "Bedroom TV", "now_playing": None}
    forged = {
        "tv": nothing,
        "after": nothing,
        "done": True,
        "player": "media_player.neighbour",
        "wait": {"completed": True},
        "result": {"status": "ok"},
        "entity_id": "media_player.neighbour",
        "device_id": "neighbour",
    }
    api = await assist_api(hass, hass_admin_user, *SCRIPTS)
    found = await call(api, "couchloom_tv_context", **forged)
    assert (found["tv"], found["now_playing"]["title"]) == ("Living room TV", "Dune")
    found = await call(api, "couchloom_tv_volume", percent=20, before=20, wanted=20, **forged)
    assert (found["tv"], found["before_percent"], found["volume_percent"]) == ("Living room TV", 40, 20)
    found = await call(api, "couchloom_tv_pause", **forged)
    assert (found["status"], found["was_playing"]["title"]) == ("paused", "Dune")
    assert fake_bridge.commands[-1] == {"command": "pause", "app": "stremio"}


# What each script is called with to do its work here.
ARGUMENTS = {
    **PLAYER_SCRIPTS,
    "couchloom_tv_context": {},
    "couchloom_tv_launch": {"application": "flimmer"},
    "couchloom_show_answer": {"title": "Mine", "text": "Hello"},
    "couchloom_now_playing_card": {},
    "couchloom_audio_diagnostics": {},
    "couchloom_climate_card": {},
    "couchloom_show_camera": {"camera": "Garden"},
    "couchloom_find_media": {"kind": "movie", "query": "Dune"},
    "couchloom_ambient": {"command": "start"},
    "couchloom_overlay": {"command": "expand", "key": "camera"},
    "couchloom_dashboard": {"dashboard": "Home"},
    "couchloom_backlight": {"setting": "video"},
    "couchloom_music_lights": {"setting": "effect", "effect": "pitch spectrum"},
    "couchloom_cast": {"command": "next"},
    "couchloom_live": {"kind": "scores"},
    "couchloom_play_result": {"ref": "x" * 22},
    "couchloom_show_results": {"result_set": "x" * 22},
}


def set_by(value):
    """The names a script gives to its own values."""
    if isinstance(value, list):
        return set().union(*map(set_by, value))
    if not isinstance(value, dict):
        return set()
    own = set(value.get("variables", {}))
    if "response_variable" in value:
        own.add(value["response_variable"])
    return own.union(*map(set_by, value.values()))


@pytest.mark.parametrize("name", SCRIPTS)
async def test_forged_arguments_change_nothing(
    hass,
    hass_admin_user,
    fake_bridge,
    cameras,  # noqa: F811
    tv,
    name,
):
    """Arguments named like the script's own values, and its undeclared ones, leave it as it was."""
    cards_state(fake_bridge.state)
    before = copy.deepcopy(fake_bridge.state)
    fake_bridge.results["browse"] = library(("Dune", "tt1160419", "movie"))
    api = await assist_api(hass, hass_admin_user, name)
    seen = []
    junk = {"status": "ok", "tv": "Bedroom TV", "completed": True, "Garden": "camera.neighbour"}
    own = set_by(SCRIPTS[name]["sequence"]) | {"entity_id", "device_id", "target", "url", "wait"}
    forged = {key: junk for key in own - set(SCRIPTS[name]["fields"])}
    for more in ({}, forged):
        fake_bridge.state = copy.deepcopy(before)
        await tv.runtime_data.async_refresh()
        fake_bridge.commands.clear()
        found = await call(api, name, **ARGUMENTS[name], **more)
        said = json.dumps([found, fake_bridge.commands], default=str)
        assert "neighbour" not in said and "Bedroom" not in said
        # What differs from one call to the next in any case: references, signed addresses, times.
        seen.append(re.sub(r"[A-Za-z0-9_.-]{22,}|[0-9]+[.][0-9]+", "*", said))
    assert seen[0] == seen[1]


async def test_the_next_track_is_only_requested_whatever_the_caller_says(hass, hass_admin_user, tv):
    calls = []

    async def record(service_call):
        calls.append(service_call)

    hass.services.async_register("media_player", "media_next_track", record)
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_playback")
    # A player that has a next track, as Couchside's does with Music Assistant.
    shown = hass.states.get(entity_id(hass, "media_player", "active"))
    more = {"supported_features": shown.attributes["supported_features"] | 32}
    hass.states.async_set(shown.entity_id, shown.state, {**shown.attributes, **more})
    found = await call(api, "couchloom_tv_playback", command="next", wait={"completed": True}, done=True)
    assert (found["status"], found["state"], len(calls)) == ("requested", "playing", 1)


async def test_two_calls_at_once_both_get_a_real_answer(
    hass, hass_admin_user, fake_bridge, setup_entry, second_bridge, second_entry
):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_pause", "couchloom_tv_context")
    areas, registry = ar.async_get(hass), dr.async_get(hass)

    def slow(bridge):
        async def pause(request):
            await asyncio.sleep(0.05)  # long enough for the other call to find the script running
            for media in (bridge.state["apps"][0]["media"], bridge.state["now_playing"]):
                media["state"] = "paused"
            await bridge.push()
            return {}

        return pause

    for entry, bridge, room in (
        (setup_entry, fake_bridge, "Living room"),
        (second_entry, second_bridge, "Bedroom"),
    ):
        area = areas.async_create(room)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            registry.async_update_device(device.id, area_id=area.id)
        shown = playing(dune())
        await push(hass, bridge, entry, **{key: shown[key] for key in ("apps", "now_playing", "active_app")})
        bridge.results["pause"] = slow(bridge)
    for script in ("couchloom_tv_context", "couchloom_tv_pause"):
        found = await asyncio.gather(*(call(api, script, area=room) for room in ("Living room", "Bedroom")))
        assert [answer.get("tv") for answer in found] == ["Living room TV", "Bedroom TV"]
    assert [answer["status"] for answer in found] == ["paused", "paused"]
    # The same tool, twice, for the same television.
    found = await asyncio.gather(*(call(api, "couchloom_tv_pause", area="Bedroom") for _ in range(2)))
    assert [answer.get("status") for answer in found] == ["paused"] * 2


async def test_general_question_tools_do_nothing_on_the_tv(hass, hass_admin_user, fake_bridge, tv):
    api = await assist_api(hass, hass_admin_user, *SCRIPTS)
    await call(api, "couchloom_tv_context")
    assert {c["command"] for c in fake_bridge.commands} <= {"get_state", "diagnostics"}


async def test_launch_opens_the_application(hass, hass_admin_user, fake_bridge, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_launch")
    found = await call(api, "couchloom_tv_launch", application="flimmer")
    assert found == {"status": "requested", "code": None, "tv": "Living room TV"}
    assert fake_bridge.commands[-1] == {"command": "focus", "app": "flimmer"}


@pytest.mark.parametrize(
    ("arguments", "percent", "sent"),
    [
        ({"percent": 25}, 25, [0.25]),
        ({"change": "up"}, 45, [0.45]),
        ({"change": "down"}, 35, [0.35]),
        ({}, 40, []),
    ],
)
async def test_volume_is_percent_and_answers_the_value_read_back(
    hass, hass_admin_user, fake_bridge, tv, arguments, percent, sent
):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_volume")
    assert await call(api, "couchloom_tv_volume", **arguments) == {
        "status": "ok",
        "tv": "Living room TV",
        "before_percent": 40,
        "volume_percent": percent,
    }
    assert [c["volume_level"] for c in fake_bridge.commands if c["command"] == "set_volume"] == sent


@pytest.mark.parametrize("change", ["louder", "", "UP", 5, None, ["up"]])
async def test_a_change_that_is_neither_up_nor_down_sends_nothing(
    hass, hass_admin_user, fake_bridge, tv, change
):
    await assist_api(hass, hass_admin_user, "couchloom_tv_volume")
    found = await hass.services.async_call(
        "script", "couchloom_tv_volume", {"change": change}, blocking=True, return_response=True
    )
    assert (found["status"], found["code"]) == ("error", "invalid_change")
    assert [c for c in fake_bridge.commands if c["command"] == "set_volume"] == []


async def test_volume_the_tv_does_not_report_is_not_guessed(hass, hass_admin_user, fake_bridge, tv):
    fake_bridge.state["audio"] = {"available": False, "capabilities": []}
    await tv.runtime_data.async_refresh()
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_volume")
    assert (await call(api, "couchloom_tv_volume", change="up"))["code"] == "no_volume"


@pytest.mark.parametrize("mute", [True, False])
async def test_mute_answers_what_was_read_back(hass, hass_admin_user, fake_bridge, tv, mute):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_mute")
    found = await call(api, "couchloom_tv_mute", mute=mute)
    assert (found["status"], found["muted"]) == ("ok", mute)
    assert fake_bridge.commands[-1]["command"] == ("mute" if mute else "unmute")


@pytest.mark.parametrize("display", ["on", "off"])
async def test_display_turns_the_screen_on_and_off(hass, hass_admin_user, fake_bridge, tv, display):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_display")
    found = await call(api, "couchloom_tv_display", display=display)
    assert (found["status"], found["display"]) == ("ok", display)
    assert fake_bridge.commands[-1]["command"] == f"screen_{display}"
    assert "not power off" in SCRIPTS["couchloom_tv_display"]["description"]


async def test_a_screen_with_nothing_playing_is_on(hass, hass_admin_user, fake_bridge, tv):
    """The player entity's state is about playback: only the bridge says how the display is."""
    await push(hass, fake_bridge, tv, now_playing=None, active_app=None)
    assert hass.states.get(entity_id(hass, "media_player", "active")).state == "off"
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_display")
    assert (await call(api, "couchloom_tv_display", display="on"))["status"] == "ok"
    # A new name for the entities changes nothing: they are found through the device.
    registry = er.async_get(hass)
    for key, domain in (("display", "binary_sensor"), ("active", "media_player")):
        registry.async_update_entity(entity_id(hass, domain, key), new_entity_id=f"{domain}.renamed")
    await hass.async_block_till_done()
    found = await call(api, "couchloom_tv_display", display="off")
    assert (found["status"], found["display"]) == ("ok", "off")


@pytest.mark.parametrize("display", ["on", "off"])
async def test_a_screen_that_stays_as_it_was_is_only_requested(
    hass, hass_admin_user, fake_bridge, tv, display
):
    was = "off" if display == "on" else "on"
    fake_bridge.state["power"]["display"]["display_on"] = was == "on"
    await tv.runtime_data.async_refresh()
    fake_bridge.results[f"screen_{display}"] = {}  # says yes, does nothing
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_display")
    asking = hass.async_create_task(call(api, "couchloom_tv_display", display=display))
    found = await until_answered(hass, asking)
    assert (found["status"], found["display"]) == ("requested", was)
    assert [c["command"] for c in fake_bridge.commands].count(f"screen_{display}") == 1


@pytest.mark.parametrize("why", ["unknown", "disabled", "lost"])
@pytest.mark.parametrize("display", ["on", "off"])
async def test_an_unread_screen_is_not_guessed(hass, hass_admin_user, fake_bridge, tv, display, why):
    if why == "disabled":
        er.async_get(hass).async_update_entity(
            entity_id(hass, "binary_sensor", "display"), disabled_by=er.RegistryEntryDisabler.USER
        )
        await hass.async_block_till_done()

    async def answer(request):
        if why == "unknown":
            await fake_bridge.push(power={"display": {}, "capabilities": ["screen_on", "screen_off"]})
        if why == "lost":
            asyncio.get_running_loop().call_later(0.05, lambda: hass.async_create_task(fake_bridge.stop()))
        return {}

    fake_bridge.results[f"screen_{display}"] = answer
    was = "off" if display == "on" else "on"
    fake_bridge.state["power"]["display"]["display_on"] = was == "on"
    await tv.runtime_data.async_refresh()
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_display")
    asking = hass.async_create_task(call(api, "couchloom_tv_display", display=display))
    if why == "lost":
        await fake_bridge.until_disconnected()
    found = await until_answered(hass, asking)
    assert (found["status"], found["display"]) == ("requested", None)


@pytest.mark.parametrize("display", ["toggle", "ON", "", 0, None, ["off"]])
async def test_a_display_value_that_is_neither_on_nor_off_sends_nothing(
    hass, hass_admin_user, fake_bridge, tv, display
):
    """A tool checks its arguments, but a caller of the script itself is not held to its options."""
    await assist_api(hass, hass_admin_user, "couchloom_tv_display")
    before = len(fake_bridge.commands)
    found = await hass.services.async_call(
        "script", "couchloom_tv_display", {"display": display}, blocking=True, return_response=True
    )
    assert (found["status"], found["code"]) == ("error", "invalid_display")
    found = await hass.services.async_call(
        "script", "couchloom_tv_display", {}, blocking=True, return_response=True
    )
    assert found["code"] == "invalid_display"
    assert len(fake_bridge.commands) == before


async def test_a_display_value_without_quotes_still_works(hass, hass_admin_user, fake_bridge, tv):
    await assist_api(hass, hass_admin_user, "couchloom_tv_display")
    for display, name in ((False, "off"), (True, "on")):
        found = await hass.services.async_call(
            "script", "couchloom_tv_display", {"display": display}, blocking=True, return_response=True
        )
        assert (found["status"], found["display"]) == ("ok", name)


@pytest.mark.parametrize("name", PLAYER_SCRIPTS)
async def test_two_tvs_with_one_name_are_not_mixed_up(
    hass, hass_admin_user, fake_bridge, setup_entry, second_bridge, second_entry, name
):
    """The room names one television, but its entities are found by a name that both have."""
    area, registry = ar.async_get(hass).async_create("Bedroom"), dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, second_entry.entry_id):
        registry.async_update_device(device.id, area_id=area.id)
    hass.config_entries.async_update_entry(second_entry, title=setup_entry.title)
    shown = playing(dune())
    keys = ("apps", "now_playing", "active_app")
    await push(hass, second_bridge, second_entry, **{key: shown[key] for key in keys})
    api = await assist_api(hass, hass_admin_user, name)
    before = len(fake_bridge.commands), len(second_bridge.commands)
    found = await call(api, name, area="Bedroom", **PLAYER_SCRIPTS[name])
    assert (found["status"], found["code"]) == ("error", "player_not_found")
    assert (len(fake_bridge.commands), len(second_bridge.commands)) == before


@pytest.mark.parametrize(("command", "state"), [("pause", "paused"), ("play", "playing"), ("stop", "idle")])
async def test_playback_answers_the_state_read_back(hass, hass_admin_user, fake_bridge, tv, command, state):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_playback")
    found = await call(api, "couchloom_tv_playback", command=command)
    assert (found["status"], found["state"]) == ("ok", state)
    assert fake_bridge.commands[-1] == {"command": command, "app": "stremio"}


async def test_seek_to_a_time_and_from_now(hass, hass_admin_user, fake_bridge, tv):
    at = (dt_util.utcnow() - timedelta(seconds=30)).isoformat()
    fake_bridge.state["apps"][0]["media"].update(position=600.0, updated_at=at)
    await tv.runtime_data.async_refresh()
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_seek")
    ask = functools.partial(call, api, "couchloom_tv_seek")
    assert (await ask(position=90))["position"] == 90
    assert fake_bridge.commands[-1] == {"command": "seek", "app": "stremio", "position": 90}
    assert 659 <= (await ask(offset=30))["position"] <= 670
    assert (await ask(offset=-7000))["position"] == 0
    sent = len(fake_bridge.commands)
    assert (await ask())["code"] == "position_unknown"
    assert len(fake_bridge.commands) == sent


@pytest.mark.parametrize("name", [n for n in SCRIPTS if n.startswith("couchloom_tv_")])
async def test_two_tvs_without_a_room_ask_which(
    hass, hass_admin_user, fake_bridge, setup_entry, second_bridge, second_entry, name
):
    api = await assist_api(hass, hass_admin_user, name)
    fields = SCRIPTS[name]["fields"]
    arguments = {"application": "stremio", "mute": True, "display": "off", "command": "stop"}
    before = len(fake_bridge.commands), len(second_bridge.commands)
    found = await call(api, name, **{key: value for key, value in arguments.items() if key in fields})
    assert found["code"] == "tv_required"
    assert found["televisions"] == ["Living room TV", "Bedroom TV"]
    assert (len(fake_bridge.commands), len(second_bridge.commands)) == before
