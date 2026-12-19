"""The team's side as lines of text, for a channel where the team reads and writes in a chat.

A notice becomes a short message that names the person and says what can be answered; a line the team
writes back is a command. The console has its own, simpler view of one person; this is the one for a team
that follows everybody from one place.

    queue                  what waits, everyone: the urgent first, then whoever waited longest
    send 12                send draft 12 as written
    send 12 new text       or rewritten
    drop 12 reason         not this one: the agent is told why and writes it again
    keep 12 [text]         make that reason (or this text) guidance for the draft's subject
    guide                  the guidance in force
    guide subject text     a new piece of it
    forget 3               withdraw guidance 3
    say #5 text            write to person 5 yourself
    back #5                give person 5's conversation back to the agent
    clear [#5]             the notes and files of person 5 (or about the desk itself) were read
    who #5                 who person 5 is: their record, their appointments, what happened with them
    who name               the people a name, a phone number or a detail of the record belongs to

People are named by the number the desk gave them (#5), never by a phone number typed by hand."""

from __future__ import annotations

from .agent import Frontdesk, Outbound
from .metrics import NEEDED_A_PERSON
from .operator import Notice, Waiting
from .store import Contact

HELP = __doc__.split("\n\n")[2]


def who(contact: Contact | None) -> str:
    """A person as the team sees them: the desk's number for them, and their name when there is one."""
    if contact is None:
        return "the desk"
    name = contact.name or contact.registration.get("full_name") or contact.registration.get("name")
    return f"#{contact.id} {name}" if name else f"#{contact.id}"


def card(desk: Frontdesk, contact: Contact) -> list[str]:
    """Who a person is, for the team: what the desk has on record about them, a fact per line. Every line is
    read or counted by code, from the store and from the agenda; none is the model's opinion of the person."""
    store, config, zone = desk.store, desk.config, desk.config.business.zone
    lines = [f"{who(contact)} ({contact.channel} {contact.address})"]
    first, last = store.wrote(contact.id)
    if first:
        talked = len(store.conversations(contact.id))
        line = f"wrote first on {first.astimezone(zone):%Y-%m-%d}, last on {last.astimezone(zone):%Y-%m-%d}"
        latest = store.last_conversation(contact.id)
        if latest:
            line += f"; {talked} conversation{'s' if talked != 1 else ''}, the last about {latest[0] or 'nothing routed'} ({latest[1] or 'unanswered'})"
        lines.append(line)
    record = contact.registration
    known = "; ".join(f"{f.label}: {record[f.name]}" for f in config.registration if record.get(f.name))
    if known:
        lines.append(f"on record: {known}")
    gaps = [f.label for f in config.registration if f.required and not record.get(f.name)]
    if gaps:
        lines.append(f"missing from the record: {', '.join(gaps)}")
    lines += desk.about(contact)
    did = store.changes(contact.id)
    if did:
        counts = ", ".join(
            f"{action} {sum(1 for c in did if c['action'] == action)}" for action in ("booked", "moved", "cancelled", "confirmed")
        )
        late = sum(1 for c in did if c["action"] in ("moved", "cancelled") and c["hours_before"] is not None and c["hours_before"] < 24)
        lines.append(f"through the desk: {counts}" + (f"; {late} of the changes less than a day before the appointment" if late else ""))
    theirs = [o["occasion"] for o in store.outreach(contact.id)]
    if "moved" in theirs or "cancelled" in theirs:
        lines.append(f"changed by the team: moved {theirs.count('moved')}, cancelled {theirs.count('cancelled')}")
    kinds = {k.name: k.label for k in config.documents.kinds} if config.documents else {}
    asked, kept = [kinds.get(k, k) for k in store.waiting(contact.id)], len(store.files(contact.id))
    if asked or kept:
        parts = ([f"waiting for {', '.join(asked)}"] if asked else []) + ([f"{kept} file{'s' if kept != 1 else ''} kept"] if kept else [])
        lines.append("documents: " + "; ".join(parts))
    turns = store.turns(contact.id)
    needed = sum(1 for t in turns if t["outcome"] in NEEDED_A_PERSON)
    if turns:
        lines.append(f"a person was needed in {needed} of {len(turns)} turn{'s' if len(turns) != 1 else ''}")
    if contact.opted_out:
        lines.append("asked for no messages the desk starts")
    handoff = store.handoff(contact.id)
    if handoff:
        lines.append(
            f"now: a person has the conversation since {handoff.opened_at.astimezone(zone):%Y-%m-%d %H:%M} [{handoff.subject or 'no subject'}]"
        )
    for draft in store.pending_drafts(contact.id):
        lines.append(f"now: draft {draft.id} waits to be read")
    return lines


def announce(notice: Notice) -> str:
    """A notice as a message for the team, with what can be answered to it."""
    person, c = who(notice.contact), notice.contact
    if notice.kind == "draft":
        about = notice.subject or notice.reason
        return f"{person}, draft {notice.draft_id} [{about}]:\n{notice.text}\n> send {notice.draft_id} | send {notice.draft_id} new text | drop {notice.draft_id} reason"
    if notice.kind == "handoff":
        lines = [f"{'URGENT. ' if notice.urgent else ''}{person} needs a person [{notice.subject or 'no subject'}]: {notice.reason}"]
        if notice.text:
            lines.append(f"They wrote: {notice.text}")
        lines += list(notice.about)
        lines.append(f"> say #{c.id} text | back #{c.id}")
        return "\n".join(lines)
    if notice.kind == "message":
        return f"{person} wrote: {notice.text}\n> say #{c.id} text | back #{c.id}"
    if notice.kind == "document":
        return f"{person} sent a file: {notice.text}: {notice.reason}\n> clear #{c.id}"
    if notice.kind == "late":
        d = notice.draft_id
        answer = f"send {d} | send {d} new text | drop {d} reason" if d else f"say #{c.id} text | back #{c.id}"
        return f"{'URGENT. ' if notice.urgent else ''}LATE. {person}: {notice.reason}\n> {answer}"
    note = f"{person}, note: {notice.reason}" + (f": {notice.text}" if notice.text else "")
    return note + (f"\n> clear #{c.id}" if c else "\n> clear")


def listing(waiting: list[Waiting], zone) -> list[str]:
    """The queue as messages: one per person."""
    if not waiting:
        return ["Nothing is waiting."]
    out = []
    for w in waiting:
        head = f"{'URGENT. ' if w.urgent else ''}{who(w.contact)}, waiting since {w.since.astimezone(zone):%Y-%m-%d %H:%M}"
        out.append("\n\n".join([head, *(announce(n) for n in w.items)]))
    return out


class TeamDesk:
    """Reads the team's lines for one front desk."""

    def __init__(self, desk: Frontdesk):
        self.desk = desk

    def handle(self, line: str) -> tuple[list[str], list[Outbound]]:
        """One line the team wrote. Returns what to answer the team, and what to send to people."""
        command, _, rest = line.strip().partition(" ")
        command, rest = command.lower().lstrip("/"), rest.strip()
        try:
            return self._run(command, rest)
        except (ValueError, LookupError) as e:
            return [f"Not done: {e}"], []

    def _person(self, reference: str) -> Contact:
        return self.desk.store.contact_by_id(number(reference, "a person"))

    def _run(self, command: str, rest: str) -> tuple[list[str], list[Outbound]]:
        desk = self.desk
        first, _, more = rest.partition(" ")
        more = more.strip()
        if command == "queue":
            return listing(desk.queue(), desk.config.business.zone), []
        if command == "send" and first:
            sent = desk.approve(number(first, "a draft"), more or None)
            return [f"Sent to {who(desk.store.contact(sent.channel, sent.address))}."], [sent]
        if command == "drop" and first:
            draft = number(first, "a draft")
            written = desk.store.draft(draft).origin == "reply"
            out = desk.discard(draft, more)
            return [f"Draft {draft} dropped." + (f" `keep {draft}` makes that reason guidance for its subject." if written else "")], out
        if command == "keep" and first:
            return [guidance(desk.keep(number(first, "a draft"), more or None))], []
        if command == "guide":
            if first:
                return [guidance(desk.guide(first, more))], []
            listed = [guidance(g) for g in desk.guidance()]
            return ["\n".join(listed) if listed else "No guidance in force."], []
        if command == "forget" and first:
            gone = number(first, "a piece of guidance")
            return [f"Guidance {gone} withdrawn." if desk.forget(gone) else f"No guidance {gone} in force."], []
        if command == "say" and first and more:
            contact = self._person(first)
            return [], [desk.say(contact.address, more, contact.channel)]
        if command == "back" and first:
            contact = self._person(first)
            given = desk.release(contact.address, contact.channel)
            return [
                f"The agent has {who(contact)}'s conversation again." if given else f"No one had taken {who(contact)}'s conversation."
            ], []
        if command == "who" and rest:
            if rest.startswith("#"):
                return ["\n".join(card(desk, self._person(rest)))], []
            try:  # a bare number is the desk's number for a person, or else a piece of a phone number
                return ["\n".join(card(desk, desk.store.contact_by_id(int(rest))))], []
            except (ValueError, LookupError):
                found = desk.store.find_contacts(rest)
            return ["\n".join(who(c) for c in found) if found else f"Nobody on record matches {rest!r}."], []
        if command == "clear":
            contact = self._person(first) if first else None
            cleared = desk.clear(contact.address, contact.channel) if contact else desk.clear()
            return [f"{cleared} cleared."], []
        return [HELP], []


def number(text: str, what: str) -> int:
    """`12` or `#12` as a number; anything else is the team's slip, said back to them."""
    if not text.lstrip("#").isdigit():
        raise ValueError(f"{what} goes by its number, and {text!r} is not one")
    return int(text.lstrip("#"))


def guidance(g: dict) -> str:
    return f"Guidance {g['id']} for `{g['subject']}` ({g['added_at'][:10]}): {g['text']}"
