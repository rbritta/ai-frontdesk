"""Everything the front desk keeps, in one SQLite file: who wrote, what was said on the channel, what the
model was sent, who was called, what each turn cost.

Two records of a conversation live side by side on purpose. `messages` is what people saw: what the person
wrote, what they received, what the team said. `transcript` is what the model is sent, block for block,
and it is only ever appended to: the next request repeats the last one and adds to its end, which is what
keeps the prompt cache warm and what models that sign their reasoning against the conversation require."""

from __future__ import annotations

from .agenda import Agenda
from .base import Contact, Conversation, Draft, Handoff, parse_stamp, stamp, utcnow
from .people import People
from .privacy import Privacy
from .records import Records
from .team import Team

__all__ = ["Contact", "Conversation", "Draft", "Handoff", "Store", "parse_stamp", "stamp", "utcnow"]


class Store(People, Team, Agenda, Records, Privacy):
    """The one SQLite file of a deployment. Safe to share between threads: one connection, one lock."""
