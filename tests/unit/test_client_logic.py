"""Pairing codes, bridge addresses and the client's errors."""

import pytest

from custom_components.bigscreen_bridge.client import (
    BridgeAuthError,
    BridgeClientError,
    pairing_code,
    validate_url,
)


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("7kq4-mxd2", "7KQ4MXD2"),
        (" 7KQ4 MXD2 ", "7KQ4MXD2"),
        (None, None),
        ("", None),
        ("a" * 48, None),
        ("7KQ4MXD", None),
        ("7KQ4MXD0", None),  # 0 is not in the alphabet the TV uses
    ],
)
def test_pairing_code_normalises_what_the_tv_shows(value, code):
    assert pairing_code(value) == code


def test_validate_url_accepts_and_trims():
    assert validate_url("http://tv.local:8765/") == "http://tv.local:8765"
    assert validate_url("https://tv.local") == "https://tv.local"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://tv.local",
        "http://",
        "http://u:p@tv.local",
        "http://tv.local/x",
        "http://tv.local?a=1",
        "http://tv.local#f",
        "http://tv.local:99999",
    ],
)
def test_validate_url_refuses(url):
    with pytest.raises(ValueError):
        validate_url(url)


def test_errors_carry_the_bridge_code():
    error = BridgeClientError("m", "c")
    assert error.code == "c"
    assert str(error) == "m"
    assert BridgeClientError("m").code is None
    assert issubclass(BridgeAuthError, BridgeClientError)
