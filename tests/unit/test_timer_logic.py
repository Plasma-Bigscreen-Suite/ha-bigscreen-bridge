"""How a timer is described to Assist and on the television."""

from types import SimpleNamespace

from custom_components.bigscreen_bridge.timers import duration_text, notification_text, timer_state


def timer(**changes):
    values = {
        "id": "01J0TIMER",
        "name": "pasta",
        "seconds": 300,
        "seconds_left": 290,
        "created_seconds": 360,
        "is_active": True,
        "updated_at": 1_000_000_000,
        "language": "en",
    }
    return SimpleNamespace(**{**values, **changes})


def test_a_running_timer_ends_at_a_utc_time():
    # 10.5 s after it was last set to 300 s: it ends 289.5 s from now.
    state = timer_state(timer(), now=1_800_000_000.0, monotonic_ns=11_500_000_000)
    assert state == {
        "id": "01J0TIMER",
        "name": "pasta",
        "seconds_left": 290,
        "total_seconds": 360,
        "active": True,
        "ends_at": 1_800_000_289.5,
        "language": "en",
    }


def test_a_late_timer_ends_now():
    state = timer_state(timer(), now=100.0, monotonic_ns=10**15)
    assert state["ends_at"] == 100.0


def test_a_paused_timer_has_no_end():
    state = timer_state(timer(is_active=False, name=None))
    assert state["ends_at"] is None
    assert state["name"] is None
    assert state["active"] is False


def test_a_running_timer_reads_the_clocks_itself():
    assert isinstance(timer_state(timer())["ends_at"], float)


def test_duration_text():
    assert duration_text(0) == "0:00"
    assert duration_text(300) == "5:00"
    assert duration_text(3725) == "1:02:05"


def test_notification_text_is_what_glance_takes():
    assert notification_text("pasta") == "pasta"
    assert notification_text(" tea\x07\n ") == "tea"
    assert notification_text("x" * 600) == "x" * 500
    assert notification_text("  ") == ""
    assert notification_text(None) == ""
