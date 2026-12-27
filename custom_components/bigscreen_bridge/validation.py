"""Validators the actions share: bounded plain text, numbers in a range, and web addresses."""

import voluptuous as vol
from homeassistant.helpers import config_validation as cv

PLAIN = r"[^\x00-\x1f\x7f]"


def text(low, high):
    return vol.All(cv.string, vol.Length(min=low, max=high), vol.Match(rf"^{PLAIN}*\Z"))


def pattern(expression):
    return vol.All(cv.string, vol.Match(rf"^{expression}\Z"))


def number(low, high, integer=False):
    """A number in range; never a boolean; a whole number when `integer`."""

    def check(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise vol.Invalid("expected a number")
        if integer:
            if isinstance(value, float) and not value.is_integer():
                raise vol.Invalid("expected a whole number")
            value = int(value)
        if not low <= value <= high:
            raise vol.Invalid(f"expected a value from {low} to {high}")
        return value

    return check


def url(value):
    value = cv.url(value)
    if len(value) > 2048 or "@" in value.split("/")[2]:
        raise vol.Invalid("expected an http(s) URL without credentials, at most 2048 characters")
    return value
