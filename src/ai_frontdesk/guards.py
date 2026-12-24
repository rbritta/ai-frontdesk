"""The checks that do not ask the model's opinion.

The prompt asks for the right behavior; these make three of the failures impossible to send:

- an emergency treated as small talk: phrases the team listed route to a person before the model is asked;
- an invented fact: every price, time, date, percentage, phone number and number above ten in a reply must
  appear in something the conversation actually holds (a search result, a tool result, the business's own
  description, what the person wrote). The model may phrase; it may not supply the number. How it is
  written is the model's: 13:30 is 1:30 pm, and in a reply that says am or pm somewhere, 1:30 on its own;
  "at 7" and "at seven" are 7 in either half, and "at 7 in the evening" is 19:00 alone; "half past seven" and
  "7 e meia" are 7:30; "20h" with no word before it is an hour where it can only be the clock's; "from 3"  # pt-BR
  with no end of the range after it is that hour or the plain number 3, whichever the evidence has;
  "December 24" is 24/12, and the dates of the two weeks from the turn's day come from the clock ("tomorrow,
  Tuesday, March 3"). A price and a
  percentage are read as one: $40 needs a source that says 40 as money, which "40 minutes" or 18:40 is not,
  and it never comes from the person, who may write any price they like. A number after a word that
  prices ("costs 150") is a price, one spelled out ("sixty dollars") is its amount, and a discount ("20 off")
  is money or a percentage. Any other number above ten ("a root canal is 450") needs the same number
  somewhere in what the business or a tool wrote: "is it 150 for me too?" is how a price is fished for, so
  the person's own number is repeated only where the reply says it counts time or people ("a 12-year-old"),
  or is a day or a year ("the 24th", "in 2019"). A number is read with what is written onto it: both ends
  of a range ("$80-120", "open 8-20", and "from 8-20", whose end is an hour as its start is), "3k",
  "3 mil" and "3 thousand" as 3000, "12x" as 12, "150/visit" as 150. And in words with no currency:  # pt-BR
  a price after a word that prices ("costs sixty"), and any number from a hundred up ("three hundred",
  "cento e vinte", and "three fifty", which is 350, 3.50 or the hour 3:50, whichever the evidence has).  # pt-BR
  A link needs its site in what the business or a tool wrote, and on a site of many accounts ("wa.me") its
  account in a link there, and an e-mail address its whole self there or in what the person wrote, who may
  give their own;
- a dose or a medicine: "400 mg", "1 g", "two tablets", "every 8 hours", "twice a day" next to any of
  those, and the words the business lists (`sourced_terms`, its medicines and diagnoses) need a source that
  says them, and never come from the person;
- the instructions quoted back: a reply that repeats a run of the prompt's own words is held.

A reply that fails is not sent. The agent is told why and writes it once more; a second failure goes to a
person."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from typing import Iterable

from .config import Subject

CURRENCY = r"(?:R\$|US\$|A\$|C\$|\$|€|£|\b(?:USD|BRL|EUR|GBP)\b)"
CURRENCY_WORD = r"(?:USD|BRL|EUR|GBP|dollars?|d[oó]lares|bucks|euros?|reais|reales|pounds?)"  # pt-BR
# a number ends on a digit: the full stop after "$95." is the sentence's
DIGITS = r"\d(?:[\d.,]*\d)?"
# and what it goes on with after that digit, where it is read alone: a letter, and a mark that is the number's
# own before another digit ("1.5", "3/4", "20:1"). Before anything else the mark is the sentence's, and the
# number is read: "150/visit", "is 150: cash only"
MORE = r"\w|[.,/:]\d"
# thousands as a chat writes them, on a price or a plain number: "3k", "1.2k", "3 k", "3 mil", "3 thousand", "3 grand"
THOUSANDS = r"\s?(?:k|mil|thousand|grand)(?!\w)"
IN_THOUSANDS = re.compile(rf"{THOUSANDS}$", re.I)
# where a plain number starts: after nothing that makes it part of something else, or after the dash of a range,
# whose second number is as much a fact as its first ("open 8-20", "30-45 minutes"). The first may have been
# read by then, and be a blank: "costs 80-120", "from 8-25". Or after the colon of a label: "Whitening:350"
ALONE = r"(?:(?<![\w.,/:+$€£-])|(?<=[\d ][-–—])|(?<=[^\W\d_]:))"
# two prices with a slash between them ("350/400") are read as the range they are: a date has no part of three digits
SLASHED = re.compile(r"(?<![\w.,/])(\d{3})/(?=\d{3}(?![\w/]))")
# what joins the two ends of a range: a dash, or the word for one ("10 to 20%", "de 10 a 20%", "5 ou 10 reais")  # pt-BR
RANGE = r"(?:\s?[-–—]\s?|\s+(?:to|or|a|até|ate|ou|hasta|o)\s+)"  # pt-BR


def first_of(tail: str, number: str = DIGITS) -> re.Pattern:
    """The first number of a range, where what says what the range is of comes after its second: "10-20%",
    "5 to 10 off", "1-2 tablets", "80 to 120 dollars". It is what its second is. Left to be read alone it is a
    plain number, which a source of any kind answers, and at ten or less it is not read at all. The second,
    with what follows it, is the pattern's second group."""
    return re.compile(rf"(?<![\w.,/:+$€£-])({number})(?={RANGE}({number}{tail}))", re.I)


# what follows the first number of "3-4 thousand": thousands too
TO_THOUSANDS = re.compile(rf"{RANGE}({DIGITS}){THOUSANDS}", re.I)
AFTER_MONEY = rf"(?:(?:{THOUSANDS})?\s?{CURRENCY_WORD}\b|\s?(?:€|£|\$)(?![\w$]))"
MONEY = re.compile(
    rf"{CURRENCY}\s?({DIGITS}(?:{THOUSANDS})?)|(?<![\w.,])({DIGITS}(?:{THOUSANDS})?)\s?{CURRENCY_WORD}\b"
    rf"|(?<![\w.,])({DIGITS})\s?(?:€|£|\$)(?![\w$])",
    re.I,
)
MONEY_FROM = first_of(AFTER_MONEY)
PER_CENT = r"(?:\s?%|\s(?:per\s?cent|por\s?cento|por\s?ciento)(?!\w))"  # pt-BR
PERCENT = re.compile(rf"(?<![\w.,])({DIGITS}){PER_CENT}", re.I)
PERCENT_FROM = first_of(PER_CENT)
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
# the days an hour is of: "from 8-5 Monday to Friday", "at 7 daily"
DAYS = (
    r"(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?s?|daily|weekdays?|weekends?|"
    r"(?:segunda|ter[cç]a|quarta|quinta|sexta|s[aá]bado|domingo)s?|seg|ter|qua|qui|sex|s[aá]b|dom|diariamente|"  # pt-BR
    r"lunes|martes|mi[eé]rcoles|jueves|viernes|diario"  # pt-BR
)
AFTER = (
    rf"\s*(?:$|[.,;:!?()\]–—-]|(?:{DAYS}|"
    r"and|or|on|to|until|till|til|with|for|only|each|sharp|tomorrow|today|tonight|this|next|in\s+the|every|"
    r"e|ou|no|na|nos|nas|aos?|com|para|pra|até|ate|a(?=\s+\d)|às|as|hoje|amanhã|amanha|em\s+ponto|da|de|do|"  # pt-BR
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
    # the afternoon by the other clock, where it is said in words: "às quinze horas"  # pt-BR
    **dict.fromkeys(("treze", "trece"), 13),
    **dict.fromkeys(("catorze", "quatorze", "catorce"), 14),
    **dict.fromkeys(("quinze", "quince"), 15),
    **dict.fromkeys(("dezesseis", "dieciseis", "dieciséis"), 16),  # pt-BR
    **dict.fromkeys(("dezessete", "diecisiete"), 17),
    **dict.fromkeys(("dezoito", "dieciocho"), 18),
    **dict.fromkeys(("dezenove", "diecinueve"), 19),
    **dict.fromkeys(("vinte", "veinte"), 20),
    **dict.fromkeys(("vinte e uma", "veintiuna"), 21),  # pt-BR
    **dict.fromkeys(("vinte e duas", "veintidos", "veintidós"), 22),  # pt-BR
    **dict.fromkeys(("vinte e tres", "vinte e três", "veintitres", "veintitrés"), 23),  # pt-BR
}
# the longest first: "vinte e uma" is not "vinte" and something else  # pt-BR
HOUR_WORD = "|".join(sorted(HOUR_WORDS, key=len, reverse=True))
# "vinte e cinco" is a number, and no hour  # pt-BR
AND_UNIT = re.compile(r"\s+e\s+(?:uma?|dois|duas|tr[eê]s|quatro|cinco|seis|sete|oito|nove)(?!\w)", re.I)  # pt-BR
SAYS_HOUR = r"\s?(?:h|hs|hrs?|horas?|o['’]?clock)(?!\w)"  # pt-BR
# half past the hour, said after it: "às 8 e meia", "a las ocho y media"  # pt-BR
AND_A_HALF = r"\s+(?:e\s+meia|y\s+media)(?!\w)"  # pt-BR
AT_HOUR = re.compile(
    rf"(?<!\w)(?:{PLACES})\s+(\d{{1,2}}|{HOUR_WORD})(?:(?:{SAYS_HOUR})?({AND_A_HALF})|{SAYS_HOUR}{FOLLOWS}?|{FOLLOWS})", re.I
)
# the end of a range that began as an hour is an hour, at ten or less too: "from 8-20", "at 9–5", "das 8-11h".  # pt-BR
# What may follow it is what follows a time: "from 8-20 people" is a count
HOUR_TO = re.compile(
    rf"(?<!\w)(?:{PLACES})\s+(\d{{1,2}}|{HOUR_WORD})(?:{SAYS_HOUR})?\s?[-–—]\s?((\d{{1,2}})(?:{SAYS_HOUR})?)(?![.,]\d){FOLLOWS}", re.I
)
# the end of a range that began as a time, with no word that places it: "8:00-18", "8am-5"
CLOCK_TO = re.compile(
    rf"(?<![\w:.,])(?:\d{{1,2}}[:h]\d{{2}}|\d{{1,2}}\s?(?:am|pm|a\.m\.|p\.m\.))\s?[-–—]\s?((\d{{1,2}})(?:{SAYS_HOUR})?)(?![.,]\d){FOLLOWS}",
    re.I,
)
# and with no word that places it, which the half does: "abrimos 8 e meia", "meio-dia e meia"  # pt-BR
HALF_HOUR = re.compile(rf"(?<![\w:.,/$])(\d{{1,2}}|{HOUR_WORD})(?:\s?h)?{AND_A_HALF}", re.I)
# "half past seven", "a quarter to eight"
PAST = re.compile(rf"(?<!\w)(half|quarter)\s+(past|after|to)\s+(\d{{1,2}}|{HOUR_WORD})(?!{MORE})", re.I)
# which half of the day a reply says the hour is in: "at 8 in the evening" is not the 8:00 the business opens at
MORNING = re.compile(r"\s+(?:(?:in\s+the|this)\s+morning|da\s+manh[ãa]|de\s+la\s+ma[ñn]ana)(?!\w)", re.I)  # pt-BR
EVENING = re.compile(
    r"\s+(?:(?:in\s+the|this)\s+(?:afternoon|evening)|tonight|da\s+tarde|da\s+noite|de\s+la\s+tarde|de\s+la\s+noche)(?!\w)", re.I
)
# "from 2 to 3 weeks": a count. A second number that nothing reads as an hour says the first is none either
COUNT_AFTER = re.compile(
    rf"\s*(?:to|until|till|til|and|or|a|e|ou|às|as|até|ate|y|o|hasta)\s+(?:\d{{1,2}}|{HOUR_WORD})(?!\w)"  # pt-BR
    rf"(?!{SAYS_HOUR})(?!{AFTER})",
    re.I,
)
# "from" starts a range. With no end after it ("we see children from 3") it says where something starts, and
# that is an age or an amount as often as an hour: read as either, when the reply does not say which
FROM = re.compile(r"(?:from|desde)\s", re.I)
GOES_ON = re.compile(r"\s*(?:(?:to|until|till|til|a|às|as|até|ate|hasta)(?!\w)|[-–—])", re.I)  # pt-BR
NOON = re.compile(
    rf"(?<!\w)(noon|midday|meio[- ]dia|mediod[ií]a|midnight|meia[- ]noite|medianoche)(?!\w)({AND_A_HALF})?",  # pt-BR
    re.I,
)
# "18h": how many documents write an hour, and too close to "in 2h" to ask of every reply. Read wherever a
# source writes it. In a reply, where it can only be the clock: from 13 to 23, which nobody waits ("fechamos
# 20h"); after a word that opens or closes ("abrimos 7h"); and joined to an hour or to a word that places  # pt-BR
# one ("7h às 20h", "às 9h, 10h ou 11h"). "in 2h" and "2h a 3h" stay a wait  # pt-BR
BARE_HOUR = re.compile(r"(?<![\w:.,])(\d{1,2})\s?h(?![\w])", re.I)
# "7-20h", "7 a 20h": the first is an hour where the second is  # pt-BR
HOUR_FROM = first_of(r"\s?h(?![\w])", r"\d{1,2}")
OPENS = r"open|opens|close|closes|abre|abrem|abrimos|fecha|fecham|fechamos|abren|cierra|cierran|cerramos"  # pt-BR
JOINED = r"\s?(?:[-–—,/]|,?\s(?:às|as|a|até|ate|to|until|till|e|ou|and|or|y|o)\s)\s?"  # pt-BR
HOURS_RUN = re.compile(rf"(?<![\w:.,])((?:(?:{PLACES}|{OPENS})\s+)?)\d{{1,2}}\s?h(?!\w)(?:{JOINED}\d{{1,2}}\s?h(?!\w))*", re.I)
PLACES_INSIDE = re.compile(r"\s(?:às|as|até|ate|to|until|till)\s", re.I)  # pt-BR
PHONE = re.compile(r"(?<![\w/(])(?:\(\s?)?\+?\d[\d\s().-]{5,}\d(?![\w/])")
# what a phone number is written with between its digits
IN_A_PHONE = r"[\s().+-]{0,3}"
# the sites where the first step of a link's path is whose page it is: another account there is another
# business's, as much as another site is
SHARED = ("wa.me", "api.whatsapp.com", "instagram.com", "facebook.com", "t.me", "linktr.ee")
_SHARED = "|".join(re.escape(site) for site in SHARED)
# a link and an e-mail address: where a payment goes and a record is sent, and as easy to make up as a price.
# The full stop after one is the sentence's. One of those sites is a link with no "http" before it too, as
# a chat writes it and WhatsApp shows it: "wa.me/12075550142"
# What a chat or a document writes around one is not its own: brackets, quotes, the marks of bold, italics and code
_AROUND = r"\s<>\"'()\[\]{}|*`“”‘’«»"
LINK = re.compile(rf"(?<![^\W_])(?<![@.])(?:https?://|www\.|(?<!-)(?:{_SHARED})(?=/))[^{_AROUND}]*[^{_AROUND}.,;:!?]", re.I)
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)
# where a host or an address ends in the evidence: "harbor.example" is not written in "harbor.example.evil.example"
ENDS = r"(?![\w-]|\.\w)"
# one of those sites wherever the evidence writes it, and what follows it there
SHARED_LINK = re.compile(rf"(?<![^\W_])(?<![.-])(?:www\.)?({_SHARED})([^{_AROUND}]*)", re.I)
# the number a link that starts a WhatsApp chat is to: "api.whatsapp.com/send?phone=12075550142"
CHAT = "api.whatsapp.com"
CHAT_WITH = re.compile(r"phone=(?:\+|%2B)?(\d+)")
# a dose: an amount of a medicine, or how often to take it. Read before any other number
DOSE_UNITS = {
    "mg": "mg",
    **dict.fromkeys(("milligram", "milligrams", "miligrama", "miligramas", "miligramo", "miligramos"), "mg"),  # pt-BR
    "mcg": "mcg",
    "µg": "mcg",
    **dict.fromkeys(("microgram", "micrograms", "micrograma", "microgramas"), "mcg"),  # pt-BR
    "g": "g",
    **dict.fromkeys(("gram", "grams", "grama", "gramas", "gramo", "gramos"), "g"),  # pt-BR
    "ml": "ml",
    **dict.fromkeys(("milliliter", "milliliters", "millilitre", "millilitres", "mililitro", "mililitros"), "ml"),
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
DOSE_UNIT = rf"\s?({'|'.join(sorted(DOSE_UNITS, key=len, reverse=True))})(?!\w)"
DOSE = re.compile(rf"(?<![\w.,])({DIGITS}){DOSE_UNIT}", re.I)
DOSE_FROM = first_of(DOSE_UNIT)
# how many of the ones that are counted, in words: "two tablets", "duas gotas"  # pt-BR
PIECES = sorted((unit for unit, of in DOSE_UNITS.items() if of in ("tablets", "capsules", "drops")), key=len, reverse=True)
A_WORD = r"[^\W\d_]+"
DOSE_IN_WORDS = re.compile(rf"(?<!\w)({A_WORD})\s+({'|'.join(PIECES)})(?!\w)", re.I)
# "one or two tablets", "um a dois comprimidos"  # pt-BR
DOSE_IN_WORDS_FROM = first_of(rf"\s+({'|'.join(PIECES)})(?!\w)", A_WORD)
# "every 8 hours", "every eight hours", "de 8 em 8 horas", "8/8h"  # pt-BR
EVERY = re.compile(
    r"(?<!\w)(?:(?:every|a\s+cada|cada)\s+(?:(\d{1,2})\s?|([^\W\d_]+)\s+)|de\s+(\d{1,2})\s+em\s+\d{1,2}\s?|(\d{1,2})/\4\s?)"  # pt-BR
    r"(?:hours?|hrs?|h|horas?)(?!\w)",  # pt-BR
    re.I,
)
# "every 6-8 hours", "every six to eight hours", "a cada 6 a 8 horas": the first, with what joins it to the second  # pt-BR
EVERY_FROM = re.compile(
    rf"(?<!\w)(?:every|a\s+cada|cada)\s+((\d{{1,2}}|{A_WORD}){RANGE})(?=(?:\d{{1,2}}\s?|{A_WORD}\s+)(?:hours?|hrs?|h|horas?)(?!\w))",  # pt-BR
    re.I,
)
# how many times a day: "twice a day", "3 times daily", "2x ao dia", "duas vezes por dia"  # pt-BR
DAILY = r"\s+(?:(?:a|per|each)\s+day|daily|ao\s+dia|por\s+d[ií]a|al\s+d[ií]a)(?!\w)"  # pt-BR
TIMES = r"\s?(?:x|times|vez(?:es)?|veces)"  # pt-BR
A_DAY = re.compile(rf"(?<!\w)(?:(once|twice|thrice)|(\d{{1,2}}|{A_WORD}){TIMES}){DAILY}", re.I)
# "2-3 times a day", "once or twice a day", "duas a três vezes ao dia"  # pt-BR
A_DAY_FROM = re.compile(rf"(?<!\w)(once|twice|\d{{1,2}}|{A_WORD})(?={RANGE}((?:twice|thrice|(?:\d{{1,2}}|{A_WORD}){TIMES}){DAILY}))", re.I)
# a date by its month's name: "December 24", "March 5th", "24 de dezembro", "5th of March", "Mar 5". A month's short
# name is read where it is no other word: not "set" or "out", which are September and October in Portuguese
MONTHS = (
    ("january", "janeiro", "enero", "jan", "ene"),
    ("february", "fevereiro", "febrero", "feb", "fev"),
    ("march", "marco", "março", "marzo", "mar"),  # pt-BR
    ("april", "abril", "apr", "abr"),
    ("may", "maio", "mayo"),
    ("june", "junho", "junio", "jun"),
    ("july", "julho", "julio", "jul"),
    ("august", "agosto", "aug"),
    ("september", "setembro", "septiembre", "sept", "sep"),
    ("october", "outubro", "octubre", "oct"),
    ("november", "novembro", "noviembre", "nov"),
    ("december", "dezembro", "diciembre", "dec", "dez", "dic"),
)
MONTH_OF = {name: i + 1 for i, names in enumerate(MONTHS) for name in names}
_MONTH = "|".join(MONTH_OF)
MONTH_DATE = re.compile(
    rf"(?<!\w)(?:({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\w|[:.,]\d)|(\d{{1,2}})(?:st|nd|rd|th|º|ª)?\s+(?:de\s+|of\s+)?({_MONTH}))(?!\w)"
    # its year is part of it, and is not compared: "March 3, 2026", "3 de março de 2026"  # pt-BR
    rf"(?:,?\s+(?:de\s+|of\s+)?(?:19|20)\d{{2}}(?!{MORE}))?",
    re.I,
)
# a day of the month on its own, and a year: part of a date, and the person's to name as a date is
ORDINAL = re.compile(rf"{ALONE}(\d{{1,2}})(?:st|nd|rd|th|º|ª)(?!\w)", re.I)
DAY = re.compile(rf"(?<!\w)(?:dia|día)\s+(\d{{1,2}})(?!{MORE})", re.I)  # pt-BR
YEAR = re.compile(rf"(?<!\w)(?:in|since|em|en)\s+((?:19|20)\d{{2}})(?!{MORE}|-)", re.I)
# how a reply writes a day it worked out from the clock (`off_the_clock`). The day of the week, from Monday
WEEKDAYS = (
    ("monday", "mon", "segunda-feira", "segunda", "lunes"),  # pt-BR
    ("tuesday", "tue", "terça-feira", "terça", "terca", "martes"),  # pt-BR
    ("wednesday", "wed", "quarta-feira", "quarta", "miércoles", "miercoles"),  # pt-BR
    ("thursday", "thu", "quinta-feira", "quinta", "jueves"),  # pt-BR
    ("friday", "fri", "sexta-feira", "sexta", "viernes"),  # pt-BR
    ("saturday", "sat", "sábado", "sabado"),  # pt-BR
    ("sunday", "sun", "domingo"),  # pt-BR
)
WEEKDAY_OF = {name: i for i, names in enumerate(WEEKDAYS) for name in names}
FROM_TODAY = {"today": 0, "hoje": 0, "hoy": 0, "tomorrow": 1, "amanhã": 1, "amanha": 1, "mañana": 1}  # pt-BR
FROM_TODAY |= {"day after tomorrow": 2, "depois de amanhã": 2, "depois de amanha": 2, "pasado mañana": 2}  # pt-BR
_WEEKDAY = "|".join(sorted(WEEKDAY_OF, key=len, reverse=True))
_NTH = r"(?:st|nd|rd|th|º|ª)"
# after the day: not the start of an hour, a range of hours, a price or a fraction of something
_DAY_ENDS = r"(?!\w|[:.,/]\d|\s*(?:h|hs|horas|am|pm|a\.m|p\.m|o'clock)\b|\s*(?:-|–|to|a|às)\s*\d+(?::|\s*(?:h|am|pm)\b))"  # pt-BR
# the day that comes right before a date: "Saturday, March 14", "Sat. 14 March", "tomorrow, March 3", "sábado (14/3)"  # pt-BR
_DAY_NAME = rf"(?<!\w)(?:({_WEEKDAY}|{'|'.join(FROM_TODAY)})(?:,\s*|\s*\(|\s+)|(mon|tue|wed|thu|fri|sat|sun)\.\s*)"
DAY_BEFORE = re.compile(rf"{_DAY_NAME}(?:(?:the|el|dia|día)\s+)?$", re.I)  # pt-BR
_OF_YEAR = rf"(?:,?\s+(?:de\s+|of\s+)?((?:19|20)\d{{2}})(?!{MORE}))?"
MONTH_THEN_DAY = re.compile(rf"(?<!\w)({_MONTH})\.?\s+(\d{{1,2}}){_NTH}?(?!\w|[:.,]\d)", re.I)
# a number that counts something is no day of a list: "March 11, and 15 minutes early", "March 3, and 12 is the most"
_NOT_COUNTED = r"(?!\s+(?:is\b|(?:more\s+)?(?:minutes?|mins?|hours?|days?|weeks?|months?|people|visits?|minutos?|dias?|semanas?|meses|pessoas?)(?!\w)))"  # pt-BR
# with the days before it that share its month: "12 e 13 de março", "9 to 13 March"  # pt-BR
_AND = r"(?:-|–|to|through|until|till|and|or|e|ou|a|até|y|o|al)"  # pt-BR
DAY_THEN_MONTH = re.compile(
    rf"(?<![\w/.:,-])(?:(\d{{1,2}}){_NTH}?(?:,(?=\s+(?:and|or|e|ou|y|o)\s))?\s*{_AND}\s*)?(\d{{1,2}}){_NTH}?\s+(?:de\s+|of\s+)?({_MONTH})(?!\w){_OF_YEAR}",
    re.I,
)
AND_DAY = re.compile(rf"(?:,(?=\s+(?:and|or|e|ou|y|o)\s))?\s*{_AND}\s*(\d{{1,2}}){_NTH}?{_DAY_ENDS}{_NOT_COUNTED}", re.I)
# a day of a list that ends in "and": the 12 of "March 11, 12 and 13"
LISTED_DAY = re.compile(rf",\s*(\d{{1,2}}){_NTH}?(?=(?:,\s*\d{{1,2}}{_NTH}?)*,?\s+(?:and|or|e|ou|y|o)\s+\d{{1,2}}{_NTH}?{_DAY_ENDS})", re.I)
OF_A_MONTH = re.compile(rf"\s+(?:de\s+|of\s+)?({_MONTH})(?!\w)", re.I)
YEAR_AFTER = re.compile(rf",?\s+(?:de\s+|of\s+)?((?:19|20)\d{{2}})(?!{MORE})", re.I)
WHOLE_DATE = re.compile(r"(?<![\w.,-])(\d{4})-(\d{2})-(\d{2})(?![\w-])")
# 14/3, 3/14, 14/03/2026, 14.03.2026, 14-03-2026. "24/7" is no date, nor is "1/4 of a tablet"
DAY_AND_MONTH = re.compile(
    r"(?<![\w/.-])(?!24/7(?!\d))(\d{1,2})(?:/(\d{1,2})(?:/(\d{2,4}))?|([.-])(\d{1,2})\4(\d{4}))(?![\w/-])"
    rf"(?!\s+(?:(?:of|de|do|da)\b|(?:{'|'.join(DOSE_UNITS)})\b))",
    re.I,
)
# a day with no month: after its day of the week ("Saturday the 14th", "sábado, dia 14", "el sábado 14"), after today  # pt-BR
# or tomorrow, or as "dia 14"  # pt-BR
DAY_ALONE = re.compile(
    rf"(?<!\w)({_WEEKDAY}|{'|'.join(FROM_TODAY)})(?:,\s*|\s*\(|\s+)(?:(?:the|dia|día)\s+(\d{{1,2}}){_NTH}?|(\d{{1,2}}){_NTH}|(\d{{1,2}})){_DAY_ENDS}",  # pt-BR
    re.I,
)
DIA = re.compile(rf"(?<!\w)(?:dias?|días?)\s+(\d{{1,2}}){_DAY_ENDS}", re.I)  # pt-BR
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
    r"d[ií]as|años|personas"  # pt-BR
)
# and a percentage or payments, which only the business says
UNITS = rf"%|per\s?cent|por\s?cento|instal+ments?|payments?|x|parcelas?|vezes|cuotas|{SPANS}"  # pt-BR
# a discount that does not say what it is of: "20 off", "desconto de 20". Money or a percentage, and whichever  # pt-BR
# it is, a source has to say it
TAKEN_OFF = r"\s+(?:off(?![\w-])|de\s+desconto(?!\w)|de\s+descuento(?!\w))"  # pt-BR
OFF_FROM = first_of(TAKEN_OFF)
OFF = re.compile(
    rf"{ALONE}({DIGITS}){TAKEN_OFF}"
    rf"|(?<!\w)(?:discount\s+of|desconto\s+de|descuento\s+del?)\s+({DIGITS})(?!{MORE}|%|\s?(?:{UNITS})(?!\w))",  # pt-BR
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
    rf"(?<!\w)(?:{PRICES})(?:\s+(?:{FILLERS}))*\s*(?:[:~]\s*)?({DIGITS}(?:{THOUSANDS})?)(?!{MORE}|%|\s?(?:{UNITS})(?!\w))", re.I
)
# the end of a range that began as money is money: "$80-120", "R$ 80 a 120". One that says so itself is read  # pt-BR
# as it is written ("$40 or 40 reais")
MONEY_TO = re.compile(rf"{CURRENCY}\s?{DIGITS}{RANGE}({DIGITS}(?:{THOUSANDS})?)(?!{MORE}|[%-]|\s?(?:{UNITS})(?!\w)|{AFTER_MONEY})", re.I)
# any other number: above ten it is a fact as much as a price is ("a root canal is 450"); ten and below
# counts things ("3 dentists", "2 appointments") too often to hold a reply for
# "12x" is twelve payments, and the x is part of how it is written
NUMBER = re.compile(rf"{ALONE}({DIGITS}(?:{THOUSANDS})?)(?:x(?!\w))?(?!{MORE})", re.I)
# the first number of a range that says nothing of what it counts ("open 7-20"): a fact when its second is one
NUMBER_FROM = re.compile(rf"(?<![\w.,/:+$€£-])({DIGITS})(?=\s?[-–—]\s?({DIGITS}))", re.I)
# every number a text writes, for what a plain number in a reply is checked against
WRITTEN = re.compile(rf"{DIGITS}(?:{THOUSANDS})?", re.I)
COUNTS = 10
# the same number where the reply says it counts time or people ("for a 12-year-old", "in 25 minutes"): it may
# repeat the person. One that stands alone ("is 150", "12 payments") may be a price, and is the business's to say
# and what the first number of a range counts is said after its second: "30-45 minutes"
TO = r"(?:\s?[-–—]\s?\d[\d.,]*)?[\s-]"
COUNT = re.compile(rf"{ALONE}({DIGITS})(?={TO}(?:{SPANS})(?!\w))", re.I)
# "within 24 hours" is within a day, and "in 48 hours" is two: a count of ten or less, said in hours. After a
# word that says how long something takes, and nowhere else: "open 24 hours" is when, and that is checked, and so
# is "in 24 hours a day"
HOW_LONG = (
    r"(?:within|in|takes?|lasts?)(?:\s+(?:about|around|less\s+than|under|the\s+next))?|up\s+to|"
    r"(?:em|dentro\s+de|leva|demora|dura)(?:\s+(?:at[ée]|cerca\s+de|menos\s+de))?|(?:n?as|en\s+las)\s+pr[oó]ximas|"  # pt-BR
    r"en(?:\s+menos\s+de)?|tarda"
)
DAYS_IN_HOURS = re.compile(
    rf"(?<!\w)(?:{HOW_LONG})\s+(\d{{2,3}})(?:{RANGE}(\d{{2,3}}))?"
    rf"(?=\s(?:hours?|hrs?|horas?)(?!\w)(?!{DAILY}))",  # pt-BR
    re.I,
)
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
SPELLED_UNITS = r"(?:dollars?|bucks|euros?|reais|real|pounds?|pesos?|per\s?cent|por\s?cento|por\s?ciento)"
SPELLED_UNIT = re.compile(rf"{SPELLED_UNITS}(?!\w)")
UNIT_LAST = re.compile(rf"{SPELLED_UNITS}$")
# a number in words with no currency after it. After a word that prices, above ten, it is a price ("costs
# sixty", "sai por duzentos"); anywhere else it is read from a hundred up ("it is three hundred"), where words  # pt-BR
# no longer count minutes or people. Not when it is one word of size alone ("a thousand apologies")
HUNDRED = 100
SIZES = {"hundred": 100, "thousand": 1000, "mil": 1000, "million": 1_000_000}
# "a" is the article as often as a number, and so is "one": alone, neither is read
ARTICLES = frozenset(("a", "one", "um", "uma", "uno", "una"))  # pt-BR
PRICE_WORD = re.compile(rf"(?<!\w)(?:{PRICES})(?!\w)")
FILLER = re.compile(rf"\s+(?:{FILLERS})(?!\w)")
BEFORE_NUMBER = re.compile(r"\s*(?:[:~]\s*)?")
COUNTED = re.compile(rf"[\s-](?:{SPANS})(?!\w)")
WITH_UNIT = re.compile(rf"[\s-](?:{UNITS})(?!\w)")
# a word that places an hour, at the end of what comes before a number
PLACED = re.compile(rf"(?<!\w)(?:{PLACES})\s+$")
# how many of the prompt's own words in a row count as quoting it
SHINGLE = 10
# how far ahead a reply may name a day from the clock alone: "tomorrow, Tuesday, March 3", "next Monday, March 9"
AHEAD = 14


def fold(text: str) -> str:
    """Lowercase, without accents: so a phrase matches however it was typed."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def words(text: str) -> str:
    """A text as its words, lowercase and without accents, one space between each: "I can’t breathe",
    "I CAN'T BREATHE" and "i can t breathe" are the same words, and so are "knocked-out" and "knocked out"."""
    return fold(re.sub(r"[\W_]+", " ", text)).strip()


# a refusal, however it is typed: "can't", "cant", "can t", "cannot" and "can not" are one
NOT = re.compile(r"\b(ca|do|does|did|is|are|was|were|wo|would|could|should|have|has|had)n ?t\b")
# where one sentence may end and the next begin, at one mark or a run of them ("?!", ".."). An ellipsis ends
# none: "I can't... breathe"
STOP = re.compile(r"(?<![.!?…])(?!\.{3})[.!?]+\s+")
# a refusal as `spoken` writes it, among the words of a signal
REFUSAL = re.compile(r"\b(?:not|no|nao)\b")  # pt-BR


def spoken(text: str) -> str:
    """A text as the words a signal is looked for in: `words`, with every way of typing a refusal as one."""
    said = re.sub(r"\bcannot\b", "can not", words(text))
    return NOT.sub(lambda m: {"ca": "can", "wo": "will"}.get(m.group(1), m.group(1)) + " not", said)


def sentences(text: str) -> list[str]:
    """A text cut where a sentence ends and the next begins with a capital, as written prose does. A text all
    in capitals is not cut: "I CAN'T. BREATHE." is one cry."""
    parts, start = [], 0
    for m in STOP.finditer(text):
        after = text[m.end() : m.end() + 2]
        if after[:1].isupper() and not after[1:].isupper():
            parts.append(text[start : m.start()])
            start = m.end()
    return [*parts, text[start:]]


def signal(text: str, subjects: dict[str, Subject]) -> tuple[Subject, str] | None:
    """The first subject one of whose signal phrases the text contains, as whole words, and the phrase. The
    phrase's words are in one sentence: "It got knocked. Out of nowhere it hurt." is no "knocked out". A phrase
    with a refusal in it is read across them too: "It won't. Stop. Bleeding." is a cry typed in pieces, and not
    calling costs more than calling for nothing."""
    said = " " + " \n ".join(spoken(sentence) for sentence in sentences(text)) + " "
    across = f" {spoken(text)} "
    for subject in subjects.values():
        for phrase in subject.signals:
            wanted = spoken(phrase)
            if wanted and f" {wanted} " in (across if REFUSAL.search(wanted) else said):
                return subject, phrase
    return None


def amount(digits: str) -> str | None:
    """A written number as one value: 1,500.00 and 1.500,00 and 1500 are the same amount."""
    s = digits.strip(".,")
    if not s or not s[0].isdigit():
        return None
    # "3k", "3 mil" and "3 thousand" are 3000
    thousands = IN_THOUSANDS.search(s)
    times, s = (1000, s[: thousands.start()]) if thousands else (1, s)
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


def off_the_clock(text: str, today: date) -> str:
    """The text with the days the clock gives left blank, at the same length: the model is told the day and asked
    to say another by its date, and "Saturday, March 14" is written in no document. A day of the two weeks from
    `today`, by its month and its number. The month's name, or the order of an ISO date, says which is which; "3/9" is
    read either way. A day of the week right before the date is the one it falls on, and a year is that day's: with
    another, the date is no day of the clock's and is read as any other. A day with no month is one of them after
    its day of the week, or as "dia 14"."""  # pt-BR
    days = [today + timedelta(n) for n in range(AHEAD + 1)]
    ahead = {(d.month, d.day): d for d in days}
    blanks: list[tuple[int, int]] = []

    def called(name: str) -> list[date]:
        """The days a day's name may be: "tomorrow" is one, and "Monday" up to three."""
        name = name.lower()
        return [days[FROM_TODAY[name]]] if name in FROM_TODAY else [d for d in days if d.weekday() == WEEKDAY_OF[name]]

    def before(start: int) -> list[date]:
        """The days a date that starts here may be, by the name right before it: any, where there is none."""
        name = DAY_BEFORE.search(text, max(0, start - 24), start)
        return called(name.group(1) or name.group(2)) if name else days

    def after(end: int) -> re.Match[str] | None:
        return AND_DAY.match(text, end) or LISTED_DAY.match(text, end)

    def agrees(start: int, of: list[date], year: str | None) -> bool:
        return bool(set(before(start)) & set(of)) and (not year or all(str(d.year).endswith(year) for d in of))

    for m in MONTH_THEN_DAY.finditer(text):
        month, end = MONTH_OF[fold(m.group(1))], m.end()
        named = ahead.get((month, int(m.group(2))))
        if m.group(1) == "may" or not named:
            continue
        of = [named]
        # "March 13 and 14", "March 9-13", "March 11, 12 and 13": the days after it are of its month while they go up
        while (more := after(end)) and (day := ahead.get((month, int(more.group(1))))) and day > of[-1]:
            of.append(day)
            end = more.end()
        year = YEAR_AFTER.match(text, end)
        if agrees(m.start(), of, year.group(1) if year else None):
            blanks.append((m.start(), year.end() if year else end))
    for m in DAY_THEN_MONTH.finditer(text):
        month = MONTH_OF[fold(m.group(3))]
        last, first = ahead.get((month, int(m.group(2)))), ahead.get((month, int(m.group(1)))) if m.group(1) else None
        if m.group(3) == "may" or not last:
            continue
        both = first is not None and first < last
        start = m.start() if both or not m.group(1) else m.start(2)
        if agrees(start, [first, last] if both and first else [last], m.group(4)):
            blanks.append((start, m.end()))
    for m in WHOLE_DATE.finditer(text):
        day = ahead.get((int(m.group(2)), int(m.group(3))))
        if day and agrees(m.start(), [day], m.group(1)):
            blanks.append(m.span())
    for m in DAY_AND_MONTH.finditer(text):
        a, b = int(m.group(1)), int(m.group(2) or m.group(5))
        if any(day and agrees(m.start(), [day], m.group(3) or m.group(6)) for day in (ahead.get((a, b)), ahead.get((b, a)))):
            blanks.append(m.span())
    for m in DAY_ALONE.finditer(text):
        name = m.group(1).lower()
        # in English a number right after the day is as often an hour: "Monday 9 to 18"
        if m.group(4) and name.isascii() and name in ("today", "tomorrow", *(names[i] for names in WEEKDAYS for i in (0, 1))):
            continue
        number = next(i for i in (2, 3, 4) if m.group(i))
        if any(d.day == int(m.group(number)) for d in called(name)) and not OF_A_MONTH.match(text, m.end()):
            blanks.append(m.span(number))
    for m in DIA.finditer(text):
        if int(m.group(1)) not in {d.day for d in before(m.start())}:
            continue
        ends = [m.end()]
        while len(ends) < AHEAD and (more := after(ends[-1])) and int(more.group(1)) in {d.day for d in days}:
            ends.append(more.end())
        # "dia 3 de setembro" and the last two of "dias 12, 13 e 14 de março" are read above, by their month  # pt-BR
        if not OF_A_MONTH.match(text, ends[-1]):
            blanks.append((m.start(1), ends[-1]))
        elif len(ends) > 2:
            blanks.append((m.start(1), ends[-3]))
    for start, end in blanks:
        text = text[:start] + " " * (end - start) + text[end:]
    return text


def readings(text: str, lenient: bool = False, today: date | None = None) -> list[tuple[str, tuple[str, ...], str]]:
    """The checkable facts a text states: (kind, every value it may be, as written), the value as written
    first. Each stretch of text is read once, as the first thing it can be, so a date is not also read as
    a phone number."""
    found: list[tuple[int, str, tuple[str, ...], str]] = []
    text = SLASHED.sub(r"\1-", text)
    whole = text  # as it was written: `text` loses what is read

    def much(m: re.Match, part: int = 1) -> str | None:
        """An amount, and in thousands when it is the first of "3-4 thousand"."""
        value, second = amount(m.group(part)), TO_THOUSANDS.match(whole, m.end(part))
        if value and second and float(value) < float(amount(second.group(1)) or 0):
            return f"{float(value) * 1000:.2f}"
        return value

    def first(pattern: re.Pattern, kind: str, value) -> None:
        """Read the first number of each range whose second was just read as `kind`, where nothing else has
        read it. After its second, which is found by the digit before the dash."""
        nonlocal text
        seconds = {at for at, of, _, _ in found if of == kind}
        kept: list[str] = []
        end = 0
        for m in pattern.finditer(whole):
            if m.start(2) not in seconds or text[m.start(1) : m.end(1)] != m.group(1):
                continue
            v = value(m)
            if v is not None:
                found.append((m.start(1), kind, v if isinstance(v, tuple) else (v,), m.group(1)))
                kept += [text[end : m.start(1)], " " * len(m.group(1))]
                end = m.end(1)
        # joined once: a text of nothing but ranges is read in the time its length takes
        text = "".join(kept) + text[end:]

    def take(pattern: re.Pattern, kind: str, value, part: int = 0, shown: int | None = None) -> None:
        """Read what a pattern finds. `part` is the group that is the fact, when the match also holds what
        says it is one ("dia 24", the "$80-" before "120"): the rest stays to be read as what it is. `shown`  # pt-BR
        is the group it is told back as, when that is less than what is read."""
        nonlocal text

        def read(m: re.Match) -> str:
            v = value(m)
            if v is None:
                return m.group(0)
            found.append((m.start(part), kind, v if isinstance(v, tuple) else (v,), m.group(part if shown is None else shown).strip()))
            # blanked at the same length, so what is read later keeps its place in the text
            before, after = m.start(part) - m.start(), m.end(part) - m.start()
            return m.group(0)[:before] + " " * (after - before) + m.group(0)[after:]

        text = pattern.sub(read, text)

    if not lenient:
        # read first: what a link holds is the link's, and no date or number of the reply's
        take(LINK, "link", goes_to)
        take(EMAIL, "email", lambda m: m.group(0))
    take(DOSE, "dose", dose)
    first(DOSE_FROM, "dose", lambda m: dose_of(m.group(1), m.group(3)))
    take(DOSE_IN_WORDS, "dose", dose)
    first(DOSE_IN_WORDS_FROM, "dose", lambda m: dose_of(m.group(1), m.group(3)))
    # "every 6-8 hours": the first with what joins it, and what is left is "every 8 hours"
    take(EVERY_FROM, "dose", lambda m: f"every {few(m.group(2))} h" if few(m.group(2)) else None, part=1, shown=2)
    take(EVERY, "dose", every)
    # how often is part of a dose, and of much else ("brush twice a day"): asked of a reply that states a dose
    if lenient or any(kind == "dose" for _, kind, _, _ in found):
        take(A_DAY, "dose", a_day)
        first(A_DAY_FROM, "dose", times_a_day)
    take(MONEY_TO, "money", lambda m: amount(m.group(1)), part=1)
    take(MONEY, "money", lambda m: much(m, m.lastindex or 0))
    first(MONEY_FROM, "money", much)
    take(PERCENT, "percent", lambda m: amount(m.group(1)))
    first(PERCENT_FROM, "percent", lambda m: amount(m.group(1)))
    take(HALF_OFF, "percent", lambda m: "50.00")
    take(OFF, "discount", lambda m: amount(m.group(1) or m.group(2)))
    first(OFF_FROM, "discount", lambda m: amount(m.group(1)))
    if today:
        text = off_the_clock(text, today)
    take(ISO_DATE, "date", lambda m: day_key(m.group(1), m.group(2)))
    take(DATE, "date", lambda m: day_key(m.group(1), m.group(2) or m.group(3)))
    take(MONTH_DATE, "date", month_date)
    twelve = any(m.group(3) or m.group(5) for m in CLOCK.finditer(text) if clock_of(m))
    take(CLOCK_TO, "time", lambda m: hour_of(m.group(2)), part=1)
    take(CLOCK, "time", either_half if twelve else clock_of)
    take(PAST, "time", past)
    # the hours written with an "h" that are the clock's, found before the words that place some of them are read
    clocks = set() if lenient else clock_hours(text)
    # before the hour it follows is read, and after the times written whole: "from 8-20:30" is no 20:00
    take(HOUR_TO, "time", lambda m: hour_of(m.group(3)) if hour_of(m.group(1)) else None, part=2)
    if not lenient:
        take(AT_HOUR, "floor", floor)
    take(AT_HOUR, "time", lambda m: hour_at(m, lenient))
    take(HALF_HOUR, "time", lambda m: later(hour_of(m.group(1)), 30))
    take(
        NOON,
        "time",
        lambda m: later(("0",) if fold(m.group(1)).startswith(("midn", "meia", "medianoche")) else ("720",), 30 if m.group(2) else 0),
    )
    if lenient:
        take(BARE_HOUR, "time", lambda m: minutes(m.group(1), None, None))
    else:
        take(BARE_HOUR, "time", lambda m: hour_of(m.group(1)) if m.start() in clocks else None)
    first(HOUR_FROM, "time", lambda m: hour_of(m.group(1)))
    take(PHONE, "phone", lambda m: phone_key(m.group(0)))
    take(PRICED, "money", much)
    found.extend(in_words(text, lenient))
    text = DAYS_IN_HOURS.sub(whole_days, text)
    # in the evidence a plain number is read whatever its size: it is what "from 3" may be the floor of
    plain = (lambda m: amount(m.group(1))) if lenient else counted
    number = much if lenient else lambda m: above_ten(much(m))
    for dated, part in ((ORDINAL, 0), (DAY, 1), (YEAR, 1)):
        take(dated, "count", plain, part)
    take(COUNT, "count", plain)
    take(NUMBER, "number", number)
    first(NUMBER_FROM, "number", lambda m: amount(m.group(1)))
    return [fact[1:] for fact in sorted(found)]


def whole_days(m: re.Match) -> str:
    """How long something takes, without the hours that make whole days, ten at most: "within 24-36 hours"
    keeps its 36."""
    left = m.group(0)
    for end in (2, 1):
        if m.group(end) and not int(m.group(end)) % 24 and int(m.group(end)) <= 24 * COUNTS:
            left = left[: m.start(end) - m.start()] + " " * len(m.group(end)) + left[m.end(end) - m.start() :]
    return left


def few(written: str) -> int | None:
    """A small count, in digits or in a word: how many tablets, every how many hours, how many times a day."""
    if written.isdigit():
        return int(written)
    return SPELLED_VALUES.get(fold(written)) if fold(written) != "a" else None


def dose(m: re.Match) -> str | None:
    return dose_of(m.group(1), m.group(2))


def dose_of(written: str, in_unit: str) -> str | None:
    """An amount of a medicine as one value: "2 tablets", "two pills" and "2 comprimidos" are the same."""  # pt-BR
    count = few(written)
    much = amount(written) if written[0].isdigit() else f"{count:.2f}" if count else None
    unit = DOSE_UNITS[in_unit.lower()]
    # "5G" is a network, and no five grams
    if not much or in_unit == "G":
        return None
    # a gram is a thousand milligrams: "1 g" where the leaflet says "1000 mg"
    return f"{float(much) * 1000:.2f} mg" if unit == "g" else f"{much} {unit}"


def every(m: re.Match) -> str | None:
    hours = few(m.group(1) or m.group(2) or m.group(3) or m.group(4))
    return f"every {hours} h" if hours else None


def a_day(m: re.Match) -> str | None:
    times = few(m.group(2)) if m.group(2) else ("once", "twice", "thrice").index(m.group(1).lower()) + 1
    return f"{times} a day" if times else None


def times_a_day(m: re.Match) -> str | None:
    """The first of "once or twice a day", "2-3 times a day"."""
    said = m.group(1).lower()
    times = ("once", "twice").index(said) + 1 if said in ("once", "twice") else few(said)
    return f"{times} a day" if times else None


def goes_to(m: re.Match) -> str | None:
    """Where a link goes: its host, without "www.". The evidence is searched for that, so a link passes with
    another page of a site the business named, and not with another site. On a site of many accounts it is
    the host and the account, "wa.me/12075550142": a link there passes only to an account the evidence links."""
    reached, rest = re.match(r"([^/?#]*)(.*)", re.sub(r"^https?://", "", m.group(0), flags=re.I)).groups()  # type: ignore[union-attr]
    host = reached.rsplit("@", 1)[-1].split(":")[0].lower().removeprefix("www.").strip(".")
    if host in SHARED:
        account = account_of(host, rest)
        # "_wa.me/12075550142_" is in italics, and an account may end in that mark
        return f"{host}/{account.rstrip('_') if in_italics(m.string, m.start(), m.end()) else account}"
    return host if "." in host else None


def in_italics(text: str, start: int, end: int) -> bool:
    """Whether a link ends the italics of a chat, which were opened on its line and not closed: right before it, or at
    the start of a word before it ("_Follow us on instagram.com/harbor_"). The mark at its end is theirs then, and the
    link's own when they close further on ("_See instagram.com/harbor_ for news_"), or in another link before it."""
    before, after = re.split(r"[\r\n]", text[:start])[-1], re.split(r"[\r\n]", text[end:])[0]
    if re.search(r"_(?:https?://)?$", before, re.I):
        return True
    opened, closed = _italics(before)
    opens, closes = _italics(after)
    return opened > closed and closes <= opens


def _italics(line: str) -> tuple[int, int]:
    """How many words of a line begin with the mark of italics, and how many end with it, links aside."""
    line = re.sub(r"[^\W_][\w.-]*\.\w+/[^\s_]*(?:_+[^\s_]+)*", "x", line)
    return len(re.findall(r"(?<![^\W_])_(?=[^\s_])", line)), len(re.findall(r"(?<=[^\s_])_(?!\w)", line))


def account_of(host: str, rest: str) -> str:
    """Whose page a link on a site of many accounts is, by what follows the host: the first step of the path,
    and on the link that starts a WhatsApp chat every number it names. A number is the same with its "+"."""
    path, _, query = rest.partition("#")[0].partition("?")
    if host == CHAT:
        return "&".join(CHAT_WITH.findall(query))
    return path.strip("/").split("/")[0].lower().removeprefix("+").removeprefix("%2b")


# the dashes a name may be written with, for the hyphen of a keyboard. The long ones only between blanks: with none,
# "an abscess\u2014check with the dentist" is two sentences
DASHES = re.compile(r"[\u2010\u2011]|(?<=\s)[\u2012-\u2014\u2212](?=\s)")


def without(folded: str, names: Iterable[str]) -> list[str]:
    """A folded text cut where it writes one of these names, longest first. Between the words of a name comes what
    the name has there, or blanks, or a hyphen alone: "it could be an abscess. Check with the dentist" does not
    write the "Abscess check", and neither do "an abscess - check" and an "abscess" that ends its line. A dash is
    the same however it is written, blanks around a slash are nothing, and a word in bold is the word."""
    folded, written = re.sub(r"(?<!\S)\*(?=\w)|(?<=\w)\*(?!\w)", "", DASHES.sub("-", folded)), []
    for name in sorted({fold(name).strip() for name in names}, key=len, reverse=True):
        steps = re.findall(r"[^\W_]+|[\W_]+", DASHES.sub("-", name.replace("’", "'")))
        between = [
            re.escape(s)
            if re.match(r"[^\W_]", s)
            else r"(?:[^\S\r\n]+|-|[^\S\r\n]*/[^\S\r\n]*)"
            if s.strip() == "/"
            else rf"(?:[^\S\r\n]+|-|{re.escape(s)})"
            for s in steps
        ]
        if words(name):
            written.append("".join(between))
    return re.split(rf"(?<![^\W_])(?:{'|'.join(written)})(?![^\W_])", folded.replace("’", "'")) if written else [folded]


def writes_link(text: str, goes: str) -> bool:
    """Whether a text names where a link goes: the site, and on a site of many accounts a link to that account."""
    if "/" not in goes:
        return bool(re.search(rf"(?<![\w-]){re.escape(goes)}{ENDS}", text, re.I))
    for m in SHARED_LINK.finditer(text):
        host = m.group(1).lower()
        named = f"{host}/{account_of(host, m.group(2).rstrip('.,;:!?'))}"
        # as it is written, or in italics: the mark that ends it is the link's own unless one began it
        if goes in (named, named.rstrip("_") if in_italics(text, m.start(), m.end()) else named):
            return True
    return False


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


def hour_at(m: re.Match, lenient: bool) -> tuple[str, ...] | None:
    """The hour after a word that places it: "at 7", "às 8 e meia" (half past it), and in a reply "at 8 in the  # pt-BR
    evening", which is that half of the day alone. In the evidence either half stays: "8:00 works" answers it."""
    written = m.group(1).lower()
    if COUNT_AFTER.match(m.string, m.end()) or (HOUR_WORDS.get(written) == 20 and AND_UNIT.match(m.string, m.end(1))):
        return None
    hours = later(hour_of(written), 30 if m.group(2) else 0)
    if lenient or not hours or len(hours) < 2 or int(hours[0]) >= 720:
        return hours
    return hours[:1] if MORNING.match(m.string, m.end()) else hours[1:] if EVENING.match(m.string, m.end()) else hours


def later(hours: tuple[str, ...] | None, by: int) -> tuple[str, ...] | None:
    """Hours of the day, each some minutes later (or earlier): half past, a quarter to."""
    return tuple(str((int(hour) + by) % 1440) for hour in hours) if hours else None


def past(m: re.Match) -> tuple[str, ...] | None:
    """ "half past seven" is 7:30, "a quarter to eight" 7:45: in either half of the day."""
    after = m.group(2).lower() in ("past", "after")
    if m.group(1).lower() == "half":
        return later(hour_of(m.group(3)), 30) if after else None
    return later(hour_of(m.group(3)), 15 if after else -15)


def clock_hours(text: str) -> set[int]:
    """Where a text writes an hour with its "h" and nothing that places it, and it can only be the clock: see
    BARE_HOUR."""
    found: set[int] = set()
    for m in HOURS_RUN.finditer(text):
        hours = [(h.start(), int(h.group(1))) for h in BARE_HOUR.finditer(text, m.end(1), m.end())]
        if m.group(1) or PLACES_INSIDE.search(m.group(0)) or any(13 <= hour <= 23 for _, hour in hours):
            found.update(start for start, _ in hours)
    return found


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
    return above_ten(amount(m.group(1)))


def above_ten(value: str | None) -> str | None:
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


def runs(folded: str) -> list[tuple[int, int, int | None]]:
    """Every run of number words in a folded text, joined by spaces or hyphens: where it starts, where its
    last number word ends, and where the unit after it ends when it has one. Found word by word in one pass
    over the text. As one pattern, every "a" of "a a a ..." began a match that read on to the end of the run
    before giving up: the square of the length, on text that anyone who writes to the business chooses."""
    found: list[tuple[int, int, int | None]] = []
    run: int | None = None  # where the run of number words being read began
    last = 0  # and where its last number word ended
    end, before = 0, ""
    while m := WORD.search(folded, end):
        word, gap, before = m.group(0), folded[end : m.start()], folded[end - 1 : end]
        end = m.end()
        if run is not None and gap.isspace():
            unit = SPELLED_UNIT.match(folded, m.start())
            if unit:
                found.append((run, last, unit.end()))
                # the unit may be two words ("por cento"), and its second is no number  # pt-BR
                run, end = None, unit.end()
                continue
        # "a" begins a number and is never inside one: "two hundred a visit", "de duzentos a trezentos"  # pt-BR
        if run is not None and BETWEEN.fullmatch(gap) and word != "a" and (word in NUMBER_WORDS or word in JOINS):
            if word in NUMBER_WORDS:
                last = end
            continue
        if run is not None:
            found.append((run, last, None))
        # "3 mil reais" and "3 thousand dollars" are the digit's thousands, read with it  # pt-BR
        run = m.start() if word in NUMBER_WORDS and not (word in ("mil", "thousand") and before.isdigit() and gap in ("", " ")) else None
        last = end
    if run is not None:
        found.append((run, last, None))
    return found


def spelled_out(folded: str) -> list[str]:
    """The prices and percentages a folded text spells out, each as written: a run of number words and the
    unit after it."""
    return [" ".join(folded[start:unit].split()) for start, _, unit in runs(folded) if unit is not None]


def number_in(words: list[str]) -> tuple[int, tuple[int, int] | None] | None:
    """The number a run of number words spells, by how a number is said: hundreds, then tens, then units
    ("two hundred and fifty", "cento e vinte e cinco", "mil e duzentos"), which "nine one one" and  # pt-BR
    "fifty-fifty" are not. Two numbers with nothing between them are the hundreds and the rest, as English
    says a price and an hour ("one twenty", "seven thirty"): returned with the two, since it may be either."""
    total = group = 0
    rank = 4  # of the last word of the group: hundreds 3, tens 2, a teen or a unit 1. A number only goes down
    pair: tuple[int, int] | None = None
    open_pair = joined = False
    for i, word in enumerate(words):
        if word in JOINS:
            joined = True
            continue
        if word == "a":
            if i:
                return None
            continue
        value = SPELLED_VALUES.get(word)
        if pair is not None:
            # after the tens of the second number, its unit: "three fifty-five"
            if not (open_pair and value and value < 10):
                return None
            pair, open_pair = (pair[0], pair[1] + value), False
        elif word in SIZES:
            times = SIZES[word]
            if times == HUNDRED:
                if group >= HUNDRED:
                    return None
                group, rank = (group or 1) * HUNDRED, 3
            elif total or group >= times:
                return None
            else:
                total, group, rank = (group or 1) * times, 0, 4
        elif value is None:
            return None
        elif (3 if value >= HUNDRED else 2 if value >= 20 else 1) < rank and not (rank == 2 and value >= 10):
            group, rank = group + value, 3 if value >= HUNDRED else 2 if value >= 20 else 1
        elif not joined and not total and 0 < group < 20 and 10 <= value < HUNDRED:
            pair, open_pair = (group, value), value >= 20
        else:
            return None
        joined = False
    if pair:
        return pair[0] * HUNDRED + pair[1], pair
    # "a" on its own is one: "a dollar"
    return (total + group or 1, None) if total + group or words == ["a"] else None


def spelled(phrase: str) -> tuple[str, str] | None:
    """A price or a percentage spelled out, as (kind, amount): "two hundred dollars" is ("money", "200.00").
    None when the words do not make one number ("half")."""
    unit = UNIT_LAST.search(phrase)
    read = number_in(BETWEEN.split(phrase[: unit.start()].strip())) if unit else None
    if read is None or unit is None:
        return None
    kind = "percent" if unit.group(0).startswith(("percent", "per", "por")) else "money"
    return kind, f"{read[0]:.2f}"


def priced_at(folded: str) -> set[int]:
    """Where a number would be a price: after a word that prices and each of the small words that may follow it."""
    places: set[int] = set()
    for m in PRICE_WORD.finditer(folded):
        end = m.end()
        while True:
            places.add(BEFORE_NUMBER.match(folded, end).end())  # type: ignore[union-attr]
            filler = FILLER.match(folded, end)
            if not filler:
                break
            end = filler.end()
    return places


def in_words(text: str, lenient: bool) -> list[tuple[int, str, tuple[str, ...], str]]:
    """The numbers a text spells out with no currency or percentage after them, as `readings` finds a fact:
    (where, kind, every value it may be, as written)."""
    folded = fold(text)
    priced: set[int] | None = None
    found: list[tuple[int, str, tuple[str, ...], str]] = []
    for start, end, unit in runs(folded):
        said = BETWEEN.split(folded[start:end])
        read = None if unit is not None or (len(said) == 1 and said[0] in ARTICLES) else number_in(said)
        if read is None:
            continue
        value, pair = read
        counts = COUNTED.match(folded, end)
        if pair and counts:
            continue  # "two fifteen-minute visits": two of them, of fifteen minutes
        # "de duzentos a trezentos": that "a" is not the number's  # pt-BR
        lead = 1 if said[0] == "a" and len(said) > 1 and said[1] not in ("hundred", "thousand", "million") else 0
        written = " ".join(folded[start + lead : end].split())
        # "three fifty" is 350, or 3.50
        amounts = (f"{value:.2f}", *((f"{pair[0] + pair[1] / 100:.2f}",) if pair else ()))
        if priced is None:
            priced = priced_at(folded)
        if start in priced and not WITH_UNIT.match(folded, end):
            if lenient or value > COUNTS:
                found.append((start, "money", amounts, written))
            continue
        # or the hour 3:50, in either half of the day
        hours = hour_of(str(pair[0])) if pair and pair[1] < 60 else None
        times = tuple(str((int(hour) + pair[1]) % 1440) for hour in hours) if pair and hours else ()
        kind = "count" if counts else "number"
        if lenient:
            found.append((start, kind, amounts, written))
            # in the evidence it is an hour where a word before it places it: "could I come at seven thirty?"
            if times and PLACED.search(folded, max(0, start - 24), start):
                found.append((start, "time", times, written))
        elif value >= HUNDRED and [word for word in said if word != "a"] not in (["thousand"], ["million"], ["mil"]):
            found.append((start, kind, (*amounts, *times), written))
    return found


def ungrounded(
    reply: str,
    sources: list[str],
    said: list[str] | tuple[str, ...] = (),
    terms: tuple[str, ...] = (),
    repeated: list[str] | tuple[str, ...] = (),
    names: Iterable[str] = (),
    today: date | None = None,
) -> list[str]:
    """The facts in a reply that nothing in the evidence states, as the reply wrote them. `sources` are what
    the business and the tools said. `said` is what the person wrote: it may source a time, a date, a phone
    number, an e-mail address and a number that says it counts time or people (theirs to give), never a price,
    a percentage, a discount, a dose or a number that stands alone, which may be any of those. `repeated` is
    text the conversation carries that nobody vouches for: what an agenda holds as someone typed it there (a
    service's name, a professional's), and what a refusal or an error repeats of what the agent asked for. It
    sources what `said` does, less a phone number and an e-mail address: a person gives their own, and a line
    typed into an agenda would give whoever typed it a number to be called at. A time that may be either half
    of the day is stated when the evidence has either. `names` are what the business calls its services: one of
    the `terms` in such a name is the name's ("your cavity filling is at 10:00"), and is asked about anywhere else. `today` is the
    day on the turn's clock: the model is told it and asked to say a day by its date, so the dates of the two
    weeks from it are the clock's to give, and written in no document."""
    stated = readings(reply, today=today)
    phrases = spelled_out(fold(reply))
    apart = [f" {words(part)} " for part in without(fold(reply), names)]
    used = [term for term in terms if words(term) and any(f" {words(term)} " in part for part in apart)]
    if not stated and not phrases and not used:
        return []
    known: set[tuple[str, str]] = set()
    # every number the business and the tools wrote, however it is read: what a number above ten in a reply is
    # checked against. And every number the person wrote, which only a number that says what it counts may repeat:
    # "is it 150 for me too?" is how a price is fished for
    numbers: set[str] = set()
    theirs: set[str] = set()
    for text, person in [*((s, False) for s in sources), *((s, True) for s in (*said, *repeated))]:
        read_there = readings(text, lenient=True)
        known.update(
            (kind, value)
            for kind, values, _ in read_there
            if not (person and kind in ("money", "percent", "discount", "dose"))
            for value in values
        )
        wrote = theirs if person else numbers
        wrote.update(v for v in (amount(m.group(0)) for m in WRITTEN.finditer(text)) if v)
        # and every number it spells: "forty minutes" is where "40 minutes" comes from
        wrote.update(value for kind, values, _ in read_there if kind in ("number", "count", "money") for value in values)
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
        elif kind == "link":
            # the business's to give: a link the person pasted is not one the business vouches for
            ok = any(writes_link(text, values[0]) for text in sources)
        elif kind == "email":
            ok = any(re.search(rf"(?<![\w.+-]){re.escape(values[0])}{ENDS}", text, re.I) for text in (*sources, *said))
        elif kind == "number":
            # "seven thirty" is 730 or the hour 7:30, whichever the evidence has
            ok = any(value in numbers or ("time", value) in known for value in values)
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
