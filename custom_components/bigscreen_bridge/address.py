"""Where a configured television is, and whether the peer there is that television.

Anyone on the network can announce the TV's device id, so an announcement proves nothing about
who sent it. An entry pinned to the TV's certificate (`tls_fingerprint`) follows the TV to an
announced address only after a TLS handshake there shows that certificate; nothing else is sent
before. An entry without a pin cannot check that, so the owner gets one repair issue per
television naming both addresses, and the entry moves only when the owner confirms it
(repairs.py). An announcement at the stored address again clears that issue.

The repair issues of a pinned entry say that the TV's certificate changed (`tls_mismatch`) or that
the TV stopped offering TLS (`tls_unavailable`); both are fixed by pairing again (repairs.py).
"""

import logging
from ipaddress import ip_address
from urllib.parse import urlsplit

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .client import is_peer, secure_url
from .const import DOMAIN

LOGGER = logging.getLogger(__name__)

# The translation keys of the issues, under `issues` in strings.json, and the start of their ids.
ISSUE = "new_address"
MISMATCH = "tls_mismatch"
UNAVAILABLE = "tls_unavailable"


def issue_id(entry_id, kind=ISSUE):
    return f"{kind}_{entry_id}"


def _ip_and_port(url):
    """(address, port) of an `http://<ip>:<port>` URL; None for a name or an https URL."""
    parts = urlsplit(url)
    if parts.scheme != "http":
        return None
    try:
        return ip_address(parts.hostname), parts.port or 80
    except ValueError:
        return None


def _working(entry):
    return entry.state is ConfigEntryState.LOADED and entry.runtime_data.last_update_success


async def async_announced(hass, entry, url, secure_port=None):
    """The television of `entry` was announced at `url` (always `http://<ip>:<port>`), offering TLS
    on `secure_port` when the announcement said so.

    The one place that decides what an announcement may do. An entry the owner gave a name or an
    https address of their own keeps it: a name follows the TV by itself, and the announced plain
    port would send the token unencrypted where the owner chose TLS.
    """
    if fingerprint := entry.data.get("tls_fingerprint"):
        await _follow(hass, entry, url, secure_port, fingerprint)
        return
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


async def _follow(hass, entry, url, secure_port, fingerprint):
    """A pinned entry moves to an announced address once the TLS peer there shows its certificate."""
    if secure_port is None:
        # A TV that stopped offering TLS (bridge rolled back, or TLS turned off) is never
        # reached in plaintext again; while it does not answer, the owner is told why.
        if not _working(entry):
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id(entry.entry_id, UNAVAILABLE),
                data={"entry_id": entry.entry_id, "url": url},
                is_fixable=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key=UNAVAILABLE,
                translation_placeholders={"name": entry.title, "url": url},
            )
        return
    target = secure_url(url, secure_port)
    if target == entry.data["url"]:
        return
    if not await is_peer(async_get_clientsession(hass), target, fingerprint):
        LOGGER.warning("%s was announced at %s, which did not show its certificate", entry.title, target)
        return
    async_store(hass, entry, {**entry.data, "url": target})


@callback
def async_store(hass, entry, data):
    """Give the entry new data and reload it once.

    A loaded entry is reloaded by its update listener. One that is still retrying, or stopped
    (a rejected token, a changed certificate), has no listener and is reloaded right away.
    """
    loaded = entry.state is ConfigEntryState.LOADED
    hass.config_entries.async_update_entry(entry, data=data)
    if not loaded:
        hass.config_entries.async_schedule_reload(entry.entry_id)


@callback
def async_identity_changed(hass, entry):
    """The TLS peer at the stored address offered another certificate; it was sent nothing."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id(entry.entry_id, MISMATCH),
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        severity=ir.IssueSeverity.ERROR,
        translation_key=MISMATCH,
        translation_placeholders={"name": entry.title, "url": entry.data["url"]},
    )


@callback
def async_connected_securely(hass, entry):
    for kind in (MISMATCH, UNAVAILABLE):
        ir.async_delete_issue(hass, DOMAIN, issue_id(entry.entry_id, kind))
