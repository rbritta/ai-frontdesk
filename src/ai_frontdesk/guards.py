"""The checks that do not ask the model's opinion.

The prompt asks for the right behavior; these make three of the failures impossible to send:

- an emergency treated as small talk: phrases the team listed route to a person before the model is asked;
- an invented fact: every price, time, date, percentage and phone number in a reply must appear in something
  the conversation actually holds (a search result, a tool result, the business's own description, what
  the person wrote). The model may phrase; it may not supply the number;
- the instructions quoted back: a reply that repeats a run of the prompt's own words is held.

A reply that fails is not sent. The agent is told why and writes it once more; a second failure goes to a
person."""

from __future__ import annotations

import re
import unicodedata

from .config import Subject

CURRENCY = r"(?:R\$|US\$|A\$|C\$|\$|€|£)"
CURRENCY_WORD = r"(?:USD|BRL|EUR|GBP|dollars?|euros?|reais|pounds?)"
# a number ends on a digit: the full stop after "$95." is the sentence's
DIGITS = r"\d(?:[\d.,]*\d)?"
MONEY = re.compile(rf"{CURRENCY}\s?({DIGITS})|(?<![\w.,])({DIGITS})\s?{CURRENCY_WORD}\b", re.I)
PERCENT = re.compile(rf"(?<![\w.,])({DIGITS})\s?%")
ISO_DATE = re.compile(r"(?<![\w.,-])\d{4}-(\d{2})-(\d{2})(?![\w-])")
# 21/12, 21/12/2026, 21.12.2026: a dotted date needs its year, or every decimal would be one
DATE = re.compile(r"(?<![\w/.])(\d{1,2})(?:/(\d{1,2})(?:/\d{2,4})?|\.(\d{1,2})\.\d{2,4})(?![\w/])")
HALF = r"(am|pm|a\.m\.|p\.m\.)"
CLOCK = re.compile(rf"(?<![\w:.,])(\d{{1,2}})[:h](\d{{2}})(?!\d)(?:\s?{HALF}(?![a-z]))?|(?<![\w:.,])(\d{{1,2}})\s?{HALF}(?![a-z])", re.I)
# "18h": how many documents write an hour, and too close to "in 2h" to hold a reply for. Read in the
# sources, never demanded of a reply.
BARE_HOUR = re.compile(r"(?<![\w:.,])(\d{1,2})\s?h(?![\w])", re.I)
PHONE = re.compile(r"(?<![\w/])\+?\d[\d\s().-]{5,}\d(?![\w/])")
NUMBER = re.compile(r"\d[\d.,]*")
# how many of the prompt's own words in a row count as quoting it
SHINGLE = 10


def fold(text: str) -> str:
    """Lowercase, without accents: so a phrase matches however it was typed."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def signal(text: str, subjects: dict[str, Subject]) -> tuple[Subject, str] | None:
    """The first subject one of whose signal phrases the text contains, and the phrase."""
    folded = fold(text)
    for subject in subjects.values():
        for phrase in subject.signals:
            if re.search(r"(?<!\w)" + re.escape(fold(phrase)) + r"(?!\w)", folded):
                return subject, phrase
    return None


def amount(digits: str) -> str | None:
    """A written number as one value: 1,500.00 and 1.500,00 and 1500 are the same amount."""
    s = digits.strip(".,")
    if not s or not s[0].isdigit():
        return None
    seps = {c for c in s if c in ".,"}
    whole, frac = s, ""
    if len(seps) == 2:
        # both kinds: the last one written is the decimal mark
        cut = max(s.rfind(","), s.rfind("."))
        whole, frac = s[:cut], s[cut + 1 :]
    elif seps:
        groups = s.split(seps.pop())
        # one kind, in groups of three: thousands (1.500, 1,500,000). Otherwise what follows the last is decimals
        if not all(len(g) == 3 for g in groups[1:]):
            whole, frac = "".join(groups[:-1]), groups[-1]
    whole = re.sub(r"[.,]", "", whole)
    if not whole.isdigit() or (frac and not frac.isdigit()):
        return None
    return f"{float(f'{whole}.{frac or 0}'):.2f}"


def minutes(hour: str, minute: str | None, half: str | None) -> str | None:
    h, m = int(hour), int(minute or 0)
    if half:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if half.lower().startswith("p") else 0)
    if h > 24 or m > 59 or (h == 24 and m):
        return None
    return str((h % 24) * 60 + m)


def facts(text: str, lenient: bool = False) -> list[tuple[str, str, str]]:
    """The checkable facts a text states: (kind, value, as written). Each stretch of text is read once, as
    the first thing it can be, so a date is not also read as a phone number."""
    found: list[tuple[int, str, str, str]] = []

    def take(pattern: re.Pattern, kind: str, value) -> None:
        nonlocal text

        def read(m: re.Match) -> str:
            v = value(m)
            if v is None:
                return m.group(0)
            found.append((m.start(), kind, v, m.group(0).strip()))
            # blanked at the same length, so what is read later keeps its place in the text
            return " " * len(m.group(0))

        text = pattern.sub(read, text)

    take(MONEY, "money", lambda m: amount(m.group(1) or m.group(2)))
    take(PERCENT, "percent", lambda m: amount(m.group(1)))
    take(ISO_DATE, "date", lambda m: day_key(m.group(1), m.group(2)))
    take(DATE, "date", lambda m: day_key(m.group(1), m.group(2) or m.group(3)))
    take(CLOCK, "time", lambda m: minutes(m.group(1), m.group(2), m.group(3)) if m.group(1) else minutes(m.group(4), None, m.group(5)))
    if lenient:
        take(BARE_HOUR, "time", lambda m: minutes(m.group(1), None, None))
    take(PHONE, "phone", lambda m: phone_key(m.group(0)))
    return [fact[1:] for fact in sorted(found)]


def day_key(a: str, b: str) -> str | None:
    """A day and a month, whichever comes first: 21/12 and 12/21 and 2026-12-21 are one date. Telling
    3/4 from 4/3 is beyond a check that knows no locale, so it does not try."""
    low, high = sorted((int(a), int(b)))
    if not (1 <= low <= 12 and 1 <= high <= 31):
        return None
    return f"{low}-{high}"


def phone_key(written: str) -> str | None:
    digits = re.sub(r"\D", "", written)
    return digits if 7 <= len(digits) <= 15 else None


def ungrounded(reply: str, evidence: list[str]) -> list[str]:
    """The facts in a reply that nothing in the evidence states, as the reply wrote them."""
    stated = facts(reply)
    if not stated:
        return []
    known: set[tuple[str, str]] = set()
    numbers: set[str] = set()
    digits = ""
    for text in evidence:
        known.update((kind, value) for kind, value, _ in facts(text, lenient=True))
        numbers.update(n for n in map(amount, NUMBER.findall(text)) if n)
        digits += " " + re.sub(r"[\s().+-]", "", text)
    missing = []
    for kind, value, written in stated:
        if kind in ("money", "percent"):
            ok = value in numbers
        elif kind == "phone":
            ok = value in digits
        else:
            ok = (kind, value) in known
        if not ok and written not in missing:
            missing.append(written)
    return missing


def shingles(text: str, n: int = SHINGLE) -> set[str]:
    words = re.findall(r"\w+", fold(text))
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def quotes(reply: str, protected: str) -> bool:
    """Whether the reply repeats a run of the protected text's own words."""
    return bool(shingles(reply) & shingles(protected))
