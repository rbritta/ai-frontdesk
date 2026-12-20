"""An address as the desk keys a person by: one person, however a system writes their number.

A Brazilian mobile number gained a ninth digit in 2016, and the systems never agreed since: WhatsApp still
reports many accounts without it (55 41 8765-4321), a clinic's software keeps whichever form it was typed
in, and people write it with. Read either way, it would be two people, with the notice going to one and
the answer arriving at the other. So on WhatsApp the desk writes it always with the ninth digit, and keys
the person, the team's numbers and what the agenda says by that one form."""

from __future__ import annotations

WHATSAPP = "whatsapp"
# a Brazilian mobile without its ninth digit: 55, a two-digit area code, and eight digits from 6 to 9
# (a number that starts with 2 to 5 is a landline, which never had one)
MOBILES = "6789"


def digits(number: str) -> str:
    """A phone number as the desk writes it on WhatsApp: the digits, with the country code and no plus sign,
    and a Brazilian mobile with its ninth digit."""
    d = "".join(c for c in number if c.isdigit())
    if len(d) == 12 and d.startswith("55") and d[4] in MOBILES:
        return d[:4] + "9" + d[4:]
    return d


def canonical(channel: str, address: str) -> str:
    """The address a person is kept under, on their channel. On WhatsApp an address is its digits already
    (the channel and the agenda contract write it so): only the ninth digit is put back."""
    return digits(address) if channel == WHATSAPP and address.isdigit() else address
