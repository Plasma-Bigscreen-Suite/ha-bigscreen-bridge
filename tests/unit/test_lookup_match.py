"""Matching a spoken title with the names in a library."""

import pytest

from custom_components.bigscreen_bridge.lookup import match, normalise


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("  Dune:  Part Two! ", "dune part two"),
        ("STRASSE", "strasse"),
        ("Straße", "strasse"),
        ("\uff24\uff35\uff2e\uff25", "dune"),
        ("Spider-Man_2", "spider man 2"),
        ("?!", ""),
    ],
)
def test_normalise(text, expected):
    assert normalise(text) == expected


ITEMS = [("Dune: Part Two", 1), ("Alien", 2), ("Dune", 3), ("The Two Popes", 4), ("DUNE", 5), ("Dunes", 6)]


def test_exact_title_before_partial():
    assert match(ITEMS, "dune", 8) == [3, 5, 1]


def test_all_words_must_match():
    assert match(ITEMS, "two dune", 8) == [1]
    assert match(ITEMS, "dune three", 8) == []
    assert match(ITEMS, "...", 8) == []


def test_limit_keeps_library_order():
    assert match([(f"Star {i}", i) for i in range(9)], "star", 3) == [0, 1, 2]
    assert match(ITEMS, "dune", 2) == [3, 5]
