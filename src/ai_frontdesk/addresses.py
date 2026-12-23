"""An address as the desk keys a person by: one person, however a system writes their number.

A Brazilian mobile number gained a ninth digit in 2016, and the systems never agreed since: WhatsApp still
reports many accounts without it (55 41 8765-4321), a clinic's software keeps whichever form it was typed
in, and people write it with. Read either way, it would be two people, with the notice going to one and
the answer arriving at the other. So on WhatsApp the desk writes it always with the ninth digit, and keys
the person, the team's numbers and what the agenda says by that one form.

The same goes for the plus sign, the spaces and the punctuation a number is typed with: the channel gives
the digits bare, a clinic's software gives the number as someone wrote it, and it is one person. And for
what a number picks up on the way to that software: a mark of direction no screen shows, copied with it
from a page; the dash an editor puts where a hyphen was typed; the prefix or the ending an integration
names a WhatsApp account with."""

from __future__ import annotations

import unicodedata

WHATSAPP = "whatsapp"
# a Brazilian mobile without its ninth digit: 55, a two-digit area code, and eight digits from 6 to 9
# (a number that starts with 2 to 5 is a landline, which never had one)
MOBILES = "6789"
# what is written around the digits of a phone number, besides spaces and a dash of any kind
MARKS = "+()./"
# what an integration writes before a number (Twilio's "whatsapp:+1207...", a link's "tel:") and after it
# (the account as the unofficial clients name it)
BEFORE = ("whatsapp:", "tel:")
AFTER = ("@c.us", "@s.whatsapp.net")


def digits(number: str) -> str:
    """A phone number as the desk writes it on WhatsApp: the digits, with the country code and no plus sign,
    and a Brazilian mobile with its ninth digit. A digit is written 0 to 9, in whatever script it was typed."""
    d = "".join(str(unicodedata.decimal(c)) for c in number if c.isdecimal())
    if len(d) == 12 and d.startswith("55") and d[4] in MOBILES:
        return d[:4] + "9" + d[4:]
    return d


def canonical(channel: str, address: str) -> str:
    """The address a person is kept under, on their channel. On WhatsApp it is a phone number, kept as its
    digits however it came. What is not a number written out (a name, nothing at all) is left as it came:
    nobody writes from it, and two of them are still two people."""
    if channel != WHATSAPP or not isinstance(address, str):
        return address
    # what is in the text and not on the screen (a mark of direction, a zero-width space, a byte-order mark)
    written = "".join(c for c in address if unicodedata.category(c) != "Cf").strip()
    for before in BEFORE:
        if written[: len(before)].casefold() == before:
            written = written[len(before) :]
    for after in AFTER:
        if written[-len(after) :].casefold() == after:
            written = written[: -len(after)]
    number = any(c.isdecimal() for c in written) and all(
        c.isdecimal() or c.isspace() or c in MARKS or unicodedata.category(c) == "Pd" for c in written
    )
    return digits(address) if number else address
