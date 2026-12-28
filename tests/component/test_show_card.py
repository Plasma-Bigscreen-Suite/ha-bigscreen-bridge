"""The `show_card` action and the scripts that use it, against the stand-in bridge."""

import json
import logging

import pytest
import voluptuous as vol
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import translation

from custom_components.bigscreen_bridge.cards import LIMIT, card_size, encode
from custom_components.bigscreen_bridge.const import DOMAIN
from custom_components.bigscreen_bridge.references import Target, store

from ..fake_bridge import MAX_MESSAGE, Failure
from ..snapshots import cards_state, dune, minimal_card, playing
from . import setup, unload
from .test_assist_tools import OWN, assist_api, call
from .test_camera_picker import cameras  # noqa: F401  (a fixture)

TEXT = {"layout": "text", "title": "Everest", "items": [{"text": "It is 29,032 feet high."}]}


@pytest.fixture
async def tv(hass, fake_bridge, entry):
    """A television playing Dune whose Glance shows cards."""
    fake_bridge.state = cards_state(playing(dune()))
    fake_bridge.results["glance_show"] = {"overlay_id": "o-1"}
    fake_bridge.results["glance_open"] = {"overlay_id": "o-2"}
    await setup(hass, entry)
    fake_bridge.commands.clear()
    yield entry
    await unload(hass, entry)


async def show(hass, **data):
    return await hass.services.async_call(DOMAIN, "show_card", data, blocking=True, return_response=True)


async def test_text_card_is_sent_as_glance_show(hass, fake_bridge, tv):
    assert await show(hass, card=TEXT) == {
        "status": "shown",
        "code": None,
        "overlay_id": "o-1",
        "items": 1,
        "pages": 1,
    }
    assert fake_bridge.commands == [
        {
            "command": "glance_show",
            "content": {"type": "card", "schema": 1, **TEXT},
            "presentation": "passive",
            "duration": 30,
            "key": "couchloom",
        }
    ]


async def test_small_answer_stays_passive_top_right(hass, fake_bridge, tv):
    """Glance shows a request without a position at its own default, the top right corner."""
    await show(hass, card=TEXT)
    assert fake_bridge.commands[-1]["presentation"] == "passive"
    assert "position" not in fake_bridge.commands[-1]
    await show(hass, card=TEXT, position="center", presentation="fullscreen", duration=5, key="facts")
    sent = fake_bridge.commands[-1]
    assert [sent[key] for key in ("position", "presentation", "duration", "key")] == [
        "center",
        "fullscreen",
        5,
        "facts",
    ]


async def test_a_card_with_references_goes_when_they_expire(hass, fake_bridge, tv):
    card = {**TEXT, "expires": 120, "actions": [{"label": "Play", "ref": "a" * 22}]}
    await show(hass, card=card, duration=0)
    assert fake_bridge.commands[-1]["duration"] == 120
    await show(hass, card=TEXT, duration=0)
    assert fake_bridge.commands[-1]["duration"] == 0


async def test_the_results_card_lives_as_long_as_its_references(hass, fake_bridge, tv, monkeypatch):
    """A person has to read or hear the results before choosing one."""
    now = [1000.0]
    references = store(hass)
    monkeypatch.setattr(references, "_clock", lambda: now[0])
    result_set, _ = references.issue(
        tv.entry_id, None, [Target("stremio", "movie", "tt1160419", "Dune", "movie", {})]
    )
    for passed in (0, 100, 294):
        now[0] = 1000.0 + passed
        left = references.remaining(result_set)
        assert left == 300 - passed
        found = await show(hass, builtin="media_results", result_set=result_set)
        assert found["status"] == "shown"
        sent = fake_bridge.commands[-1]
        assert (sent["duration"], sent["content"]["expires"]) == (left, left)
    # Whoever asks for less gets less.
    now[0] = 1000.0
    await show(hass, builtin="media_results", result_set=result_set, duration=10)
    assert fake_bridge.commands[-1]["duration"] == 10


@pytest.mark.parametrize(
    ("layout", "rows", "pages", "presentation"),
    [("list", 6, 1, "passive"), ("list", 7, 2, "interactive"), ("text", 2, 2, "interactive")],
)
async def test_auto_takes_the_remote_only_for_a_card_with_more_than_one_page(
    hass, fake_bridge, tv, layout, rows, pages, presentation
):
    key = "text" if layout == "text" else "label"
    card = {"layout": layout, "title": "T", "items": [{key: "x"}] * rows}
    assert (await show(hass, card=card, presentation="auto"))["pages"] == pages
    sent = fake_bridge.commands[-1]
    # Reading and turning pages takes longer than a glance.
    assert (sent["presentation"], sent["duration"]) == (presentation, 120 if pages > 1 else 30)
    await show(hass, card=card, presentation="auto", duration=5)
    assert fake_bridge.commands[-1]["duration"] == 5
    await show(hass, card=card)
    sent = fake_bridge.commands[-1]
    assert (sent["presentation"], sent["duration"]) == ("passive", 30)


async def refresh(entry, fake_bridge, change):
    change(fake_bridge.state)
    await entry.runtime_data.async_refresh()
    fake_bridge.commands.clear()


async def test_glance_absent_is_unavailable(hass, fake_bridge, tv):
    await refresh(tv, fake_bridge, lambda state: state.update(components={}))
    found = await show(hass, card=TEXT)
    assert (found["status"], found["code"], found["overlay_id"]) == ("unavailable", "glance_absent", None)
    assert fake_bridge.commands == []


async def test_glance_without_cards_is_unavailable(hass, fake_bridge, tv):
    await refresh(tv, fake_bridge, lambda state: state["components"]["glance"].pop("card_schema"))
    assert (await show(hass, card=TEXT))["code"] == "cards_unsupported"
    assert fake_bridge.commands == []


async def test_bridge_without_cards_feature_is_unavailable(hass, fake_bridge, tv):
    await refresh(tv, fake_bridge, lambda state: state.pop("features"))
    assert (await show(hass, card=TEXT))["code"] == "cards_unsupported"
    assert fake_bridge.commands == []


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (Failure("locked"), "unavailable", "locked"),
        (Failure("unsupported"), "unavailable", "unsupported"),
        (Failure("invalid_request"), "error", "invalid_request"),
    ],
)
async def test_locked_is_reported(hass, fake_bridge, tv, failure, status, code):
    fake_bridge.results["glance_show"] = failure
    found = await show(hass, card=TEXT)
    assert (found["status"], found["code"]) == (status, code)


async def test_card_too_large_is_an_answer(hass, fake_bridge, tv):
    items = [{"label": "\U0001f3ac" * 120, "detail": "\U0001f3ac" * 40}] * 24
    found = await show(hass, card={"layout": "list", "title": "T", "items": items})
    assert (found["status"], found["code"]) == ("error", "card_too_large")
    assert fake_bridge.commands == []


def cyrillic(detail):
    """A list card whose text is legal; `detail`: the characters of each item's second line."""
    items = [{"label": "Ж" * 120, "detail": "я" * detail}] * 24
    return {"layout": "list", "title": "Дюна \U0001f3ac", "items": items}


async def test_a_large_card_is_sent_as_plain_utf8_within_the_bridges_limit(hass, fake_bridge, tv):
    assert (await show(hass, card=cyrillic(100)))["status"] == "shown"
    frame = fake_bridge.frames[-1]
    assert 11000 < len(frame.encode()) < MAX_MESSAGE
    assert "Дюна \U0001f3ac" in frame and "\\u" not in frame
    assert len(json.dumps(json.loads(frame))) > MAX_MESSAGE  # escaped, the bridge would refuse it
    assert fake_bridge.connections == 1


async def test_the_largest_cjk_card_goes_out_in_one_frame(hass, fake_bridge, tv):
    card = {"layout": "text", "title": "沙丘", "items": [{"text": "沙" * 600}] * 6 + [{"text": "丘"}]}
    room = LIMIT - card_size(encode(card))
    card["items"][-1] = {"text": "丘" * (1 + room // 3) + "x" * (room % 3)}
    assert card_size(encode(card)) == LIMIT
    assert (await show(hass, card=card))["status"] == "shown"
    (frame,) = fake_bridge.frames[-1:]
    assert LIMIT < len(frame.encode()) < MAX_MESSAGE
    assert "沙丘" in frame and json.loads(frame)["content"]["items"] == card["items"]
    assert fake_bridge.connections == 1
    card["items"][-1]["text"] += "x"
    assert (await show(hass, card=card))["code"] == "card_too_large"


async def test_a_card_over_the_budget_in_utf8_is_refused_before_sending(hass, fake_bridge, tv):
    found = await show(hass, card=cyrillic(120))
    assert (found["status"], found["code"]) == ("error", "card_too_large")
    assert fake_bridge.commands == []


async def test_markup_and_urls_in_text_stay_text(hass, fake_bridge, tv):
    text = "<script>alert(1)</script> [link](https://example.com) {{ states('lock.door') }}"
    await show(hass, card={**TEXT, "items": [{"text": text}]})
    sent = fake_bridge.commands[-1]
    assert sent["content"]["items"] == [{"text": text}]

    def strings(value):
        if isinstance(value, dict):
            value = list(value.values())
        return [s for v in value for s in strings(v)] if isinstance(value, list) else [value]

    assert not [s for s in strings(sent) if str(s).startswith(("http:", "https:"))]


@pytest.mark.parametrize("key", ["service", "url", "script", "type"])
async def test_generic_fields_are_refused(hass, fake_bridge, tv, key):
    with pytest.raises(vol.Invalid):
        await show(hass, card={**TEXT, key: "homeassistant.restart"})
    with pytest.raises(vol.Invalid):
        await show(hass, card={**TEXT, "items": [{"text": "x", key: "homeassistant.restart"}]})
    assert fake_bridge.commands == []


@pytest.mark.parametrize("data", [{}, {"card": TEXT, "builtin": "now_playing"}, {"builtin": "weather"}])
async def test_exactly_one_card_is_given(hass, tv, data):
    with pytest.raises(vol.Invalid):
        await show(hass, **data)


async def test_card_content_is_not_logged(hass, fake_bridge, tv, caplog):
    caplog.set_level(logging.DEBUG)
    secret = "Doctor at nine"
    await show(hass, card={**TEXT, "title": secret})
    fake_bridge.results["glance_show"] = Failure("invalid_request")
    await show(hass, card={**TEXT, "title": secret})
    with pytest.raises(vol.Invalid):
        await show(hass, card={**TEXT, "title": secret + "\n"})
    # Home Assistant's own core logs every action it runs when debug logging is on; not ours.
    ours = [r.getMessage() for r in caplog.records if r.name != "homeassistant.core"]
    assert not [message for message in ours if secret in message]


async def test_now_playing_card(hass, fake_bridge, tv):
    assert (await show(hass, builtin="now_playing"))["status"] == "shown"
    content = fake_bridge.commands[-1]["content"]
    assert content["items"][0] == {"label": "Title", "value": "Dune"}
    await refresh(tv, fake_bridge, lambda state: state.update(now_playing=None, active_app=None))
    found = await show(hass, builtin="now_playing")
    assert (found["status"], found["code"]) == ("unavailable", "nothing_playing")
    assert fake_bridge.commands == []


async def test_now_playing_card_reads_music_assistant(hass, fake_bridge, tv):
    player = er.async_get(hass).async_get_or_create("media_player", "music_assistant", "ma-1").entity_id
    hass.states.async_set(player, "playing", {"media_title": "Giorgio", "media_artist": "Daft Punk"})

    def music(state):
        state["apps"][1].update(ma_player_id="ma-1")
        state.update(
            active_app="couchside", now_playing={"app": "couchside", "state": "playing", "title": "Older"}
        )

    await refresh(tv, fake_bridge, music)
    await show(hass, builtin="now_playing")
    items = fake_bridge.commands[-1]["content"]["items"]
    assert items[:2] == [{"label": "Title", "value": "Giorgio"}, {"label": "Artist", "value": "Daft Punk"}]


async def test_answer_script_shows_paragraphs_steps_and_lists(hass, hass_admin_user, fake_bridge, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    long = "word " * 150
    found = await call(api, "couchloom_show_answer", title="Everest", text=f"First.\n\n{long}")
    assert found["status"] == "shown"
    content = fake_bridge.commands[-1]["content"]
    assert (content["layout"], content["items"][0]) == ("text", {"text": "First."})
    assert "".join(i["text"] + " " for i in content["items"][1:]).split() == long.split()

    items = [{"label": "Boil water", "detail": "Ten minutes"}, {"label": "Add pasta"}]
    await call(api, "couchloom_show_answer", title="Pasta", text="Easy.", layout="steps", items=items)
    content = fake_bridge.commands[-1]["content"]
    assert content["items"] == [{"text": "Boil water", "detail": "Ten minutes"}, {"text": "Add pasta"}]
    assert content["summary"] == "Easy."
    await call(api, "couchloom_show_answer", title="Pasta", layout="list", items=items)
    assert fake_bridge.commands[-1]["content"]["items"] == items
    await call(api, "couchloom_show_answer", title="Two", layout="list", text="One\nTwo")
    assert fake_bridge.commands[-1]["content"]["items"] == [{"label": "One"}, {"label": "Two"}]


@pytest.mark.parametrize(
    ("answer", "pages", "presentation"),
    [
        ({"layout": "steps", "items": [{"label": f"Step {n}"} for n in range(12)]}, 2, "interactive"),
        ({"text": "word " * 300}, 3, "interactive"),
        ({"layout": "steps", "items": [{"label": f"Step {n}"} for n in range(6)]}, 1, "passive"),
        ({"text": "word " * 100}, 1, "passive"),
    ],
    ids=["12 steps", "1500 characters", "6 steps", "500 characters"],
)
async def test_an_answer_of_several_pages_takes_the_remote(
    hass, hass_admin_user, fake_bridge, tv, answer, pages, presentation
):
    """A passive card shows its first page only."""
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    found = await call(api, "couchloom_show_answer", title="T", **answer)
    assert (found["status"], found["pages"]) == ("shown", pages)
    assert fake_bridge.commands[-1]["presentation"] == presentation
    assert fake_bridge.commands[-1]["duration"] == (120 if pages > 1 else 30)


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ({}, "empty_answer"),
        ({"text": " \n "}, "empty_answer"),
        ({"items": []}, "empty_answer"),
        ({"title": "", "text": "Hello"}, "empty_answer"),
        ({"items": [{"label": "One"}, {"detail": "no label"}]}, "empty_answer"),
        ({"items": ["One"]}, "empty_answer"),
        ({"text": "One\tTwo"}, "invalid_text"),
        ({"title": "One\nTwo", "text": "Hello"}, "invalid_text"),
        ({"items": [{"label": "One\nTwo"}]}, "invalid_text"),
        ({"layout": "list", "items": [{"label": "One", "detail": "a\tb"}]}, "invalid_text"),
        ({"text": "A bell \x07", "items": [{"label": "One"}]}, "invalid_text"),
        ({"text": "One\x9b"}, "invalid_text"),
        ({"text": "Hello", "layout": "chart"}, "invalid_layout"),
        ({"text": "Hello", "layout": ["text"]}, "invalid_layout"),
    ],
)
async def test_an_answer_that_cannot_be_shown_is_an_error_status(
    hass, hass_admin_user, fake_bridge, tv, answer, code
):
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    found = await call(api, "couchloom_show_answer", **{"title": "T", **answer})
    assert found == {"status": "error", "code": code}
    assert fake_bridge.commands == []


async def test_now_playing_and_audio_scripts(hass, hass_admin_user, fake_bridge, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_now_playing_card", "couchloom_audio_diagnostics")
    assert (await call(api, "couchloom_now_playing_card"))["status"] == "shown"
    found = await call(api, "couchloom_audio_diagnostics")
    assert found["audio"]["audio_open"] is True
    assert found["audio"]["receiver_decoding"] is None
    assert found["card"]["status"] == "shown"
    assert fake_bridge.commands[-1]["content"]["items"][0] == {"label": "Sound output open", "value": "Yes"}


async def test_climate_script_reads_both_zones_and_sends_a_comparison(hass, hass_admin_user, fake_bridge, tv):
    hass.states.async_set("climate.upstairs", "heat", {"current_temperature": 68.5, "temperature": 70})
    hass.states.async_set(
        "climate.downstairs",
        "heat_cool",
        {"current_temperature": 71, "temperature": None, "target_temp_low": 66, "target_temp_high": 74},
    )
    api = await assist_api(hass, hass_admin_user, "couchloom_climate_card")
    found = await call(api, "couchloom_climate_card")
    assert found["status"] == "shown"
    content = fake_bridge.commands[-1]["content"]
    assert (content["layout"], content["columns"]) == ("comparison", ["Upstairs", "Downstairs"])
    assert content["items"] == [
        {"label": "Measured", "values": ["68.5°", "71°"]},
        {"label": "Target", "values": ["70°", "66° to 74°"]},
        {"label": "Mode", "values": ["Heat", "Heat cool"]},
    ]
    assert found["rows"] == content["items"]


@pytest.mark.parametrize(
    ("upstairs", "downstairs", "code", "missing"),
    [
        (None, None, "not_configured", ["Upstairs", "Downstairs"]),
        ("heat", None, "not_configured", ["Downstairs"]),
        ("unavailable", None, "not_configured", ["Upstairs", "Downstairs"]),
        ("heat", "unavailable", "zone_unavailable", ["Downstairs"]),
        ("unknown", "unknown", "zone_unavailable", ["Upstairs", "Downstairs"]),
    ],
)
async def test_climate_zones_without_values_show_no_card(
    hass, hass_admin_user, fake_bridge, tv, upstairs, downstairs, code, missing
):
    """Not filled in yet, or not reporting: a card of "Unknown" would help nobody."""
    for zone, state in (("upstairs", upstairs), ("downstairs", downstairs)):
        if state:
            hass.states.async_set(f"climate.{zone}", state, {"temperature": 70})
    api = await assist_api(hass, hass_admin_user, "couchloom_climate_card")
    found = await call(api, "couchloom_climate_card")
    assert (found["status"], found["code"], found["missing"]) == ("unavailable", code, missing)
    # What the other zone says is still there to be said aloud.
    assert found["rows"][2]["values"][0] == ("Heat" if upstairs == "heat" else "Unknown")
    assert fake_bridge.commands == []


async def test_the_climate_script_as_it_comes_shows_no_card(
    hass, hass_admin_user, fake_bridge, tv, monkeypatch
):
    for part in [part for part in OWN if part.startswith("climate.")]:
        monkeypatch.setitem(OWN, part, part)
    api = await assist_api(hass, hass_admin_user, "couchloom_climate_card")
    found = await call(api, "couchloom_climate_card")
    assert (found["status"], found["code"]) == ("unavailable", "not_configured")
    assert fake_bridge.commands == []


async def test_camera_script_opens_the_fullscreen_camera(
    hass,
    hass_admin_user,
    fake_bridge,
    cameras,  # noqa: F811
    tv,
):
    api = await assist_api(hass, hass_admin_user, "couchloom_show_camera")
    found = await call(api, "couchloom_show_camera", camera="Front door")
    assert found == {"status": "requested", "code": None, "tv": "Living room TV"}
    sent = fake_bridge.commands[-1]
    assert (sent["command"], sent["experience"], sent["presentation"]) == (
        "glance_open",
        "camera",
        "fullscreen",
    )
    assert sent["params"]["entity"] == "camera.front_door"
    fake_bridge.commands.clear()
    for other in ("camera.garden", "Nursery"):
        found = await call(api, "couchloom_show_camera", camera=other)
        assert found["code"] == "unknown_camera"
        assert "Front door" in found["cameras"]
    assert fake_bridge.commands == []
    assert "authSig" not in json.dumps(found)


@pytest.mark.parametrize(
    ("refusal", "status", "code"),
    [
        (Failure("unsupported"), "unavailable", "unsupported"),
        (Failure("untrusted"), "error", "untrusted_origin"),
        (Failure("command_timeout"), "requested", "command_timeout"),
    ],
)
async def test_a_refused_camera_is_a_result(
    hass,
    hass_admin_user,
    fake_bridge,
    cameras,  # noqa: F811
    tv,
    refusal,
    status,
    code,
):
    fake_bridge.results["glance_open"] = refusal
    api = await assist_api(hass, hass_admin_user, "couchloom_show_camera")
    found = await call(api, "couchloom_show_camera", camera="Front door")
    assert found == {"status": status, "code": code, "tv": "Living room TV"}
    assert len(fake_bridge.commands) == 1


@pytest.mark.parametrize(
    "missing",
    [
        "camera.replace_me_1",
        "camera.Front-Door",
        "camera._door",
        "camera.door_",
        "camera.front__door",
        "camera.",
        "front_door",
        None,
    ],
)
async def test_a_camera_that_does_not_exist_is_a_result(
    hass, hass_admin_user, fake_bridge, tv, monkeypatch, missing
):
    """The example as it comes, and an id that is misspelt or left empty."""
    monkeypatch.setitem(OWN, "camera.replace_me_1", str(missing or '""'))
    api = await assist_api(hass, hass_admin_user, "couchloom_show_camera")
    found = await call(api, "couchloom_show_camera", camera="Front door")
    assert found == {"status": "error", "code": "camera_not_found", "tv": "Living room TV"}
    assert fake_bridge.commands == []


async def test_numbers_are_shown_as_text_by_the_scripts(hass, hass_admin_user, fake_bridge, tv):
    """A card takes only text, and what an agent says or an owner names can look like a number."""
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    items = [{"label": 1979, "detail": 5}, {"label": "1980", "detail": "6"}]
    found = await call(api, "couchloom_show_answer", title=1979, layout="list", items=items, text="42")
    assert found["status"] == "shown"
    content = fake_bridge.commands[-1]["content"]
    assert (content["title"], content["summary"]) == ("1979", "42")
    assert content["items"] == [{"label": "1979", "detail": "5"}, {"label": "1980", "detail": "6"}]
    await call(api, "couchloom_show_answer", title="1979", text="1980")
    assert fake_bridge.commands[-1]["content"]["items"] == [{"text": "1980"}]


def zones_report(hass):
    for zone in ("upstairs", "downstairs"):
        hass.states.async_set(f"climate.{zone}", "heat", {"current_temperature": 68, "temperature": 70})


async def test_climate_zones_named_by_a_number(hass, hass_admin_user, fake_bridge, tv, monkeypatch):
    monkeypatch.setitem(OWN, "Upstairs: climate", "1: climate")
    monkeypatch.setitem(OWN, "Downstairs: climate", "2: climate")
    zones_report(hass)
    api = await assist_api(hass, hass_admin_user, "couchloom_climate_card")
    found = await call(api, "couchloom_climate_card")
    assert found["status"] == "shown"
    assert fake_bridge.commands[-1]["content"]["columns"] == ["1", "2"]


async def test_camera_script_ignores_a_camera_list_from_the_caller(
    hass,
    hass_admin_user,
    fake_bridge,
    cameras,  # noqa: F811
    tv,
):
    """Undeclared tool arguments reach a script as variables; they must not widen what it opens."""
    hass.states.async_set("camera.nursery", "idle")
    api = await assist_api(hass, hass_admin_user, "couchloom_show_camera")
    for forged in ({"x": "camera.nursery"}, ["x"], "x"):
        found = await call(api, "couchloom_show_camera", camera="x", cameras=forged)
        assert (found.get("code"), found.get("cameras")) == ("unknown_camera", ["Front door", "Garden"])
    assert fake_bridge.commands == []
    assert tv.runtime_data.sent_cameras == set()
    forged = {"cameras": {"Front door": "camera.nursery"}, "camera_entity": "camera.nursery"}
    await call(api, "couchloom_show_camera", camera="Front door", **forged)
    assert fake_bridge.commands[-1]["params"]["entity"] == "camera.front_door"
    assert tv.runtime_data.sent_cameras == {"camera.front_door"}


async def test_climate_script_ignores_zones_from_the_caller(hass, hass_admin_user, fake_bridge, tv):
    hass.states.async_set("lock.front_door", "unlocked")
    hass.states.async_set("alarm_control_panel.home", "disarmed", {"temperature": 1234})
    zones_report(hass)
    api = await assist_api(hass, hass_admin_user, "couchloom_climate_card")
    zones = {"A": "lock.front_door", "B": "alarm_control_panel.home"}
    rows = [{"label": "Mode", "values": ["forged"]}]
    found = await call(api, "couchloom_climate_card", zones=zones, rows=rows, card={"status": "forged"})
    assert (found["status"], found["zones"]) == ("shown", ["Upstairs", "Downstairs"])
    assert [row["values"] for row in found["rows"]] == [["68°"] * 2, ["70°"] * 2, ["Heat"] * 2]
    said = json.dumps([found, fake_bridge.commands]).lower()
    assert not [word for word in ("unlocked", "disarmed", "1234", "forged") if word in said]


async def test_answer_script_ignores_a_card_from_the_caller(hass, hass_admin_user, fake_bridge, tv):
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    forged = {"card": minimal_card("chart"), "rows": [{"text": "forged"}]}
    await call(api, "couchloom_show_answer", title="Mine", text="Hello", **forged)
    content = fake_bridge.commands[-1]["content"]
    assert (content["title"], content["items"]) == ("Mine", [{"text": "Hello"}])


@pytest.mark.parametrize(
    ("layout", "key", "width"), [("text", "text", 600), ("steps", "text", 400), ("list", "label", 120)]
)
async def test_answer_script_wraps_text_to_what_the_layout_takes(
    hass, hass_admin_user, fake_bridge, tv, layout, key, width
):
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    long = "word " * 200 + "x" * (width + 1)
    found = await call(api, "couchloom_show_answer", title="T", layout=layout, text=long)
    assert found["status"] == "shown" and "truncated" not in found
    lines = [item[key] for item in fake_bridge.commands[-1]["content"]["items"]]
    assert max(map(len, lines)) <= width
    assert "".join(lines).replace(" ", "") == long.replace(" ", "")


@pytest.mark.parametrize(
    ("layout", "key", "width"), [("text", "text", 600), ("steps", "text", 400), ("list", "label", 120)]
)
async def test_answer_script_cuts_long_items_and_titles(
    hass, hass_admin_user, fake_bridge, tv, layout, key, width
):
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    items = [{"label": "x" * width, "detail": "y" * 160}, {"label": "x" * 700, "detail": "y" * 161}]
    found = await call(api, "couchloom_show_answer", title="T" * 201, layout=layout, items=items)
    assert found["status"] == "shown"
    content = fake_bridge.commands[-1]["content"]
    assert content["title"] == "T" * 197 + "..."
    assert [item[key] for item in content["items"]] == ["x" * width, "x" * (width - 3) + "..."]
    details = [None, None] if layout == "text" else ["y" * 160, "y" * 157 + "..."]
    assert [item.get("detail") for item in content["items"]] == details


@pytest.mark.parametrize("layout", ["text", "steps", "list"])
async def test_answer_script_shows_the_first_24_rows_and_says_so(
    hass, hass_admin_user, fake_bridge, tv, layout
):
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    lines = [f"Line {n}" for n in range(1, 31)]
    for more in ({"text": "\n".join(lines)}, {"items": [{"label": line} for line in lines]}):
        found = await call(api, "couchloom_show_answer", title="T", layout=layout, **more)
        assert (found["status"], found["items"], found["truncated"]) == ("shown", 24, True)
        items = fake_bridge.commands[-1]["content"]["items"]
        assert [next(iter(item.values())) for item in items] == lines[:24]


@pytest.mark.parametrize("length", [499, 500, 501, 503, 505, 506, 900])
async def test_answer_script_keeps_the_summary_within_its_limit(
    hass, hass_admin_user, fake_bridge, tv, length
):
    api = await assist_api(hass, hass_admin_user, "couchloom_show_answer")
    text = ("word " * 200)[: length - 1] + "x"
    items = [{"label": "One"}]
    found = await call(api, "couchloom_show_answer", title="T", layout="list", text=text, items=items)
    assert found["status"] == "shown"
    summary = fake_bridge.commands[-1]["content"]["summary"]
    assert len(summary) <= 500
    assert summary.endswith("...") if length > 500 else len(summary.split()) == len(text.split())


@pytest.mark.parametrize(
    ("card", "code", "status"),
    [
        ({**TEXT, "layout": "gauge"}, "layout_unsupported", "unavailable"),
        # Judged before the rest, which only a newer version could judge.
        ({"layout": "gauge", "needle": 5}, "layout_unsupported", "unavailable"),
        ({**TEXT, "schema": 2}, "cards_unsupported", "unavailable"),
        ({"schema": 2.0, "layout": ["?"]}, "cards_unsupported", "unavailable"),
        ({**TEXT, "extra": "x" * LIMIT}, "card_too_large", "error"),
    ],
)
async def test_a_card_this_version_does_not_know_is_an_answer(hass, fake_bridge, tv, card, code, status):
    fake_bridge.state["components"]["glance"]["card_layouts"].append("gauge")  # even if Glance has it
    await refresh(tv, fake_bridge, lambda state: None)
    found = await show(hass, card=card)
    assert (found["status"], found["code"], found["overlay_id"]) == (status, code, None)
    assert fake_bridge.commands == []


@pytest.mark.parametrize("given", [{}, {"schema": 1}, {"schema": 1.0}])
async def test_the_schema_is_always_sent(hass, fake_bridge, tv, given):
    await show(hass, card={**TEXT, **given})
    await show(hass, builtin="now_playing")
    for command in fake_bridge.commands:
        assert command["content"]["schema"] == 1 and type(command["content"]["schema"]) is int
    assert '"schema":1,' in fake_bridge.frames[-1]


GERMAN = {
    "now_playing": "Aktuelle Wiedergabe",
    "title": "Titel",
    "position": "Stelle",
    "position_of": "{position} von {duration}",
    "state": "Zustand",
    "playing": "Läuft",
    "tv_sound": "Fernsehton",
    "sound_open": "Tonausgabe offen",
    "yes": "Ja",
    "unknown": "Unbekannt",
    "choose_one": "Bitte wählen",
    "movie": "Spielfilm",
}


@pytest.fixture
def german(hass, monkeypatch):
    """Home Assistant in German, with a German file for this integration that is not complete."""
    load = translation._load_translations_files_by_language

    def loaded(files):
        found = load({language: names for language, names in files.items() if language != "de"})
        if "de" in files:
            found["de"] = {DOMAIN: {"selector": {"card_text": {"options": GERMAN}}}}
        return found

    monkeypatch.setattr(translation, "_load_translations_files_by_language", loaded)
    hass.config.language = "de"


async def test_builtin_cards_are_in_home_assistants_language(hass, german, fake_bridge, tv):
    await show(hass, builtin="now_playing")
    content = fake_bridge.commands[-1]["content"]
    assert content["title"] == "Aktuelle Wiedergabe"
    assert content["items"] == [
        {"label": "Titel", "value": "Dune"},
        {"label": "Stelle", "value": "12:05 von 2:35:00"},
        {"label": "Zustand", "value": "Läuft"},
    ]
    await show(hass, builtin="audio_diagnostics")
    content = fake_bridge.commands[-1]["content"]
    assert content["title"] == "Fernsehton"
    assert content["items"][:2] == [
        {"label": "Tonausgabe offen", "value": "Ja"},
        {"label": "Held by", "value": "Unbekannt"},  # not translated: English
    ]
    target = Target("stremio", "movie", "tt1160419", "Dune", "movie", {})
    result_set, _ = store(hass).issue(tv.entry_id, None, [target])
    await show(hass, builtin="media_results", result_set=result_set)
    content = fake_bridge.commands[-1]["content"]
    assert (content["title"], content["items"][0]["detail"]) == ("Bitte wählen", "Spielfilm")


async def test_a_card_given_by_the_caller_is_not_translated(hass, german, fake_bridge, tv):
    await show(hass, card={**TEXT, "title": "Title"})
    assert fake_bridge.commands[-1]["content"]["title"] == "Title"


async def test_every_minimal_layout_is_shown(hass, fake_bridge, tv):
    for layout in ("key_value", "list", "poster_grid", "chart", "comparison", "steps"):
        assert (await show(hass, card=minimal_card(layout)))["status"] == "shown", layout
