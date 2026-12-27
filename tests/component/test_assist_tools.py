"""The example scripts as a conversation agent meets them: tools of the Assist API with results."""

import functools
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context, SupportsResponse
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.bigscreen_bridge.const import DOMAIN

from ..snapshots import dune, playing
from . import setup, unload

FILE = Path(__file__).parents[2] / "examples" / "scripts.yaml"
SCRIPTS = yaml.safe_load(FILE.read_text())


async def assist_api(hass, user, *exposed):
    """The Assist API as the default agent gets it, with these scripts of the example file exposed."""
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "llm", {})
    assert await async_setup_component(hass, "script", {"script": yaml.safe_load(FILE.read_text())})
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
    fake_bridge.state = playing(dune())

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
    # Nothing plays now: asking again sends nothing.
    assert (await call(api, "couchloom_tv_pause"))["status"] == "nothing_playing"
    assert [c["command"] for c in fake_bridge.commands if c["command"] in ("play", "pause")] == ["pause"]


async def test_general_question_tools_do_nothing_on_the_tv(hass, hass_admin_user, fake_bridge, tv):
    api = await assist_api(hass, hass_admin_user, *SCRIPTS)
    await call(api, "couchloom_tv_context")
    assert {c["command"] for c in fake_bridge.commands} <= {"get_state", "diagnostics"}


async def test_launch_opens_the_application(hass, hass_admin_user, fake_bridge, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_tv_launch")
    found = await call(api, "couchloom_tv_launch", application="flimmer")
    assert found["televisions"][0]["ok"] is True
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
