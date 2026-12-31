"""Pairing codes, bridge addresses and the client's errors."""

import pytest

from custom_components.bigscreen_bridge.client import (
    BridgeAuthError,
    BridgeClientError,
    compact,
    pairing_code,
    secure_url,
    tls_offer,
    tls_port,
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


@pytest.mark.parametrize(
    ("value", "port"),
    [
        ("8766", 8766),
        (8766, 8766),
        ("65535", 65535),
        (1, 1),
        ("0", None),
        (65536, None),
        ("x", None),
        ("\uff18\uff17\uff16\uff16", None),  # full-width digits
        (" 8766", None),
        (True, None),
        (8766.0, None),
        (None, None),
    ],
)
def test_tls_port_takes_a_txt_value_or_a_number(value, port):
    assert tls_port(value) == port


FP = "0123456789abcdef" * 4


@pytest.mark.parametrize(
    ("value", "offer"),
    [
        ({"port": 8766, "fingerprint": FP}, (8766, FP)),
        ({"port": "8766", "fingerprint": FP}, None),  # JSON carries a number
        ({"port": 8766, "fingerprint": FP.upper()}, None),
        ({"port": 8766, "fingerprint": FP[:-1]}, None),
        ({"port": 8766, "fingerprint": None}, None),
        ({"port": 0, "fingerprint": FP}, None),
        ({"fingerprint": FP}, None),
        (None, None),
        ([8766, FP], None),
    ],
)
def test_tls_offer_needs_a_port_and_a_fingerprint(value, offer):
    assert tls_offer(value) == offer


def test_secure_url_keeps_the_host():
    assert secure_url("http://tv.local:8765", 8766) == "https://tv.local:8766"
    assert secure_url("http://[fe80::1]:8765", 8766) == "https://[fe80::1]:8766"


def test_requests_are_compact_utf8():
    assert compact({"title": "Дюна", "items": [1, None]}) == '{"title":"Дюна","items":[1,null]}'
    assert compact({"title": "half \ud83c"}) == '{"title":"half \\ud83c"}'
