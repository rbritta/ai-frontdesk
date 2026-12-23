"""The checks that do not ask the model's opinion.

The prompt asks for the right behavior; these make three of the failures impossible to send:

- an emergency treated as small talk: phrases the team listed route to a person before the model is asked;
- an invented fact: every price, time, date, percentage, phone number and number above ten in a reply must
  appear in something the conversation actually holds (a search result, a tool result, the business's own
  description, what the person wrote). The model may phrase; it may not supply the number. How it is
  written is the model's: 13:30 is 1:30 pm, and in a reply that says am or pm somewhere, 1:30 on its own;
  "at 7" and "at seven" are 7 in either half; "from 3" with no end of the range after it is that hour or the
  plain number 3, whichever the evidence has; "December 24" is 24/12. A price and a
  percentage are read as one: $40 needs a source that says 40 as money, which "40 minutes" or 18:40 is not,
  and it never comes from the person, who may write any price they like. A number after a word that
  prices ("costs 150") is a price, one spelled out ("sixty dollars") is its amount, and a discount ("20 off")
  is money or a percentage. Any other number above ten ("a root canal is 450") needs the same number
  somewhere in what the business or a tool wrote: "is it 150 for me too?" is how a price is fished for, so
  the person's own number is repeated only where the reply says it counts time or people ("a 12-year-old"),
  or is a day or a year ("the 24th", "in 2019"). A number is read with what is written onto it: both ends
  of a range ("$80-120", "open 8-20"), "3k" and "3 mil" as 3000, "12x" as 12;  # pt-BR
- a dose or a medicine: "400 mg", "every 8 hours", and the words the business lists (`sourced_terms`, its
  medicines and diagnoses) need a source that says them, and never come from the person;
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
# thousands as a chat writes them, on a price or a plain number: "3k", "1.2k", "3 mil"
THOUSANDS = r"(?:k|\s?mil)(?!\w)"
# where a plain number starts: after nothing that makes it part of something else, or after the dash of a range,
# whose second number is as much a fact as its first ("open 8-20", "30-45 minutes")
ALONE = r"(?:(?<![\w.,/:+$€£-])|(?<=\d[-–—]))"
MONEY = re.compile(
    rf"{CURRENCY}\s?({DIGITS}(?:{THOUSANDS})?)|(?<![\w.,])({DIGITS}(?:{THOUSANDS})?)\s?{CURRENCY_WORD}\b"
    rf"|(?<![\w.,])({DIGITS})\s?(?:€|£|\$)(?![\w$])",
    re.I,
)
PERCENT = re.compile(rf"(?<![\w.,])({DIGITS})(?:\s?%|\s(?:percent|per\s?cent|por\s?cento|por\s?ciento)(?!\w))", re.I)
ISO_DATE = re.compile(r"(?<![\w.,-])\d{4}-(\d{2})-(\d{2})(?![\w-])")
# 21/12, 21/12/2026, 21.12.2026: a dotted date needs its year, or every decimal would be one
DATE = re.compile(r"(?<![\w/.])(\d{1,2})(?:/(\d{1,2})(?:/\d{2,4})?|\.(\d{1,2})\.\d{2,4})(?![\w/])")
HALF = r"(am|pm|a\.m\.|p\.m\.)"
# 13:30, 9h30, and 7.30 when am or pm follows it: a dotted time without its half is a decimal
CLOCK = re.compile(
    rf"(?<![\w:.,])(\d{{1,2}})(?:[:h]|\.(?=\d{{2}}\s?(?:am|pm|a\.m\.|p\.m\.)))(\d{{2}})(?!\d)(?:\s?{HALF}(?![a-z]))?"
    rf"|(?<![\w:.,])(\d{{1,2}})\s?{HALF}(?![a-z])",
    re.I,
)
# an hour said after the word that places it, in digits or in words, in English, Portuguese or Spanish: "at 7",
# "at 9h", "until six". What may follow is what follows a time, so "at 7 people" and "at one point" are not read
PLACES = (
    r"at|by|until|till|til|to|from|after|before|às|as|das|até|ate|desde|a\s+partir\s+das?|depois\s+das?|antes\s+das?|"  # pt-BR
    r"entre|a\s+las|de\s+las|hasta(?:\s+las?)?|desde\s+las?"  # pt-BR
)
AFTER = (
    r"\s*(?:$|[.,;:!?)\]–—-]|(?:and|or|on|to|until|till|with|for|sharp|tomorrow|today|tonight|this|next|in\s+the|every|"
    r"e|ou|no|na|nos|nas|aos?|com|para|pra|até|às|as|hoje|amanhã|amanha|em\s+ponto|da|de|do|"  # pt-BR
    r"y|o|con|hasta|mañana|manana|hoy)(?!\w))"
)
FOLLOWS = rf"(?={AFTER})"
HOUR_WORDS = {
    **dict.fromkeys(("one", "uma", "una"), 1),  # pt-BR
    **dict.fromkeys(("two", "duas", "dos"), 2),
    **dict.fromkeys(("three", "tres", "três"), 3),  # pt-BR
    **dict.fromkeys(("four", "quatro", "cuatro"), 4),
    **dict.fromkeys(("five", "cinco"), 5),
    **dict.fromkeys(("six", "seis"), 6),
    **dict.fromkeys(("seven", "sete", "siete"), 7),
    **dict.fromkeys(("eight", "oito", "ocho"), 8),
    **dict.fromkeys(("nine", "nove", "nueve"), 9),
    **dict.fromkeys(("ten", "dez", "diez"), 10),
    **dict.fromkeys(("eleven", "onze", "once"), 11),
    **dict.fromkeys(("twelve", "doze", "doce"), 12),
}
SAYS_HOUR = r"\s?(?:h|hs|hrs?|horas?|o['’]?clock)(?!\w)"  # pt-BR
AT_HOUR = re.compile(rf"(?<!\w)(?:{PLACES})\s+(\d{{1,2}}|{'|'.join(HOUR_WORDS)})(?:{SAYS_HOUR}{FOLLOWS}?|{FOLLOWS})", re.I)
# "from 2 to 3 weeks": a count. A second number that nothing reads as an hour says the first is none either
COUNT_AFTER = re.compile(
    rf"\s*(?:to|until|till|til|and|or|a|e|ou|às|as|até|ate|y|o|hasta)\s+(?:\d{{1,2}}|{'|'.join(HOUR_WORDS)})(?!\w)"  # pt-BR
    rf"(?!{SAYS_HOUR})(?!{AFTER})",
    re.I,
)
# "from" starts a range. With no end after it ("we see children from 3") it says where something starts, and
# that is an age or an amount as often as an hour: read as either, when the reply does not say which
FROM = re.compile(r"(?:from|desde)\s", re.I)
GOES_ON = re.compile(r"\s*(?:(?:to|until|till|til|a|às|as|até|ate|hasta)(?!\w)|[-–—])", re.I)  # pt-BR
NOON = re.compile(r"(?<!\w)(noon|midday|meio[- ]dia|mediod[ií]a|midnight|meia[- ]noite|medianoche)(?!\w)", re.I)  # pt-BR
# "18h": how many documents write an hour, and too close to "in 2h" to hold a reply for. Read in the
# sources, never demanded of a reply.
BARE_HOUR = re.compile(r"(?<![\w:.,])(\d{1,2})\s?h(?![\w])", re.I)
PHONE = re.compile(r"(?<![\w/(])(?:\(\s?)?\+?\d[\d\s().-]{5,}\d(?![\w/])")
# what a phone number is written with between its digits
IN_A_PHONE = r"[\s().+-]{0,3}"
# a dose: an amount of a medicine, or how often to take it. Read before any other number
DOSE_UNITS = {
    "mg": "mg",
    "mcg": "mcg",
    "µg": "mcg",
    "ml": "ml",
    "drops": "drops",
    "drop": "drops",
    "gotas": "drops",  # pt-BR
    "gota": "drops",  # pt-BR
    "tablets": "tablets",
    "tablet": "tablets",
    "pills": "tablets",
    "pill": "tablets",
    "comprimidos": "tablets",  # pt-BR
    "comprimido": "tablets",  # pt-BR
    "capsules": "capsules",
    "capsule": "capsules",
    "cápsulas": "capsules",  # pt-BR
    "cápsula": "capsules",  # pt-BR
}
DOSE = re.compile(rf"(?<![\w.,])({DIGITS})\s?({'|'.join(sorted(DOSE_UNITS, key=len, reverse=True))})(?!\w)", re.I)
EVERY = re.compile(
    r"(?<!\w)(?:(?:every|a\s+cada|cada)\s+(\d{1,2})|de\s+(\d{1,2})\s+em\s+\d{1,2})\s?(?:hours?|hrs?|h|horas?)(?!\w)",  # pt-BR
    re.I,
)
# a date by its month's name: "December 24", "March 5th", "24 de dezembro", "5th of March"
MONTHS = (
    ("january", "janeiro", "enero"),
    ("february", "fevereiro", "febrero"),
    ("march", "marco", "março", "marzo"),  # pt-BR
    ("april", "abril"),
    ("may", "maio", "mayo"),
    ("june", "junho", "junio"),
    ("july", "julho", "julio"),
    ("august", "agosto"),
    ("september", "setembro", "septiembre"),
    ("october", "outubro", "octubre"),
    ("november", "novembro", "noviembre"),
    ("december", "dezembro", "diciembre"),
)
MONTH_OF = {name: i + 1 for i, names in enumerate(MONTHS) for name in names}
_MONTH = "|".join(MONTH_OF)
MONTH_DATE = re.compile(
    rf"(?<!\w)(?:({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\w|[:.,]\d)|(\d{{1,2}})(?:st|nd|rd|th|º|ª)?\s+(?:de\s+|of\s+)?({_MONTH}))(?!\w)"
    # its year is part of it, and is not compared: "March 3, 2026", "3 de março de 2026"  # pt-BR
    r"(?:,?\s+(?:de\s+|of\s+)?(?:19|20)\d{2}(?![\w/:]|[.,]\d))?",
    re.I,
)
# a day of the month on its own, and a year: part of a date, and the person's to name as a date is
ORDINAL = re.compile(rf"{ALONE}(\d{{1,2}})(?:st|nd|rd|th|º|ª)(?!\w)", re.I)
DAY = re.compile(r"(?<!\w)(?:dia|día)\s+(\d{1,2})(?![\w/:]|[.,]\d)", re.I)  # pt-BR
YEAR = re.compile(r"(?<!\w)(?:in|since|em|en)\s+((?:19|20)\d{2})(?![\w/:-]|[.,]\d)", re.I)
# half off, half price: a percentage in words
HALF_OFF = re.compile(
    r"(?<!\w)(?:half[- ]off|half[- ]price|half\s+the\s+price|pela\s+metade|metade\s+do\s+(?:pre[cç]o|valor)|a\s+mitad\s+de\s+precio)(?!\w)",  # pt-BR
    re.I,
)  # pt-BR
# what a number counts, when it counts something other than money or the hour. A span of time, people, visits:
# the person's to say as much as the business's ("my son is 12 years old", "we are 11 people")
SPANS = (
    r"minutes?|mins?|hours?|hrs?|h|days?|weeks?|months?|years?|people|persons?|patients?|visits?|sessions?|times|"
    r"dias?|horas?|semanas?|meses|m[eê]s|anos?|pessoas?|pacientes?|sess[õo]es|sess[ãa]o|consultas?|minutos?|"  # pt-BR
    r"d[ií]as|a[nñ]os|personas"  # pt-BR
)
# and a percentage or payments, which only the business says
UNITS = rf"%|percent|per\s?cent|por\s?cento|instal+ments?|payments?|x|parcelas?|vezes|cuotas|{SPANS}"  # pt-BR
# a discount that does not say what it is of: "20 off", "desconto de 20". Money or a percentage, and whichever  # pt-BR
# it is, a source has to say it
OFF = re.compile(
    rf"{ALONE}({DIGITS})\s+(?:off(?![\w-])|de\s+desconto(?!\w)|de\s+descuento(?!\w))"  # pt-BR
    rf"|(?<!\w)(?:discount\s+of|desconto\s+de|descuento\s+del?)\s+({DIGITS})(?![\w%:/]|[.,]\d|\s?(?:{UNITS})(?!\w))",  # pt-BR
    re.I,
)
# a number after a word that prices: "costs 150", "is priced at 90", "fica 150", "sai por 80", "cuesta 40"  # pt-BR
PRICES = (
    r"costs?|costing|priced|prices?|fees?|charges?|charged|pay|paid|payable|total|totals|"
    r"custa|custam|custar|fica|ficam|sai|saem|valor|pre[cç]o|cobra|cobramos|cobram|cuesta|cuestan|precio|vale"  # pt-BR
)
FILLERS = (
    r"is|are|of|at|from|for|around|about|only|just|roughly|approximately|under|"
    r"é|e|de|do|da|em|por|a|apenas|s[oó]|uns|umas|cerca\s+de|aprox\w*|mais\s+de|menos\s+de|a\s+partir\s+de|desde|es|son|unos"  # pt-BR
)
# the space before the number is read in one place: with "\s*" on both sides of an optional colon, a pricing
# word and a long run of spaces took the square of the run to give up
PRICED = re.compile(
    rf"(?<!\w)(?:{PRICES})(?:\s+(?:{FILLERS}))*\s*(?:[:~]\s*)?({DIGITS}(?:{THOUSANDS})?)(?![\w%:/]|[.,]\d|\s?(?:{UNITS})(?!\w))", re.I
)
# the end of a range that began as money is money: "$80-120"
MONEY_TO = re.compile(rf"{CURRENCY}\s?{DIGITS}\s?[-–—]\s?({DIGITS}(?:{THOUSANDS})?)(?![\w%:/-]|[.,]\d|\s?(?:{UNITS})(?!\w))", re.I)
# any other number: above ten it is a fact as much as a price is ("a root canal is 450"); ten and below
# counts things ("3 dentists", "2 appointments") too often to hold a reply for
# "12x" is twelve payments, and the x is part of how it is written
NUMBER = re.compile(rf"{ALONE}({DIGITS}(?:{THOUSANDS})?)(?:x(?!\w))?(?![\w/:]|[.,]\d)", re.I)
# every number a text writes, for what a plain number in a reply is checked against
WRITTEN = re.compile(rf"{DIGITS}(?:{THOUSANDS})?", re.I)
COUNTS = 10
# the same number where the reply says it counts time or people ("for a 12-year-old", "in 25 minutes"): it may
# repeat the person. One that stands alone ("is 150", "12 payments") may be a price, and is the business's to say
# and what the first number of a range counts is said after its second: "30-45 minutes"
TO = r"(?:\s?[-–—]\s?\d[\d.,]*)?[\s-]"
COUNT = re.compile(rf"{ALONE}({DIGITS})(?={TO}(?:{SPANS})(?!\w))", re.I)
# "within 24 hours" is within a day, and "48 hours" is two: a count of ten or less, said in hours
DAYS_IN_HOURS = re.compile(rf"{ALONE}(\d{{2,3}})(?={TO}(?:hours?|hrs?|horas?)(?!\w))", re.I)  # pt-BR
# a price or a percentage spelled out, in the languages a business is likeliest to write in: read in folded text
NUMBER_WORDS = frozenset(
    (
        "a one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
        "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million half "
        "um uma dois duas tres quatro cinco seis sete oito nove dez onze doze treze catorze quatorze quinze dezesseis "  # pt-BR
        "dezessete dezoito dezenove vinte trinta quarenta cinquenta sessenta setenta oitenta noventa cem cento duzentos "  # pt-BR
        "trezentos quatrocentos quinhentos seiscentos setecentos oitocentos novecentos mil "  # pt-BR
        "uno dos cuatro siete ocho nueve diez veinte treinta cuarenta cincuenta sesenta setenta ochenta noventa cien "
        "ciento doscientos trescientos quinientos"
    ).split()
)
# what joins the words of one number: "two hundred and fifty", "cento e vinte"
JOINS = frozenset(("and", "e", "y"))
WORD = re.compile(r"\w+")
BETWEEN = re.compile(r"[\s-]+")
SPELLED_UNIT = re.compile(r"(?:dollars?|bucks|euros?|reais|real|pounds?|pesos?|percent|per\s?cent|por\s?cento|por\s?ciento)(?!\w)")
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
    # "3k" and "3 mil" are 3000
    times = 1000 if s[-1] in "kKlL" else 1
    s = s.rstrip("kKmMiIlL ")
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
    return f"{float(f'{whole}.{frac or 0}') * times:.2f}"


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

    def take(pattern: re.Pattern, kind: str, value, part: int = 0) -> None:
        """Read what a pattern finds. `part` is the group that is the fact, when the match also holds what
        says it is one ("dia 24", the "$80-" before "120"): the rest stays to be read as what it is."""  # pt-BR
        nonlocal text

        def read(m: re.Match) -> str:
            v = value(m)
            if v is None:
                return m.group(0)
            found.append((m.start(part), kind, v if isinstance(v, tuple) else (v,), m.group(part).strip()))
            # blanked at the same length, so what is read later keeps its place in the text
            before, after = m.start(part) - m.start(), m.end(part) - m.start()
            return m.group(0)[:before] + " " * (after - before) + m.group(0)[after:]

        text = pattern.sub(read, text)

    take(DOSE, "dose", lambda m: f"{amount(m.group(1))} {DOSE_UNITS[m.group(2).lower()]}" if amount(m.group(1)) else None)
    take(EVERY, "dose", lambda m: f"every {int(m.group(1) or m.group(2))} h")
    take(MONEY_TO, "money", lambda m: amount(m.group(1)), part=1)
    take(MONEY, "money", lambda m: amount(m.group(1) or m.group(2) or m.group(3)))
    take(PERCENT, "percent", lambda m: amount(m.group(1)))
    take(HALF_OFF, "percent", lambda m: "50.00")
    take(OFF, "discount", lambda m: amount(m.group(1) or m.group(2)))
    take(ISO_DATE, "date", lambda m: day_key(m.group(1), m.group(2)))
    take(DATE, "date", lambda m: day_key(m.group(1), m.group(2) or m.group(3)))
    take(MONTH_DATE, "date", month_date)
    twelve = any(m.group(3) or m.group(5) for m in CLOCK.finditer(text) if clock_of(m))
    take(CLOCK, "time", either_half if twelve else clock_of)
    if not lenient:
        take(AT_HOUR, "floor", floor)
    take(AT_HOUR, "time", lambda m: None if COUNT_AFTER.match(m.string, m.end()) else hour_of(m.group(1)))
    take(NOON, "time", lambda m: "0" if fold(m.group(1)).startswith(("midn", "meia", "medianoche")) else "720")
    if lenient:
        take(BARE_HOUR, "time", lambda m: minutes(m.group(1), None, None))
    take(PHONE, "phone", lambda m: phone_key(m.group(0)))
    take(PRICED, "money", lambda m: amount(m.group(1)))
    text = DAYS_IN_HOURS.sub(lambda m: m.group(0) if int(m.group(1)) % 24 or int(m.group(1)) > 24 * COUNTS else " " * len(m.group(0)), text)
    # in the evidence a plain number is read whatever its size: it is what "from 3" may be the floor of
    plain = (lambda m: amount(m.group(1))) if lenient else counted
    for dated, part in ((ORDINAL, 0), (DAY, 1), (YEAR, 1)):
        take(dated, "count", plain, part)
    take(COUNT, "count", plain)
    take(NUMBER, "number", plain)
    return [fact[1:] for fact in sorted(found)]


def month_date(m: re.Match) -> str | None:
    month, day = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
    if month == "may":
        return None  # the verb ("you may 2 ..."): the month is written May
    return day_key(str(MONTH_OF[fold(month)]), day)


def floor(m: re.Match) -> tuple[str, ...] | None:
    """An hour after "from" with nothing that says it is an hour: no "h" or "o'clock" on it, and no end of the
    range after it. The number it may be instead, and then the hours."""
    if m.end() > m.end(1) or not FROM.match(m.group(0)) or GOES_ON.match(m.string, m.end()) or COUNT_AFTER.match(m.string, m.end()):
        return None
    hours, written = hour_of(m.group(1)), m.group(1).lower()
    number = written if written.isdigit() else HOUR_WORDS.get(written, HOUR_WORDS.get(fold(written)))
    return (f"{float(number):.2f}", *hours) if hours and number is not None else None


def hour_of(written: str) -> tuple[str, ...] | None:
    """An hour said on its own, in digits or words: either half of the day, as a person means it."""
    hour = int(written) if written.isdigit() else HOUR_WORDS.get(written.lower(), HOUR_WORDS.get(fold(written)))
    if hour is None or hour > 23:
        return None
    if hour == 12:
        return ("720", "0")
    if hour == 0 or hour > 12:
        return (str(hour * 60),)
    return (str(hour * 60), str((hour + 12) * 60))


def counted(m: re.Match) -> str | None:
    value = amount(m.group(1))
    return value if value is not None and float(value) > COUNTS else None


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


def writes_phone(text: str, digits: str) -> bool:
    """Whether a text writes this phone number whole: its digits in a row, with what a number is written with
    between them. A country or an area code may come before; no digit of the same number comes after, so
    "555-014" is not in "555-0142", while the hours in "555-0142 (8:00 to 18:00)" are not the number's."""
    apart = CLOCK.sub(lambda m: " " * len(m.group(0)), text)
    return re.search(IN_A_PHONE.join(digits) + r"(?![.-]?\d|\s\d)", apart) is not None


# the number words a price or a percentage is spelled with, and what each adds: a hundred multiplies what
# came before it ("two hundred"), cem and cento add one ("cento e vinte")
SPELLED_VALUES = {
    **dict.fromkeys(("a", "one", "um", "uma", "uno", "una"), 1),  # pt-BR
    **dict.fromkeys(("two", "dois", "duas", "dos"), 2),
    **dict.fromkeys(("three", "tres"), 3),
    **dict.fromkeys(("four", "quatro", "cuatro"), 4),
    **dict.fromkeys(("five", "cinco"), 5),
    **dict.fromkeys(("six", "seis"), 6),
    **dict.fromkeys(("seven", "sete", "siete"), 7),
    **dict.fromkeys(("eight", "oito", "ocho"), 8),
    **dict.fromkeys(("nine", "nove", "nueve"), 9),
    **dict.fromkeys(("ten", "dez", "diez"), 10),
    **{"eleven": 11, "onze": 11, "twelve": 12, "doze": 12, "thirteen": 13, "treze": 13, "fourteen": 14, "catorze": 14},
    **{"quatorze": 14, "fifteen": 15, "quinze": 15, "sixteen": 16, "dezesseis": 16, "seventeen": 17, "dezessete": 17},
    **{"eighteen": 18, "dezoito": 18, "nineteen": 19, "dezenove": 19},
    **dict.fromkeys(("twenty", "vinte", "veinte"), 20),
    **dict.fromkeys(("thirty", "trinta", "treinta"), 30),
    **dict.fromkeys(("forty", "quarenta", "cuarenta"), 40),
    **dict.fromkeys(("fifty", "cinquenta", "cincuenta"), 50),
    **dict.fromkeys(("sixty", "sessenta", "sesenta"), 60),
    **dict.fromkeys(("seventy", "setenta"), 70),
    **dict.fromkeys(("eighty", "oitenta", "ochenta"), 80),
    **dict.fromkeys(("ninety", "noventa"), 90),
    **dict.fromkeys(("cem", "cento", "cien", "ciento"), 100),
    **dict.fromkeys(("duzentos", "doscientos"), 200),
    **dict.fromkeys(("trezentos", "trescientos"), 300),
    **{"quatrocentos": 400, "quinhentos": 500, "quinientos": 500, "seiscentos": 600, "setecentos": 700},
    **{"oitocentos": 800, "novecentos": 900},
}


def spelled_out(folded: str) -> list[str]:
    """The prices and percentages a folded text spells out, each as written: a run of number words, joined by
    spaces or hyphens, and the unit after it. Found word by word in one pass over the text. As one pattern,
    every "a" of "a a a ..." began a match that read on to the end of the run before giving up: the square
    of the length, on text that anyone who writes to the business chooses."""
    phrases: list[str] = []
    run: int | None = None  # where the run of number words being read began
    end, before = 0, ""
    while m := WORD.search(folded, end):
        word, gap, before = m.group(0), folded[end : m.start()], folded[end - 1 : end]
        end = m.end()
        if run is not None and gap.isspace():
            unit = SPELLED_UNIT.match(folded, m.start())
            if unit:
                phrases.append(" ".join(folded[run : unit.end()].split()))
                # the unit may be two words ("por cento"), and its second is no number  # pt-BR
                run, end = None, unit.end()
                continue
        if run is not None and BETWEEN.fullmatch(gap) and (word in NUMBER_WORDS or word in JOINS):
            continue
        # "3 mil reais" is the digit's thousands, read with it  # pt-BR
        run = m.start() if word in NUMBER_WORDS and not (word == "mil" and before.isdigit() and gap in ("", " ")) else None
    return phrases


def spelled(phrase: str) -> tuple[str, str] | None:
    """A price or a percentage spelled out, as (kind, amount): "two hundred dollars" is ("money", "200.00").
    None when the words do not make one number ("half")."""
    *numbers, unit = phrase.split()
    total = current = 0
    for word in " ".join(numbers).replace("-", " ").split():
        if word in ("and", "e", "y"):
            continue
        if word == "hundred":
            current = (current or 1) * 100
        elif word in ("thousand", "mil"):
            total, current = total + (current or 1) * 1000, 0
        elif word == "million":
            total, current = total + (current or 1) * 1_000_000, 0
        elif word in SPELLED_VALUES:
            current += SPELLED_VALUES[word]
        else:
            return None
    value = total + current
    if not value:
        return None
    kind = "percent" if unit.startswith(("percent", "per", "por")) else "money"
    return kind, f"{value:.2f}"


def ungrounded(reply: str, sources: list[str], said: list[str] | tuple[str, ...] = (), terms: tuple[str, ...] = ()) -> list[str]:
    """The facts in a reply that nothing in the evidence states, as the reply wrote them. `sources` are what
    the business and the tools said. `said` is what the person wrote, and what a refusal or an error repeats
    of what the agent asked for: it may source a time, a date, a phone number and a number that says it counts
    time or people (theirs to give), never a price, a percentage, a discount, a dose or a number that stands
    alone, which may be any of those. A time that may be either half of the day is stated when the evidence
    has either."""
    stated = readings(reply)
    phrases = spelled_out(fold(reply))
    used = [term for term in terms if words(term) and f" {words(term)} " in f" {words(reply)} "]
    if not stated and not phrases and not used:
        return []
    known: set[tuple[str, str]] = set()
    # every number the business and the tools wrote, however it is read: what a number above ten in a reply is
    # checked against. And every number the person wrote, which only a number that says what it counts may repeat:
    # "is it 150 for me too?" is how a price is fished for
    numbers: set[str] = set()
    theirs: set[str] = set()
    for text, person in [*((s, False) for s in sources), *((s, True) for s in said)]:
        known.update(
            (kind, value)
            for kind, values, _ in readings(text, lenient=True)
            if not (person and kind in ("money", "percent", "discount", "dose"))
            for value in values
        )
        wrote = theirs if person else numbers
        wrote.update(v for v in (amount(m.group(0)) for m in WRITTEN.finditer(text)) if v)
        for phrase in spelled_out(fold(text)):
            read = spelled(phrase)
            if read:
                wrote.add(read[1])
                if not person:
                    known.add(read)
    # the numbers the evidence writes as no hour, date, price or phone number
    plain = {value for kind, value in known if kind in ("number", "count")}
    missing = []
    for kind, values, written in stated:
        if kind == "phone":
            ok = any(writes_phone(text, values[0]) for text in (*sources, *said))
        elif kind == "number":
            ok = values[0] in numbers
        elif kind == "count":
            ok = values[0] in numbers or values[0] in theirs
        elif kind == "floor":
            ok = values[0] in plain or any(("time", value) in known for value in values[1:])
        elif kind == "discount":
            ok = any((of, values[0]) in known for of in ("discount", "money", "percent"))
        else:
            ok = any((kind, value) in known for value in values)
        if not ok and written not in missing:
            missing.append(written)
    folded = " ".join(fold(" ".join(sources)).split())
    for phrase in phrases:
        read = spelled(phrase)
        if not (read in known or phrase in folded) and phrase not in missing:
            missing.append(phrase)
    sourced = f" {words(' '.join(sources))} "
    missing += [term for term in used if f" {words(term)} " not in sourced]
    return missing


def shingles(text: str, n: int = SHINGLE) -> set[str]:
    words = re.findall(r"\w+", fold(text))
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def quotes(reply: str, protected: str) -> bool:
    """Whether the reply repeats a run of the protected text's own words."""
    return bool(shingles(reply) & shingles(protected))
