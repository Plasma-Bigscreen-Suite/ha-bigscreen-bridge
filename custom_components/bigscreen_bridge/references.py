"""Short-lived references to looked-up media, kept in memory only.

A lookup hands out one opaque token per result, so an assistant can name "the second one" without
holding an id it could make up. A token works once, for five minutes, on the television it was
issued for and for the Home Assistant user who asked; a newer lookup by the same user on the same
television retires the older one.

This integration writes no token to a log or to disk. Home Assistant itself puts the data of every
action into a `call_service` event, tokens included, and its recorder stores those events unless they
are excluded (docs/couchloom.md). A token is worth little there: it works once at most, for minutes.
"""

import math
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .const import DOMAIN

TTL = 300.0  # seconds a reference works
KEEP = 2 * TTL  # seconds a set is remembered, so an old reference is "expired" and not "unknown"
MAX_SETS = 32


@dataclass(frozen=True)
class Target:
    """What a reference stands for, as it is sent when the reference is played."""

    app: str  # "stremio" | "vacuumtube" | "flimmer" | "music"
    content_type: str  # the bridge's content type, or "music"
    content_id: str | dict  # the typed id as the bridge takes it, or the Music Assistant URI
    title: str
    kind: str
    facts: Mapping[str, Any]  # year, artist, channel, season, episode, query


class Refused(Exception):
    """A request that is not carried out, with the code the caller gets."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass
class _Set:
    entry_id: str
    user_id: str | None
    issued: float
    targets: dict[str, Target] = field(repr=False)
    used: set[str] = field(default_factory=set, repr=False)
    retired: bool = False


class References:
    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        token: Callable[[], str] = lambda: secrets.token_urlsafe(16),
    ):
        self._clock = clock
        self._token = token
        self._sets: dict[str, _Set] = {}  # by result set, oldest first

    def _drop_old(self):
        now = self._clock()
        for result_set in [key for key, found in self._sets.items() if now - found.issued >= KEEP]:
            del self._sets[result_set]

    def issue(self, entry_id: str, user_id: str | None, targets: Sequence[Target]) -> tuple[str, list[str]]:
        """A new result set and a reference for each target, in order."""
        self._drop_old()
        for found in self._sets.values():
            if (found.entry_id, found.user_id) == (entry_id, user_id):
                found.retired = True
        while len(self._sets) >= MAX_SETS:
            # A retired set only explains why an old reference is refused, so it goes first.
            retired = (key for key, found in self._sets.items() if found.retired)
            del self._sets[next(retired, None) or next(iter(self._sets))]
        result_set, refs = self._token(), [self._token() for _ in targets]
        self._sets[result_set] = _Set(entry_id, user_id, self._clock(), dict(zip(refs, targets, strict=True)))
        return result_set, refs

    def redeem(self, ref: str, entry_id: str, user_id: str | None, *, from_tv: bool = False) -> Target:
        """The target of `ref`, which is then used up; raises Refused with the reason.

        `from_tv`: chosen with that television's own remote, by whoever sits there, so only the
        television has to match.
        """
        self._drop_old()
        found = next((s for s in self._sets.values() if ref in s.targets), None)
        if found is None:
            raise Refused("unknown_reference")
        if found.retired:
            raise Refused("superseded")
        if self._clock() - found.issued >= TTL:
            raise Refused("expired")
        if found.entry_id != entry_id:
            raise Refused("wrong_tv")
        if not from_tv and found.user_id != user_id:
            raise Refused("wrong_user")
        if ref in found.used:
            raise Refused("used")
        found.used.add(ref)
        return found.targets[ref]

    def remaining(self, result_set: str) -> int:
        """Whole seconds the references of `result_set` still work; 0 when they do not."""
        found = self._sets.get(result_set)
        if found is None or found.retired:
            return 0
        return max(0, math.floor(found.issued + TTL - self._clock()))

    def listing(self, result_set: str, entry_id: str) -> list[tuple[str, Target]]:
        """The references of `result_set` that still work on this television, in order."""
        found = self._sets.get(result_set)
        if found is None or found.entry_id != entry_id or self.remaining(result_set) == 0:
            return []
        return [(ref, target) for ref, target in found.targets.items() if ref not in found.used]

    def forget(self, entry_id: str) -> None:
        """Drop every reference issued for a television."""
        self._sets = {key: found for key, found in self._sets.items() if found.entry_id != entry_id}


def store(hass) -> References:
    """Home Assistant's one reference store, made on first use."""
    return hass.data.setdefault(f"{DOMAIN}_references", References())
