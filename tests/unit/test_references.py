"""Short-lived references: one use, one television, one user, five minutes."""

import itertools
import re

import pytest

from custom_components.bigscreen_bridge.references import MAX_SETS, TTL, References, Refused, Target

TV, OTHER_TV = "entry-1", "entry-2"
ANNA, BEN = "user-anna", "user-ben"


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def references(clock):
    numbers = itertools.count()
    return References(clock=clock, token=lambda: f"{next(numbers):022}")


def targets(*titles):
    return [Target("stremio", "movie", f"tt{i:07}", title, "movie", {}) for i, title in enumerate(titles)]


def refused(references, *args, **kwargs):
    with pytest.raises(Refused) as caught:
        references.redeem(*args, **kwargs)
    return caught.value.code


def test_issue_returns_refs_in_order(references):
    result_set, refs = references.issue(TV, ANNA, targets("One", "Two", "Three"))
    assert len({result_set, *refs}) == 4
    assert [references.redeem(ref, TV, ANNA).title for ref in refs] == ["One", "Two", "Three"]


def test_redeem_returns_the_target_once(references):
    (target,) = targets("One")
    _, (ref,) = references.issue(TV, ANNA, [target])
    assert references.redeem(ref, TV, ANNA) is target
    assert refused(references, ref, TV, ANNA) == "used"


def test_expired_after_300_seconds(references, clock):
    assert TTL == 300.0
    _, refs = references.issue(TV, ANNA, targets("One", "Two"))
    clock.now += 299.9
    references.redeem(refs[0], TV, ANNA)
    clock.now += 0.1
    assert refused(references, refs[1], TV, ANNA) == "expired"
    assert refused(references, refs[0], TV, ANNA) == "expired"


def test_wrong_tv(references):
    _, (ref,) = references.issue(TV, ANNA, targets("One"))
    assert refused(references, ref, OTHER_TV, ANNA) == "wrong_tv"
    assert references.redeem(ref, TV, ANNA)  # a refusal does not use it up


def test_wrong_user(references):
    _, (ref,) = references.issue(TV, ANNA, targets("One"))
    assert refused(references, ref, TV, BEN) == "wrong_user"
    assert references.redeem(ref, TV, ANNA)


def test_none_user_matches_only_none(references):
    _, (nobodys,) = references.issue(TV, None, targets("One"))
    _, (annas,) = references.issue(TV, ANNA, targets("One"))
    assert refused(references, nobodys, TV, ANNA) == "wrong_user"
    assert refused(references, annas, TV, None) == "wrong_user"
    assert references.redeem(nobodys, TV, None)


def test_from_tv_skips_the_user_check_but_not_the_tv(references):
    _, refs = references.issue(TV, ANNA, targets("One", "Two"))
    assert refused(references, refs[0], OTHER_TV, None, from_tv=True) == "wrong_tv"
    assert references.redeem(refs[0], TV, None, from_tv=True).title == "One"


def test_newer_lookup_retires_the_older_set(references):
    older, (ref,) = references.issue(TV, ANNA, targets("One"))
    references.issue(TV, ANNA, targets("Two"))
    assert refused(references, ref, TV, ANNA) == "superseded"
    assert references.listing(older, TV) == []


def test_another_users_lookup_retires_nothing(references):
    _, (ref,) = references.issue(TV, ANNA, targets("One"))
    references.issue(TV, BEN, targets("Two"))
    references.issue(OTHER_TV, ANNA, targets("Three"))
    assert references.redeem(ref, TV, ANNA).title == "One"


def test_other_refs_of_the_set_stay_valid(references):
    _, refs = references.issue(TV, ANNA, targets("One", "Two"))
    references.redeem(refs[1], TV, ANNA)
    assert references.redeem(refs[0], TV, ANNA).title == "One"


def test_unknown_reference(references, clock):
    assert refused(references, "x" * 22, TV, ANNA) == "unknown_reference"
    _, (ref,) = references.issue(TV, ANNA, targets("One"))
    # Kept for one more life after it expired, so "expired" can be told from "unknown".
    clock.now += 2 * TTL
    references.issue(TV, BEN, targets("Two"))
    assert refused(references, ref, TV, ANNA) == "unknown_reference"


def test_listing_keeps_order_and_drops_used(references, clock):
    result_set, refs = references.issue(TV, ANNA, targets("One", "Two", "Three"))
    references.redeem(refs[1], TV, ANNA)
    found = references.listing(result_set, TV)
    assert [(ref, target.title) for ref, target in found] == [(refs[0], "One"), (refs[2], "Three")]
    assert references.listing(result_set, OTHER_TV) == []
    assert references.listing("x" * 22, TV) == []
    assert references.remaining(result_set) == 300
    clock.now += 100.5
    assert references.remaining(result_set) == 199
    clock.now += TTL
    assert references.listing(result_set, TV) == []
    assert references.remaining(result_set) == references.remaining("x" * 22) == 0


def test_at_most_32_sets(references):
    assert MAX_SETS == 32
    refs = [references.issue(TV, f"user-{i}", targets("One"))[1][0] for i in range(33)]
    assert refused(references, refs[0], TV, "user-0") == "unknown_reference"
    assert references.redeem(refs[1], TV, "user-1")


def test_many_lookups_of_one_user_leave_the_references_of_another(references, clock):
    """A retired set only explains why an old reference is refused; it takes no room from one in use."""
    _, (bens,) = references.issue(TV, BEN, targets("One"))
    annas = []
    for _ in range(3 * MAX_SETS):
        clock.now += 1
        annas += references.issue(TV, ANNA, targets("Two"))[1]
    assert references.redeem(bens, TV, BEN).title == "One"
    assert references.redeem(annas[-1], TV, ANNA).title == "Two"
    # The latest of the retired ones are still explained, the oldest are forgotten.
    assert refused(references, annas[-2], TV, ANNA) == "superseded"
    assert refused(references, annas[1 - MAX_SETS], TV, ANNA) == "superseded"
    assert refused(references, annas[-MAX_SETS], TV, ANNA) == "unknown_reference"


def test_forget_drops_an_entrys_sets(references):
    _, (ref,) = references.issue(TV, ANNA, targets("One"))
    _, (other,) = references.issue(OTHER_TV, ANNA, targets("Two"))
    references.forget(TV)
    assert refused(references, ref, TV, ANNA) == "unknown_reference"
    assert references.redeem(other, OTHER_TV, ANNA)


def test_tokens_are_22_url_safe_characters():
    references = References()
    result_set, refs = references.issue(TV, ANNA, targets("One", "Two"))
    for token in (result_set, *refs):
        assert re.fullmatch(r"[A-Za-z0-9_-]{22}", token)


def test_neither_the_store_nor_a_refusal_shows_a_reference(references):
    _, (ref,) = references.issue(TV, ANNA, targets("One"))
    references.redeem(ref, TV, ANNA)
    with pytest.raises(Refused) as caught:
        references.redeem(ref, TV, ANNA)
    assert ref not in f"{references!r} {caught.value} {caught.value!r}"


def test_a_card_is_known_by_the_sets_of_its_references(references):
    _, refs = references.issue(TV, ANNA, targets("One", "Two"))
    references.shown(TV, "couchloom", "o-1", refs)
    references.shown(OTHER_TV, "couchloom", "o-1", refs)
    references.shown(TV, "facts", "o-2", [])  # nothing to choose on it
    references.shown(TV, "facts", "o-3", ["x" * 22])
    assert references.dead_cards(TV) == []
    references.issue(TV, BEN, targets("Three"))
    assert references.dead_cards(TV) == []
    references.issue(TV, ANNA, targets("Four"))
    assert references.dead_cards(TV) == ["o-1"]
    assert references.dead_cards(TV) == []  # once
    references.forget(OTHER_TV)
    assert references.dead_cards(OTHER_TV) == []


def test_a_card_of_a_forgotten_set_is_dead(references, clock):
    _, refs = references.issue(TV, ANNA, targets("One"))
    references.shown(TV, None, "o-1", refs)
    for number in range(MAX_SETS):
        references.issue(OTHER_TV, f"user-{number}", targets("One"))
    assert references.dead_cards(TV) == ["o-1"]
