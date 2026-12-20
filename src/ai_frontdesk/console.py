"""The front desk in a terminal: you type as the person, and the team's side shows up next to it.

Lines are what the person writes. A line that starts with a slash is the team:

    /team            what waits on the team for this person: drafts, notes, files, a person called
    /queue           what waits on the team, everyone: the urgent first, then whoever waited longest
    /send N [text]   send draft N, as written or as rewritten here
    /drop N reason   do not send draft N: the agent is told why and writes the reply again
    /keep N [text]   make the reason draft N was dropped (or this text) guidance for its subject
    /guide [subject text]  the guidance in force, or a new piece of it for a subject
    /forget N        withdraw guidance N
    /clear           this person's notes and files were read
    /who             who this person is, for the team: their record, their appointments, what happened with them
    /say text        a person from the team writes to the person
    /back            the team gives the conversation back to the agent
    /tick            one pass over the agenda for the messages the desk starts
    /file path [text]  the person sends a file, with or without a message
    /quit
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Callable

from .agent import Frontdesk, Inbound, Outbound
from .files import Attachment
from .operator import Notice, Recorder

HELP = __doc__.split("\n\n", 1)[1].rstrip()


class Console:
    def __init__(self, desk: Frontdesk, address: str = "you", name: str | None = None, out: Callable[[str], None] = print):
        self.desk = desk
        self.address = address
        self.name = name
        self.out = out

    def me(self):
        """The person typing, as the desk knows them."""
        return self.desk.store.contact("console", self.address, self.name)

    def run(self, read: Callable[[str], str] | None = None) -> None:
        read = read or input
        self.out('Type as the person. "/team" shows the team\'s side, "/quit" leaves.')
        while True:
            try:
                line = read("you> ")
            except (EOFError, KeyboardInterrupt):
                return
            if not self.handle(line):
                return

    def handle(self, line: str) -> bool:
        """One line typed. False when it was the one that leaves."""
        line = line.strip()
        if not line:
            return True
        if not line.startswith("/"):
            self.show(self.desk.receive(Inbound(address=self.address, text=line, name=self.name)))
            return True
        command, _, rest = line[1:].partition(" ")
        rest = rest.strip()
        try:
            if command in ("quit", "exit", "q"):
                return False
            if command == "team":
                self.team()
            elif command == "send":
                number, _, text = rest.partition(" ")
                self.show([self.desk.approve(int(number), text.strip() or None)])
            elif command == "queue":
                self.queue()
            elif command == "drop":
                number, _, reason = rest.partition(" ")
                kept = self.desk.store.draft(int(number)).origin == "reply"
                sent = self.desk.discard(int(number), reason)
                self.out(f"team: draft {number} dropped" + (f"; /keep {number} makes that reason guidance for its subject" if kept else ""))
                self.show(sent)
            elif command == "keep":
                number, _, text = rest.partition(" ")
                self.out(guidance(self.desk.keep(int(number), text.strip() or None)))
            elif command == "guide":
                subject, _, text = rest.partition(" ")
                if subject:
                    self.out(guidance(self.desk.guide(subject, text)))
                else:
                    for g in self.desk.guidance():
                        self.out(guidance(g))
                    if not self.desk.guidance():
                        self.out("team: no guidance in force")
            elif command == "forget":
                self.out(f"team: guidance {rest} withdrawn" if self.desk.forget(int(rest)) else f"team: no guidance {rest} in force")
            elif command == "clear":
                self.out(f"team: {self.desk.clear(self.me())} cleared")
            elif command == "who":
                from .team import card

                for line in card(self.desk, self.me()):
                    self.out(f"team: {line}")
            elif command == "say" and rest:
                self.show([self.desk.say(self.me(), rest)])
            elif command == "file" and rest:
                path, _, text = rest.partition(" ")
                kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
                attached = Attachment(Path(path).name, kind, Path(path).read_bytes())
                self.show(self.desk.receive(Inbound(address=self.address, text=text.strip(), name=self.name, files=(attached,))))
            elif command == "tick":
                if not self.show(self.desk.tick()):
                    self.out("team: nothing to send now")
            elif command == "back":
                self.out("team: the agent has the conversation again" if self.desk.release(self.me()) else "team: no one had taken it")
            else:
                self.out(HELP)
        except (ValueError, LookupError, OSError) as e:
            self.out(f"team: {e}")
        return True

    def show(self, sent: list[Outbound]) -> int:
        """Print what went out and what the team was told. Returns how many lines that was."""
        marks = {"reply": "desk", "approved": "desk (fixed message)", "team": "desk (a person)"}
        for message in sent:
            to = "" if message.address == self.address else f" to {message.address}"
            self.out(f"{marks[message.kind]}{to}: {message.text}")
        operator = self.desk.operator
        notices = operator.take() if isinstance(operator, Recorder) else []
        for notice in notices:
            self.out(describe(notice))
        return len(sent) + len(notices)

    def team(self) -> None:
        store = self.desk.store
        contact = self.me()
        handoff = store.handoff(contact.id)
        drafts = store.pending_drafts(contact.id)
        if handoff:
            self.out(f"team: a person has the conversation ({handoff.reason}); /back returns it to the agent")
        for draft in drafts:
            self.out(f"team: draft {draft.id} [{draft.subject or 'a message the desk starts'}]: {draft.text}")
        notes = [n for w in self.desk.queue() if w.contact and w.contact.id == contact.id for n in w.items if n.kind == "alert"]
        for note in notes:
            self.out(describe(note))
        for f in store.files(contact.id):
            self.out(f'team: file {f["id"]} [{f["kind"] or "not filed"}] "{f["name"]}" at {f["path"]}')
        if not handoff and not drafts and not notes:
            self.out("team: nothing is waiting")

    def queue(self) -> None:
        waiting = self.desk.queue()
        zone = self.desk.config.business.zone
        for w in waiting:
            who = w.contact.address + (f" ({w.contact.name})" if w.contact.name else "") if w.contact else "the desk itself"
            self.out(f"team: {'URGENT, ' if w.urgent else ''}{who}, waiting since {w.since.astimezone(zone):%Y-%m-%d %H:%M}:")
            for notice in w.items:
                self.out("  " + describe(notice).removeprefix("team: "))
        if not waiting:
            self.out("team: nothing is waiting")


def guidance(g: dict) -> str:
    """A piece of guidance as one line for the team."""
    return f"team: guidance {g['id']} for `{g['subject']}` ({g['added_at'][:10]}): {g['text']}"


def describe(notice: Notice) -> str:
    """A notice as one line for the team."""
    who = f" for {notice.contact.address}" if notice.contact else ""
    if notice.kind == "draft":
        what = notice.subject or notice.reason
        return f"team: draft {notice.draft_id} [{what}] waits for /send {notice.draft_id} or /drop {notice.draft_id} reason: {notice.text}"
    if notice.kind == "handoff":
        known = "".join(f"\n      {line}" for line in notice.about)
        return f"team: {'URGENT, ' if notice.urgent else ''}a person is needed [{notice.subject or 'no subject'}]: {notice.reason}{known}"
    if notice.kind == "document":
        return f"team: a file arrived{who}: {notice.text}: {notice.reason}"
    if notice.kind == "late":
        return f"team: {'URGENT, ' if notice.urgent else ''}late{who}: {notice.reason}"
    if notice.kind == "alert":
        return f"team: note{who}: {notice.reason}" + (f": {notice.text}" if notice.text else "")
    return f"team: the person wrote while a person has the conversation: {notice.text}"
