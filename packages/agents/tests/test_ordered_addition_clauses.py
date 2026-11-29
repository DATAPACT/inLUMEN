"""_ordered_addition_clauses gives the same result as the old regular expression.

The old expression (CodeQL py/polynomial-redos) is kept here as the reference.
The guardrail normalises the user message with " ".join(message.lower().split())
before the search, so the comparison uses text normalised the same way.
"""

import random
import re
import time

from inlumen.design.guardrails import _ordered_addition_clauses

OLD_CLAUSES = re.compile(
    r"\b(add(?:ing)?|insert(?:ing)?|followed by)\s+([^,;.!?]+?)"
    r"\s+(?:after|before)\s+[^,;.!?]+"
)


def normalise(message):
    return " ".join(str(message or "").lower().split())


def test_known_messages():
    for message, expected in (
        ("add cleaning after loading and add scoring before export", [("add", "cleaning")]),
        ("add cleaning after loading, add scoring before export", [("add", "cleaning"), ("add", "scoring")]),
        ("adding a filter after the reader; inserting a join before the writer",
         [("adding", "a filter"), ("inserting", "a join")]),
        ("extend: followed by validation after parsing.", [("followed by", "validation")]),
        ("add x after y after z", [("add", "x")]),
        ("add after x", []),
        ("add x after", []),
        ("add x after ,y", []),
        ("address x after y", []),
        ("readd x after y", []),
        ("add add add x before y", [("add", "add add x")]),
        ("add x afterwards y", []),
        ("", []),
    ):
        text = normalise(message)
        assert _ordered_addition_clauses(text) == expected, message
        assert OLD_CLAUSES.findall(text) == expected, message


def test_matches_the_old_expression_on_random_messages():
    pieces = [
        "add", "adding", "insert", "inserting", "followed", "by", "followed by",
        "after", "before", "afterwards", "x", "data", "the", "é", "_", "1",
        ",", ";", ".", "!", "?", " ", "  ", "\t", "\n", "a", "d", "in", "sert",
    ]
    rng = random.Random(20261129)
    for _ in range(30000):
        message = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 16)))
        text = normalise(message)
        assert _ordered_addition_clauses(text) == OLD_CLAUSES.findall(text), repr(message)
    for _ in range(3000):
        message = " ".join(rng.choice(pieces) for _ in range(rng.randint(0, 60)))
        text = normalise(message)
        assert _ordered_addition_clauses(text) == OLD_CLAUSES.findall(text), repr(message)


def test_long_repeated_keyword_is_fast():
    for text in (
        " ".join(["add"] * 40000),
        " ".join(["add x"] * 20000) + " after",
        " ".join(["followed by"] * 20000),
    ):
        started = time.perf_counter()
        assert _ordered_addition_clauses(text) == []
        assert time.perf_counter() - started < 0.5
