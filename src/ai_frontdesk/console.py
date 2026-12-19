"""The front desk in a terminal: you type as the person, and the team's side shows up next to it.

Lines are what the person writes. A line that starts with a slash is the team:

    /team            what is waiting for the team: drafts, and whether a person has the conversation
    /send N [text]   send draft N, as written or as rewritten here
    /drop N          do not send draft N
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
            elif command == "drop":
                self.desk.discard(int(rest))
                self.out(f"team: draft {rest} dropped")
            elif command == "say" and rest:
                self.show([self.desk.say(self.address, rest)])
            elif command == "file" and rest:
                path, _, text = rest.partition(" ")
                kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
                sent = Attachment(Path(path).name, kind, Path(path).read_bytes())
                self.show(self.desk.receive(Inbound(address=self.address, text=text.strip(), name=self.name, files=(sent,))))
            elif command == "tick":
                if not self.show(self.desk.tick()):
                    self.out("team: nothing to send now")
            elif command == "back":
                self.out("team: the agent has the conversation again" if self.desk.release(self.address) else "team: no one had taken it")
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
        contact = store.contact("console", self.address)
        handoff = store.handoff(contact.id)
        drafts = store.pending_drafts(contact.id)
        if handoff:
            self.out(f"team: a person has the conversation ({handoff.reason}); /back returns it to the agent")
        for draft in drafts:
            self.out(f"team: draft {draft.id} [{draft.subject or 'a message the desk starts'}]: {draft.text}")
        for f in store.files(contact.id):
            self.out(f'team: file {f["id"]} [{f["kind"] or "not filed"}] "{f["name"]}" at {f["path"]}')
        if not handoff and not drafts:
            self.out("team: nothing is waiting")


def describe(notice: Notice) -> str:
    """A notice as one line for the team."""
    who = f" for {notice.contact.address}" if notice.contact else ""
    if notice.kind == "draft":
        what = notice.subject or notice.reason
        return f"team: draft {notice.draft_id} [{what}] waits for /send {notice.draft_id} or /drop {notice.draft_id}: {notice.text}"
    if notice.kind == "handoff":
        known = "".join(f"\n      {line}" for line in notice.about)
        return f"team: {'URGENT, ' if notice.urgent else ''}a person is needed [{notice.subject or 'no subject'}]: {notice.reason}{known}"
    if notice.kind == "document":
        return f"team: a file arrived{who}: {notice.text}: {notice.reason}"
    if notice.kind == "alert":
        return f"team: note{who}: {notice.reason}" + (f": {notice.text}" if notice.text else "")
    return f"team: the person wrote while a person has the conversation: {notice.text}"
