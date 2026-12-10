"""A configured television announced at another address.

Anyone on the network can announce the TV's device id, so an announcement proves nothing about
who sent it. Following one would send the token to whoever made it. Instead the owner gets one
repair issue per television that names both addresses, and the entry moves only when the owner
confirms it (repairs.py). An announcement at the stored address again clears the issue.
"""

from ipaddress import ip_address
from urllib.parse import urlsplit

from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

ISSUE = "new_address"  # the translation key of the issue, under `issues` in strings.json


def issue_id(entry_id):
    return f"{ISSUE}_{entry_id}"


def _ip_and_port(url):
    """(address, port) of an `http://<ip>:<port>` URL; None for a name or an https URL."""
    parts = urlsplit(url)
    if parts.scheme != "http":
        return None
    try:
        return ip_address(parts.hostname), parts.port or 80
    except ValueError:
        return None


@callback
def async_announced(hass, entry, url):
    """The television of `entry` was announced at `url` (always `http://<ip>:<port>`).

    The one place that decides what an announcement may do; it never changes the entry. An entry
    the owner gave a name or an https address keeps it: a name follows the TV by itself, and the
    announced plain port would send the token unencrypted where the owner chose TLS.
    """
    stored = _ip_and_port(entry.data["url"])
    if stored is None or stored == _ip_and_port(url):
        ir.async_delete_issue(hass, DOMAIN, issue_id(entry.entry_id))
        return
    # Created once per television and replaced in place, so repeated announcements, however
    # many, leave one prompt; one the owner chose to ignore stays ignored.
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id(entry.entry_id),
        data={"entry_id": entry.entry_id, "url": url},
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE,
        translation_placeholders={"name": entry.title, "old": entry.data["url"], "new": url},
    )
