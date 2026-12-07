"""What the update entity tells from the bridge's `update` object."""

from types import SimpleNamespace

from custom_components.bigscreen_bridge.update import reported, summary

from ..snapshots import UPDATE


def test_only_a_bridge_that_reports_updates_has_them():
    assert reported(SimpleNamespace(data={"update": UPDATE})) == UPDATE
    for data in ({}, {"update": None}, {"update": "0.5.1"}, None):
        assert reported(SimpleNamespace(data=data)) is None


def test_the_summary_says_what_went_wrong_last():
    assert summary(UPDATE) is None
    failed = {"outcome": "rolled_back", "message": "Update to 0.5.1 failed (x); rolled back to 0.5.0"}
    assert summary({**UPDATE, "last_result": failed}) == failed["message"]
    assert summary({**UPDATE, "last_result": {"outcome": "postponed"}}) == "The last update ended: postponed"
    assert summary({**UPDATE, "last_result": {"outcome": "updated", "message": "Updated"}}) is None
    assert summary({**UPDATE, "check_error": "GitHub unreachable (URLError)"}) == (
        "The last check failed: GitHub unreachable (URLError)"
    )
    assert len(summary({**UPDATE, "last_result": {"outcome": "failed", "message": "x" * 400}})) == 255
