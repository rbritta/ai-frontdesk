"""A number as someone outside the desk wrote it: the length a request states, the draft a line of the team's
names, the person on the command line, the appointment a tool is asked for.

`str.isdigit` followed by `int` is not the check it looks like. `isdigit` says yes to "²", which `int` refuses;
`int` gives up on a number of more than 4300 digits; and a number of twenty digits, which both take, is one
SQLite does not. Each of the three was an exception where an answer was owed."""

from __future__ import annotations

# as many digits as always fit the INTEGER a store keeps a number in, and far more than anything here counts
MOST_DIGITS = 18


def whole(text: str) -> int | None:
    """The whole number a text is, or None when it is not one: something else than digits in it, none at all,
    or more of them than any number here has."""
    return int(text) if text.isdecimal() and len(text) <= MOST_DIGITS else None


def past(text: str) -> bool:
    """Whether a text is digits alone and more of them than any number here has: a number, and nobody's."""
    return text.isdecimal() and len(text) > MOST_DIGITS
