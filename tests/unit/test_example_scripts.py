"""The example scripts read as text: nothing a caller could set decides what they may do.

Home Assistant hands a tool's arguments to the script as variables, undeclared ones included, and
they win over a script's own top-level `variables:`. Only a value set by a step is safe.
"""

from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, meta

JINJA = Environment()
# Home Assistant's filters; no argument can stand in for a filter.
JINJA.filters.update(dict.fromkeys(("device_entities", "device_id"), str))
SCRIPTS = yaml.safe_load((Path(__file__).parents[2] / "examples" / "scripts.yaml").read_text())
# What Home Assistant's templates have by themselves; every one of these is called, and an argument
# of the same name is no function, so it can only make the script fail.
GLOBALS = {
    "dict",
    "has_value",
    "integration_entities",
    "is_number",
    "is_state",
    "is_state_attr",
    "namespace",
    "now",
    "state_attr",
    "states",
}


def read(value):
    """The names the templates in `value` read from the script's variables."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return set().union(*map(read, value))
    if not isinstance(value, str):
        return set()
    return meta.find_undeclared_variables(JINJA.parse(value)) - GLOBALS


def undeclared(steps, known):
    """The names read before a step has set them; `known` grows with what the steps set."""
    found = set()
    for step in steps:
        step = dict(step)
        for name, value in step.pop("variables", {}).items():
            found |= read(value) - known
            known.add(name)
        if "if" in step:
            found |= read(step.pop("if")) - known
            found |= undeclared(step.pop("then"), set(known))
        if "repeat" in step:
            repeat = step.pop("repeat")
            known.add("repeat")
            found |= undeclared(repeat["sequence"], known) | read(repeat["until"]) - known
        response = step.pop("response_variable", None)
        if "stop" in step:
            found |= {response} - known
        found |= read(step) - known
        if response:
            known.add(response)
        if "wait_template" in step:
            known.add("wait")
    return found


@pytest.mark.parametrize("name", SCRIPTS)
def test_a_script_reads_only_its_fields_and_what_its_steps_set(name):
    script = SCRIPTS[name]
    assert "variables" not in script
    assert undeclared(script["sequence"], set(script["fields"])) == set()


@pytest.mark.parametrize("name", SCRIPTS)
def test_a_second_call_is_never_dropped(name):
    assert SCRIPTS[name]["mode"] == ("parallel" if name == "couchloom_tv_context" else "queued")
