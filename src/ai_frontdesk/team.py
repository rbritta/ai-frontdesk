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
    withdraw 3             withdraw guidance 3
    say #5 text            write to person 5 yourself
    back #5                give person 5's conversation back to the agent
    clear [#5]             the notes and files of person 5 (or about the desk itself) were read
    who #5                 who person 5 is: their record, their appointments, what happened with them
    who name               the people a name, a phone number or a detail of the record belongs to

People are named by the number the desk gave them (#5), never by a phone number typed by hand. Every text
here is the business's to word ([team.messages]), and every command may go by other names ([team.commands]):
the defaults are in config.TEAM_TEXTS."""

from __future__ import annotations

import re

from .agent import Frontdesk, Outbound
from .config import COMMANDS, TeamConfig, name_in
from .metrics import NEEDED_A_PERSON
from .numerals import past, whole
from .operator import Notice, Waiting
from .store import Contact

PLAIN = TeamConfig()
# a line of the help: its indent, the command as it is written, and what it does after a gap of 2 or more
COLUMNS = re.compile(r"(\s*)(\S.*?)(?: {2,}|\t+)(\S.*)")


def help_text(team: TeamConfig = PLAIN) -> str:
    """The commands by the names the team writes them with, and what each does, in two columns."""
    lines = team.text("help", **{command: team.name_of(command) for command in COMMANDS}).splitlines()
    rows = [COLUMNS.fullmatch(line) for line in lines]
    width = max((len(m[2]) for m in rows if m), default=0) + 3
    return "\n".join(f"{m[1]}{m[2].ljust(width)}{m[3]}" if m else line for m, line in zip(rows, lines))


HELP = help_text()


def who(contact: Contact | None, team: TeamConfig = PLAIN) -> str:
    """A person as the team sees them: the desk's number for them, and their name when there is one."""
    if contact is None:
        return team.text("desk")
    name = contact.name or name_in(contact.registration, team.named)
    return f"#{contact.id} {name}" if name else f"#{contact.id}"


def card(desk: Frontdesk, contact: Contact) -> list[str]:
    """Who a person is, for the team: what the desk has on record about them, a fact per line. Every line is
    read or counted by code, from the store and from the agenda; none is the model's opinion of the person."""
    store, config, zone, words = desk.store, desk.config, desk.config.business.zone, desk.config.team
    lines = [f"{who(contact, words)} ({contact.channel} {contact.address})"]
    first, last = store.wrote(contact.id)
    if first and last:
        talked = len(store.conversations(contact.id))
        line = words.text("card_wrote", first=f"{first.astimezone(zone):%Y-%m-%d}", last=f"{last.astimezone(zone):%Y-%m-%d}")
        latest = store.last_conversation(contact.id)
        if latest:
            subject, outcome = latest[0] or words.text("nothing_routed"), latest[1] or words.text("unanswered")
            line += words.text("card_talked", count=talked, s=_s(talked), subject=subject, outcome=outcome)
        lines.append(line)
    record = contact.registration
    known = "; ".join(f"{f.label}: {record[f.name]}" for f in config.registration if record.get(f.name))
    if known:
        lines.append(words.text("card_record", fields=known))
    gaps = [f.label for f in config.registration if f.required and not record.get(f.name)]
    if gaps:
        lines.append(words.text("card_missing", fields=", ".join(gaps)))
    lines += desk.about(contact)
    did = store.changes(contact.id)
    if did:
        counts = {action: sum(1 for c in did if c["action"] == action) for action in ("booked", "moved", "cancelled", "confirmed")}
        late = sum(1 for c in did if c["action"] in ("moved", "cancelled") and c["hours_before"] is not None and c["hours_before"] < 24)
        lines.append(words.text("card_changes", **counts) + (words.text("card_late_changes", count=late) if late else ""))
    theirs = [o["occasion"] for o in store.outreach(contact.id)]
    if "moved" in theirs or "cancelled" in theirs:
        lines.append(words.text("card_team_changes", moved=theirs.count("moved"), cancelled=theirs.count("cancelled")))
    kinds = {k.name: k.label for k in config.documents.kinds} if config.documents else {}
    asked, kept = [kinds.get(k, k) for k in store.waiting(contact.id)], len(store.files(contact.id))
    if asked or kept:
        parts = [words.text("card_waiting_for", kinds=", ".join(asked))] if asked else []
        parts += [words.text("card_files", count=kept, s=_s(kept))] if kept else []
        lines.append(words.text("card_documents", what="; ".join(parts)))
    turns = store.turns(contact.id)
    needed = sum(1 for t in turns if t["outcome"] in NEEDED_A_PERSON)
    if turns:
        lines.append(words.text("card_needed", count=needed, turns=len(turns), s=_s(len(turns))))
    if contact.opted_out:
        lines.append(words.text("card_opted_out"))
    handoff = store.handoff(contact.id)
    if handoff:
        since = f"{handoff.opened_at.astimezone(zone):%Y-%m-%d %H:%M}"
        lines.append(words.text("card_handoff", since=since, subject=handoff.subject or words.text("no_subject")))
    for draft in store.pending_drafts(contact.id):
        lines.append(words.text("card_draft", draft=draft.id))
    return lines


def _s(count: int) -> str:
    return "" if count == 1 else "s"


def announce(notice: Notice, team: TeamConfig = PLAIN) -> str:
    """A notice as a message for the team, with what can be answered to it."""
    person, c = who(notice.contact, team), notice.contact
    names = {command: team.name_of(command) for command in ("send", "drop", "say", "back", "clear")}
    urgent = team.text("urgent") if notice.urgent else ""

    def answer(draft=None) -> str:
        if draft:
            return team.text("answer_draft", draft=draft, **names)
        return team.text("answer_person", number=c.id if c else "", **names)

    if notice.kind == "draft":
        about = notice.subject or notice.reason
        return team.text("draft", person=person, draft=notice.draft_id, about=about, text=notice.text) + "\n" + answer(notice.draft_id)
    # a message that comes with a reason is the emergency written while the team had the conversation, and
    # no line among others: it reads as the call for a person it is, urgent and with why
    if notice.kind == "handoff" or (notice.kind == "message" and notice.reason):
        lines = [
            team.text("handoff", urgent=urgent, person=person, subject=notice.subject or team.text("no_subject"), reason=notice.reason)
        ]
        if notice.text:
            lines.append(team.text("they_wrote", text=notice.text))
        lines += list(notice.about)
        lines.append(answer())
        return "\n".join(lines)
    if notice.kind == "message":
        return team.text("message", person=person, text=notice.text) + "\n" + answer()
    if notice.kind == "document":
        return (
            team.text("document", person=person, text=notice.text, reason=notice.reason)
            + "\n"
            + team.text("answer_clear", number=c.id if c else "", **names)
        )
    if notice.kind == "late":
        late = team.text("late_notice", urgent=urgent, late=team.text("late"), person=person, reason=notice.reason)
        return late + "\n" + answer(notice.draft_id)
    note = (
        team.text("note_text", person=person, reason=notice.reason, text=notice.text)
        if notice.text
        else team.text("note", person=person, reason=notice.reason)
    )
    return note + "\n" + (team.text("answer_clear", number=c.id, **names) if c else team.text("answer_clear_desk", **names))


def listing(waiting: list[Waiting], zone, team: TeamConfig = PLAIN) -> list[str]:
    """The queue as messages: one per person."""
    if not waiting:
        return [team.text("nothing_waiting")]
    out = []
    for w in waiting:
        since = f"{w.since.astimezone(zone):%Y-%m-%d %H:%M}"
        head = team.text("waiting_since", urgent=team.text("urgent") if w.urgent else "", person=who(w.contact, team), since=since)
        out.append("\n\n".join([head, *(announce(n, team) for n in w.items)]))
    return out


class TeamDesk:
    """Reads the team's lines for one front desk."""

    def __init__(self, desk: Frontdesk):
        self.desk = desk

    def handle(self, line: str) -> tuple[list[str], list[Outbound]]:
        """One line the team wrote. Returns what to answer the team, and what to send to people."""
        words = self.desk.config.team
        command, rest = parted(line)
        command = words.command(command.lower().lstrip("/"))
        try:
            return self._run(command, rest)
        except (ValueError, LookupError) as e:
            return [words.text("not_done", why=e)], []

    def _person(self, reference: str) -> Contact:
        return self.desk.person(number(reference, "a person"))

    def _run(self, command: str, rest: str) -> tuple[list[str], list[Outbound]]:
        desk, words = self.desk, self.desk.config.team
        first, more = parted(rest)
        if command == "queue":
            return listing(desk.queue(), desk.config.business.zone, words), []
        if command == "send" and first:
            sent = desk.approve(number(first, "a draft"), more or None)
            return [words.text("sent", person=who(desk.store.contact(sent.channel, sent.address), words))], [sent]
        if command == "drop" and first:
            draft = number(first, "a draft")
            written = desk.store.draft(draft).origin == "reply"
            out = desk.discard(draft, more)
            return [
                words.text("dropped_keep", draft=draft, keep=words.name_of("keep")) if written else words.text("dropped", draft=draft)
            ], out
        if command == "keep" and first:
            return [guidance(desk.keep(number(first, "a draft"), more or None), words)], []
        if command == "guide":
            if first:
                return [guidance(desk.guide(first, more), words)], []
            listed = [guidance(g, words) for g in desk.guidance()]
            return ["\n".join(listed) if listed else words.text("no_guidance")], []
        if command == "withdraw" and first:
            gone = number(first, "a piece of guidance")
            return [words.text("withdrawn" if desk.withdraw(gone) else "not_in_force", number=gone)], []
        if command == "say" and first and more:
            contact = self._person(first)
            return [], [desk.say(contact, more)]
        if command == "back" and first:
            contact = self._person(first)
            given = desk.release(contact)
            return [words.text("given_back" if given else "not_taken", person=who(contact, words))], []
        if command == "who" and rest:
            if rest.startswith("#"):
                return ["\n".join(card(desk, self._person(rest)))], []
            try:  # a bare number is the desk's number for a person, or else a piece of a phone number
                return ["\n".join(card(desk, desk.person(number(rest, "a person"))))], []
            except (ValueError, LookupError):
                found = desk.store.find_contacts(rest)
            return ["\n".join(who(c, words) for c in found) if found else words.text("nobody", text=rest)], []
        if command == "clear":
            chosen = self._person(first) if first else None
            cleared = desk.clear(chosen)
            return [words.text("cleared", count=cleared)], []
        return [help_text(words)], []


def parted(text: str) -> tuple[str, str]:
    """The first word of what the team wrote, and what follows it. A word ends at any white space, not at a
    space only: on a phone, what follows a command's number is often written on the line below it. A break
    further on is the text's own, and stays."""
    word, *rest = text.split(None, 1) or [""]
    return word, rest[0].strip() if rest else ""


def number(text: str, what: str) -> int:
    """`12` or `#12` as a number; anything else is the team's slip, said back to them."""
    found = whole(text.lstrip("#"))
    if found is None and past(text.lstrip("#")):
        raise ValueError("that number is past any the desk has given")
    if found is None:
        raise ValueError(f"{what} goes by its number, and {text!r} is not one")
    return found


def guidance(g: dict, team: TeamConfig = PLAIN) -> str:
    return team.text("guidance", number=g["id"], subject=g["subject"], date=g["added_at"][:10], text=g["text"])
