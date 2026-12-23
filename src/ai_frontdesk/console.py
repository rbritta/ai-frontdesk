"""The front desk in a terminal: you type as the person, and the team's side shows up next to it.

Lines are what the person writes. A line that starts with a slash is the team: what the team would write
on its chat (`help` there lists it all), and a few lines of the console's own. Where a line names a person,
leaving the person out means the one typing here.

    /queue            what waits on the team, everyone: the urgent first, then whoever waited longest
    /send 12 [text]   send draft 12, as written or as rewritten here
    /drop 12 reason   do not send draft 12: the agent is told why and writes the reply again
    /keep 12 [text]   make the reason draft 12 was dropped (or this text) guidance for its subject
    /guide [subject text]  the guidance in force, or a new piece of it for a subject
    /withdraw 3       withdraw guidance 3
    /say [#5] text    a person from the team writes to the person
    /back [#5]        the team gives the conversation back to the agent
    /clear [#5]       the person's notes and files were read
    /who [#5 | name]  who the person is, for the team: their record, their appointments, what happened with them
    /team             what waits on the team for the person typing here
    /tick             one pass over the agenda for the messages the desk starts
    /file path [text] the person sends a file, with or without a message
    /quit
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Callable

from .agent import Frontdesk, Inbound, Outbound
from .config import COMMANDS
from .files import Attachment
from .model import Unanswered
from .operator import Recorder
from .store import Contact
from .team import TeamDesk, announce, help_text, listing

HELP = __doc__.split("\n\n", 2)[2].rstrip()
# the team's lines about one person that may leave the person out here: then they are about the one typing
FOR_ME = ("back", "clear", "who")


class Console:
    def __init__(self, desk: Frontdesk, address: str = "you", name: str | None = None, out: Callable[[str], None] = print):
        self.desk = desk
        self.address = address
        self.name = name
        self.out = out
        self.team = TeamDesk(desk)

    def me(self) -> Contact:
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
            try:
                self.show(self.desk.receive(Inbound(address=self.address, text=line, name=self.name)))
            except Unanswered as e:  # a scripted model with no reply left
                self.out(f"model: {e}")
            return True
        command, _, rest = line[1:].partition(" ")
        rest = rest.strip()
        if command in ("quit", "exit", "q"):
            return False
        try:
            if command == "team":
                self.waiting()
            elif command == "tick":
                if not self.show(self.desk.tick()):
                    self.out("team: nothing to send now")
            elif command == "file" and rest:
                path, _, text = rest.partition(" ")
                kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
                attached = Attachment(Path(path).name, kind, Path(path).read_bytes())
                self.show(self.desk.receive(Inbound(address=self.address, text=text.strip(), name=self.name, files=(attached,))))
            elif (named := self.desk.config.team.command(command)) in COMMANDS:
                if named == "say" and not rest.startswith("#") or named in FOR_ME and not rest:
                    rest = f"#{self.me().id} {rest}".strip()
                lines, sent = self.team.handle(f"{command} {rest}")
                if lines == [help_text(self.desk.config.team)]:
                    self.out(HELP)  # a line the team's reader did not take: what can be typed here
                    return True
                for text in lines:
                    self.said(text)
                self.show(sent)
            else:
                self.out(HELP)
        except OSError as e:
            self.out(f"team: {e}")
        return True

    def said(self, text: str) -> None:
        """A message to the team, as the team reads it on a chat: the commands it suggests are typed here
        after a slash."""
        for i, line in enumerate(text.splitlines()):
            if line.startswith("> "):
                line = "> " + " | ".join("/" + part for part in line[2:].split(" | "))
            self.out((("team: " if i == 0 else "      ") + line).rstrip())

    def show(self, sent: list[Outbound]) -> int:
        """Print what went out and what the team was told. Returns how many messages that was."""
        marks = {"reply": "desk", "approved": "desk (fixed message)", "team": "desk (a person)"}
        for message in sent:
            to = "" if message.address == self.address else f" to {message.address}"
            self.out(f"{marks[message.kind]}{to}: {message.text}")
        operator = self.desk.operator
        notices = operator.take() if isinstance(operator, Recorder) else []
        for notice in notices:
            self.said(announce(notice, self.desk.config.team))
        return len(sent) + len(notices)

    def waiting(self) -> None:
        """What waits on the team for the person typing here."""
        me = self.me().id
        mine = [w for w in self.desk.queue() if w.contact and w.contact.id == me]
        for text in listing(mine, self.desk.config.business.zone, self.desk.config.team):
            self.said(text)
