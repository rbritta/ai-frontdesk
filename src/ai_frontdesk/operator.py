"""The team's side: where the agent says "someone is needed here" and leaves what it wrote for review.

It is a port. The console prints the notices; a deployment sends them to wherever its people already look
(a group chat, an inbox). The agent never waits on it: a notice is sent and the turn ends."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .store import Contact


@dataclass(frozen=True)
class Notice:
    """Something for the team. `kind` is one of:

    - `handoff`: a person must take this conversation (`urgent` when a signal phrase said so);
    - `draft`: `text` waits for the team to send, edit or drop (`draft_id`): a reply the agent wrote, or a
      message the desk would start (`reason` says about what);
    - `message`: the person wrote while a person has the conversation;
    - `alert`: something the team should know that nobody is waiting on (`reason`): a reminder still
      unanswered, a message that could not be sent and is theirs to pass on, the agenda out of reach;
    - `document`: the person sent a file, and it was kept (`text` names it, `reason` says where and as what).

    `about` is what the agenda knows of the person when someone is called: their next appointment, their last."""

    kind: str
    # None only for an alert about the desk itself
    contact: Contact | None
    text: str = ""
    subject: str | None = None
    reason: str = ""
    urgent: bool = False
    draft_id: int | None = None
    about: tuple[str, ...] = ()


class Operator(Protocol):
    def notify(self, notice: Notice) -> None: ...


@dataclass
class Recorder:
    """Keeps the notices in a list: for tests, and for a channel that shows them itself."""

    notices: list[Notice] = field(default_factory=list)

    def notify(self, notice: Notice) -> None:
        self.notices.append(notice)

    def take(self) -> list[Notice]:
        taken, self.notices = self.notices, []
        return taken
