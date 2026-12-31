"""The prompt and the descriptions say what is there: shipped scripts, no ids, every action."""

import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
COMPONENT = ROOT / "custom_components" / "bigscreen_bridge"
SCRIPTS = yaml.safe_load((ROOT / "examples" / "scripts.yaml").read_text())
NEW = ("get_context", "show_card", "lookup_media", "play_reference", "live_summary")


def prompt():
    """The one fenced block of docs/couchloom-prompt.md."""
    blocks = re.findall(
        r"^```text\n(.*?)^```$", (ROOT / "docs" / "couchloom-prompt.md").read_text(), re.S | re.M
    )
    assert len(blocks) == 1
    return blocks[0]


def test_prompt_names_no_entity_id():
    assert re.findall(r"\b[a-z_]+\.[a-z0-9_]+\b", prompt()) == []
    assert "http" not in prompt()


def test_prompt_names_only_shipped_scripts():
    named = set(re.findall(r"couchloom_\w+", prompt()))
    assert named == set(SCRIPTS)  # and each of them is explained


def test_docs_name_only_shipped_scripts():
    for name in ("README.md", "docs/couchloom.md", "docs/couchloom-prompt.md"):
        assert set(re.findall(r"\bcouchloom_\w+", (ROOT / name).read_text())) <= set(SCRIPTS)


def test_the_parts_to_fill_in_are_all_explained():
    text = (ROOT / "docs" / "couchloom-prompt.md").read_text()
    parts = set(re.findall(r"\[[A-Z][A-Z ,]+\]", prompt()))
    assert parts
    outside = text.replace(prompt(), "")
    assert {part for part in parts if part not in outside} == set()


@pytest.mark.parametrize("action", NEW)
def test_every_action_has_strings_and_a_services_entry(action):
    entry = yaml.safe_load((COMPONENT / "services.yaml").read_text())[action]
    strings, english = (
        json.loads((COMPONENT / name).read_text())["services"][action]
        for name in ("strings.json", "translations/en.json")
    )
    assert strings == english
    assert strings["name"] and strings["description"]
    fields = entry.get("fields") or {}
    assert set(strings.get("fields", {})) == set(fields)
    assert all(said["name"] and said["description"] for said in strings.get("fields", {}).values())
    assert action in json.loads((COMPONENT / "icons.json").read_text())["services"]
