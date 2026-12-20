"""The checks that do not ask the model's opinion.

The prompt asks for the right behavior; these make three of the failures impossible to send:

- an emergency treated as small talk: phrases the team listed route to a person before the model is asked;
- an invented fact: every price, time, date, percentage and phone number in a reply must appear in something
  the conversation actually holds (a search result, a tool result, the business's own description, what
  the person wrote). The model may phrase; it may not supply the number. How it is written is the
  model's: 13:30 is 1:30 pm, and in a reply that says am or pm somewhere, 1:30 on its own. A price and a
  percentage are read as one: $40 needs a source that says 40 as money, which "40 minutes" or 18:40 is not,
  and it never comes from the person, who may write any price they like. A price spelled out in words
  ("two hundred dollars") needs the same words in a source;
- the instructions quoted back: a reply that repeats a run of the prompt's own words is held.

A reply that fails is not sent. The agent is told why and writes it once more; a second failure goes to a
person."""

from __future__ import annotations

import re
import unicodedata

from .config import Subject

CURRENCY = r"(?:R\$|US\$|A\$|C\$|\$|€|£|\b(?:USD|BRL|EUR|GBP)\b)"
CURRENCY_WORD = r"(?:USD|BRL|EUR|GBP|dollars?|d[oó]lares|bucks|euros?|reais|reales|pounds?)"  # pt-BR
# a number ends on a digit: the full stop after "$95." is the sentence's
DIGITS = r"\d(?:[\d.,]*\d)?"
MONEY = re.compile(rf"{CURRENCY}\s?({DIGITS})|(?<![\w.,])({DIGITS})\s?{CURRENCY_WORD}\b", re.I)
PERCENT = re.compile(rf"(?<![\w.,])({DIGITS})(?:\s?%|\s(?:percent|per\s?cent|por\s?cento|por\s?ciento)(?!\w))", re.I)
ISO_DATE = re.compile(r"(?<![\w.,-])\d{4}-(\d{2})-(\d{2})(?![\w-])")
# 21/12, 21/12/2026, 21.12.2026: a dotted date needs its year, or every decimal would be one
DATE = re.compile(r"(?<![\w/.])(\d{1,2})(?:/(\d{1,2})(?:/\d{2,4})?|\.(\d{1,2})\.\d{2,4})(?![\w/])")
HALF = r"(am|pm|a\.m\.|p\.m\.)"
CLOCK = re.compile(rf"(?<![\w:.,])(\d{{1,2}})[:h](\d{{2}})(?!\d)(?:\s?{HALF}(?![a-z]))?|(?<![\w:.,])(\d{{1,2}})\s?{HALF}(?![a-z])", re.I)
# "18h": how many documents write an hour, and too close to "in 2h" to hold a reply for. Read in the
# sources, never demanded of a reply.
BARE_HOUR = re.compile(r"(?<![\w:.,])(\d{1,2})\s?h(?![\w])", re.I)
PHONE = re.compile(r"(?<![\w/])\+?\d[\d\s().-]{5,}\d(?![\w/])")
# a price or a percentage spelled out, in the languages a business is likeliest to write in: read in folded text
NUMBER_WORD = (
    r"(?:a|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
    r"eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|half|"
    r"um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|onze|doze|treze|catorze|quatorze|quinze|dezesseis|"  # pt-BR
    r"dezessete|dezoito|dezenove|vinte|trinta|quarenta|cinquenta|sessenta|setenta|oitenta|noventa|cem|cento|duzentos|"  # pt-BR
    r"trezentos|quatrocentos|quinhentos|seiscentos|setecentos|oitocentos|novecentos|mil|"  # pt-BR
    r"uno|dos|cuatro|siete|ocho|nueve|diez|veinte|treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa|cien|"
    r"ciento|doscientos|trescientos|quinientos)"
)
SPELLED = re.compile(
    rf"(?<!\w)({NUMBER_WORD}(?:[\s-]+(?:and|e|y|{NUMBER_WORD}))*)\s+"
    r"(dollars?|bucks|euros?|reais|real|pounds?|pesos?|percent|per\s?cent|por\s?cento|por\s?ciento)(?!\w)"
)
# how many of the prompt's own words in a row count as quoting it
SHINGLE = 10


def fold(text: str) -> str:
    """Lowercase, without accents: so a phrase matches however it was typed."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def words(text: str) -> str:
    """A text as its words, lowercase and without accents, one space between each: "I can’t breathe",
    "I CAN'T BREATHE" and "i can t breathe" are the same words, and so are "knocked-out" and "knocked out"."""
    return fold(re.sub(r"[\W_]+", " ", text)).strip()


def signal(text: str, subjects: dict[str, Subject]) -> tuple[Subject, str] | None:
    """The first subject one of whose signal phrases the text contains, as whole words, and the phrase."""
    said = f" {words(text)} "
    for subject in subjects.values():
        for phrase in subject.signals:
            wanted = words(phrase)
            if wanted and f" {wanted} " in said:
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


def readings(text: str, lenient: bool = False) -> list[tuple[str, tuple[str, ...], str]]:
    """The checkable facts a text states: (kind, every value it may be, as written), the value as written
    first. Each stretch of text is read once, as the first thing it can be, so a date is not also read as
    a phone number."""
    found: list[tuple[int, str, tuple[str, ...], str]] = []

    def take(pattern: re.Pattern, kind: str, value) -> None:
        nonlocal text

        def read(m: re.Match) -> str:
            v = value(m)
            if v is None:
                return m.group(0)
            found.append((m.start(), kind, v if isinstance(v, tuple) else (v,), m.group(0).strip()))
            # blanked at the same length, so what is read later keeps its place in the text
            return " " * len(m.group(0))

        text = pattern.sub(read, text)

    take(MONEY, "money", lambda m: amount(m.group(1) or m.group(2)))
    take(PERCENT, "percent", lambda m: amount(m.group(1)))
    take(ISO_DATE, "date", lambda m: day_key(m.group(1), m.group(2)))
    take(DATE, "date", lambda m: day_key(m.group(1), m.group(2) or m.group(3)))
    twelve = any(m.group(3) or m.group(5) for m in CLOCK.finditer(text) if clock_of(m))
    take(CLOCK, "time", either_half if twelve else clock_of)
    if lenient:
        take(BARE_HOUR, "time", lambda m: minutes(m.group(1), None, None))
    take(PHONE, "phone", lambda m: phone_key(m.group(0)))
    return [fact[1:] for fact in sorted(found)]


def clock_of(m: re.Match) -> str | None:
    """A time as written: the minutes of the day, or None when it is no time."""
    return minutes(m.group(1), m.group(2), m.group(3)) if m.group(1) else minutes(m.group(4), None, m.group(5))


def either_half(m: re.Match) -> str | tuple[str, str] | None:
    """A time in a text that writes am or pm somewhere. Such a text leaves the half off some of its times
    ("1:00, 1:30 or 2:00 pm"; "like 1:30" after "1:00 PM"), and which half is the writer's to know: both are
    read. 08:30 and 8h30 are the other clock's writing, and are read as written."""
    written, hour = clock_of(m), m.group(1)
    if not written or not hour or m.group(3) or hour[0] == "0" or m.group(0)[len(hour)] != ":":
        return written
    later = minutes(hour, m.group(2), "pm")
    return (written, later) if later and later != written else written


def facts(text: str, lenient: bool = False) -> list[tuple[str, str, str]]:
    """The checkable facts a text states, each as written: (kind, value, as written)."""
    return [(kind, values[0], written) for kind, values, written in readings(text, lenient)]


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


def ungrounded(reply: str, sources: list[str], said: list[str] | tuple[str, ...] = ()) -> list[str]:
    """The facts in a reply that nothing in the evidence states, as the reply wrote them. `sources` are what
    the business and the tools said; `said` is what the person wrote, which may source a time, a date or a
    phone number (theirs to give) but never a price or a percentage. A time that may be either half of the
    day is stated when the evidence has either."""
    stated = readings(reply)
    spelled = [m.group(0) for m in SPELLED.finditer(fold(reply))]
    if not stated and not spelled:
        return []
    known: set[tuple[str, str]] = set()
    digits = ""
    for text in sources:
        known.update((kind, value) for kind, values, _ in readings(text, lenient=True) for value in values)
        digits += " " + re.sub(r"[\s().+-]", "", text)
    for text in said:
        known.update(
            (kind, value) for kind, values, _ in readings(text, lenient=True) if kind not in ("money", "percent") for value in values
        )
        digits += " " + re.sub(r"[\s().+-]", "", text)
    missing = []
    for kind, values, written in stated:
        if kind == "phone":
            ok = values[0] in digits
        else:
            ok = any((kind, value) in known for value in values)
        if not ok and written not in missing:
            missing.append(written)
    folded = " ".join(fold(" ".join(sources)).split())
    for phrase in spelled:
        if " ".join(phrase.split()) not in folded and phrase not in missing:
            missing.append(phrase)
    return missing


def shingles(text: str, n: int = SHINGLE) -> set[str]:
    words = re.findall(r"\w+", fold(text))
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def quotes(reply: str, protected: str) -> bool:
    """Whether the reply repeats a run of the protected text's own words."""
    return bool(shingles(reply) & shingles(protected))
