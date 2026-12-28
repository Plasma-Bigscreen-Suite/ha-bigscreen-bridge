"""The example scripts read as text: which of a caller's arguments could decide what they act on.

Home Assistant hands a tool's arguments to the script as variables, undeclared ones included, and
they win over a script's own top-level `variables:`. It does not hold them to a field's options
either. These checks find a name that no step has set, and a declared field that ends up in what a
script acts on (an entity, a camera, an address, the name of an action) other than as the key of a
fixed map. They read templates and do not run them; what a script does with forged arguments is
tested in tests/component/test_assist_tools.py.
"""

import re
from pathlib import Path

import pytest
import yaml
from jinja2 import Environment, meta, nodes

SCRIPTS = yaml.safe_load((Path(__file__).parents[2] / "examples" / "scripts.yaml").read_text())
# What Home Assistant's templates have by themselves. They may only be called: an argument of the
# same name is no function, so it can only make the script fail.
GLOBALS = {
    "dict",
    "expand",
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
# Keys whose value says what a step acts on.
ACTED_ON = {
    "action",
    "camera_entities",
    "camera_entity",
    "device_id",
    "entity_id",
    "image",
    "image_url",
    "target",
    "url",
    "video_url",
}


JINJA = Environment()
# Home Assistant's filters and tests; no argument can stand in for one.
JINJA.filters.update(dict.fromkeys(("bitwise_and", "device_entities", "device_id"), str))
JINJA.tests.update(dict.fromkeys(("is_state", "is_state_attr", "match", "search"), bool))


def templates(value):
    """Every template in a step, parsed."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [found for item in value for found in templates(item)]
    return [JINJA.parse(value)] if isinstance(value, str) else []


def read(value):
    """The names the templates in `value` read from the script's variables."""
    found = set()
    for template in templates(value):
        called = {id(node.node) for node in template.find_all(nodes.Call)}
        loose = {n.name for n in template.find_all(nodes.Name) if n.ctx == "load" and id(n) not in called}
        found |= meta.find_undeclared_variables(template) - (GLOBALS - loose)
    return found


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


def chosen_by(node, free, maps):
    """The names of `free` that decide the value of `node`, except as the key of a fixed map."""

    def fixed(value):
        if isinstance(value, nodes.Dict):
            return all(isinstance(pair.value, nodes.Const) for pair in value.items)
        return isinstance(value, nodes.Name) and value.name in maps

    if isinstance(node, nodes.Name):
        return {node.name} & free
    children = list(node.iter_child_nodes())
    if isinstance(node, nodes.Getitem) and fixed(node.node):
        children = []
    if isinstance(node, nodes.CondExpr):  # its test only chooses between the two
        children = [child for child in (node.expr1, node.expr2) if child]
    if (
        isinstance(node, nodes.Call)
        and isinstance(node.node, nodes.Getattr)
        and node.node.attr == "get"
        and fixed(node.node.node)
    ):
        children = node.args[1:]
    return set().union(*(chosen_by(child, free, maps) for child in children))


def carried(template, free, maps):
    """`free` with the template's own names that a caller's value is put into."""
    free = set(free)
    while True:
        more = set()
        for node in template.find_all((nodes.Assign, nodes.For)):
            value = node.node if isinstance(node, nodes.Assign) else node.iter
            if chosen_by(value, free, maps):
                more |= {n.name for n in node.target.find_all(nodes.Name)}
                if isinstance(node.target, (nodes.Name, nodes.NSRef)):
                    more.add(node.target.name)
        if more <= free:
            return free
        free |= more


def decided(value, free, maps, acted_on=False):
    """The caller's names that decide what the templates in `value` act on."""
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            found |= decided(item, free, maps, acted_on or key in ACTED_ON)
        return found
    if isinstance(value, list):
        return found.union(*(decided(item, free, maps, acted_on) for item in value))
    for template in templates(value):
        inner = carried(template, free, maps)
        if acted_on:
            found |= chosen_by(template, inner, maps)
        for pair in template.find_all(nodes.Pair):
            if not isinstance(pair.key, nodes.Const):
                found |= chosen_by(pair.key, inner, maps)
            elif pair.key.value in ACTED_ON:
                found |= chosen_by(pair.value, inner, maps)
        for keyword in template.find_all(nodes.Keyword):
            if keyword.key in ACTED_ON:
                found |= chosen_by(keyword.value, inner, maps)
    return found


def steers(steps, free, maps):
    """The caller's names that decide what the steps act on; `free` and `maps` grow on the way."""
    found = set()
    for step in steps:
        step = dict(step)
        for name, value in step.pop("variables", {}).items():
            found |= decided({name: value}, free, maps)
            if any(chosen_by(t, carried(t, free, maps), maps) for t in templates(value)):
                free.add(name)
            elif isinstance(value, dict) and not read(value):
                maps.add(name)
        for inner in (step.pop("then", []), (step.get("repeat") or {}).get("sequence", [])):
            found |= steers(inner, free, maps)
        step.pop("repeat", None)
        found |= decided(step, free, maps)
        if isinstance(step.get("data"), str):  # all of an action's data in one template
            for output in JINJA.parse(step["data"]).find_all(nodes.Output):
                found |= {n.name for n in output.nodes if isinstance(n, nodes.Name)} & free
    return found


def keys(value):
    """Every key in a script."""
    if isinstance(value, dict):
        return set(value).union(*map(keys, value.values()))
    return set().union(*map(keys, value)) if isinstance(value, list) else set()


def problems(script):
    """What is wrong with a script, as far as reading it tells."""
    fields = set(script["fields"])
    return (
        (keys(script) & {"continue_on_error"})  # a failed action would leave an argument in place
        | ({"variables"} & set(script))
        | undeclared(script["sequence"], set(fields))
        # Home Assistant makes the area of a tool call one of its own before the script runs.
        | steers(script["sequence"], fields - {"area"}, set())
    )


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_argument_decides_what_a_script_acts_on(name):
    assert problems(SCRIPTS[name]) == set()


MAP = {"variables": {"cameras": {"Garden": "camera.garden"}}}


@pytest.mark.parametrize(
    ("steps", "found"),
    [
        ([{"action": "a.b", "data": {"camera_entity": "{{ camera }}"}}], {"camera"}),
        ([{"action": "a.b", "data": "{{ {'camera_entity': camera} }}"}], {"camera"}),
        ([{"action": "a.b", "data": "{{ dict({}, url=camera) }}"}], {"camera"}),
        ([{"action": "a.b", "data": "{{ {camera: 1} }}"}], {"camera"}),
        ([{"action": "a.b", "data": "{{ camera }}"}], {"camera"}),
        ([{"action": "a.b", "target": {"entity_id": ["camera.{{ camera }}"]}}], {"camera"}),
        ([{"action": "camera.{{ camera }}"}], {"camera"}),
        ([MAP, {"action": "a.b", "data": {"url": "{{ cameras.get(camera, camera) }}"}}], {"camera"}),
        ([{"variables": {"x": "{{ camera }}"}}, {"action": "a.b", "target": "{{ x }}"}], {"x"}),
        ([{"variables": {"x": {"a": "{{ camera }}"}}}, {"action": "a.{{ x['b'] }}"}], {"x"}),
        ([{"action": "a.b", "data": "{% set x = camera %}{{ {'url': x} }}"}], {"x"}),
        (
            [
                {
                    "action": "a.b",
                    "data": "{% set n = namespace(x=1) %}{% set n.x = camera %}{{ {'url': n.x} }}",
                }
            ],
            {"n"},
        ),
        ([{"action": "a.b", "data": "{% for x in camera %}{{ {'url': x} }}{% endfor %}"}], {"x"}),
        ([{"if": "{{ true }}", "then": [{"action": "a.b", "data": {"url": "{{ camera }}"}}]}], {"camera"}),
        ([{"variables": {"x": "{{ states.lock.front }}"}}], {"states"}),
        ([{"variables": {"x": "{{ states['lock.front'] }}"}}], {"states"}),
        ([{"variables": {"x": "{{ other }}"}}], {"other"}),
        ([{"action": "a.b", "continue_on_error": True}], {"continue_on_error"}),
        ([MAP, {"action": "a.b", "data": {"camera_entity": "{{ cameras[camera] }}"}}], set()),
        ([{"action": "a.{{ {'on': 'x'}.get(camera, 'y') }}", "data": {"area_id": "{{ area }}"}}], set()),
        ([{"action": "a.b", "data": {"url": "{{ 'x' if camera else camera }}"}}], {"camera"}),
        ([{"action": "a.b", "data": {"url": "{{ 'x' if camera else 'y' }}"}}], set()),
        ([{"action": "a.b", "data": {"title": "{{ camera }}"}}], set()),
    ],
)
def test_the_check_finds_what_a_caller_could_steer(steps, found):
    assert problems({"fields": {"camera": {}, "area": {}}, "sequence": steps}) == found


@pytest.mark.parametrize("name", SCRIPTS)
def test_a_second_call_is_never_dropped(name):
    assert SCRIPTS[name]["mode"] == ("parallel" if name == "couchloom_tv_context" else "queued")


@pytest.mark.parametrize("name", SCRIPTS)
def test_no_script_leaves_what_was_on_or_said_in_a_trace(name):
    assert SCRIPTS[name]["trace"] == {"stored_traces": 0}


def test_what_the_owner_fills_in_cannot_exist_by_chance():
    """Pasted as it is, a script must not open a real camera or read a real zone."""
    text = (Path(__file__).parents[2] / "examples" / "scripts.yaml").read_text()
    own = re.findall(
        r"\b(?:camera|climate|light|switch|scene|sensor|image)\.(?!turn_)[a-z0-9_]*[a-z0-9]\b", text
    )
    assert own and all("replace_me" in entity_id for entity_id in own)
    hosts = re.findall(r"https?://([^:/\s]+)", text)
    assert hosts and all(host.endswith(".invalid") for host in hosts)
