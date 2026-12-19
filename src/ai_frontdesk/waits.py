"""How long people wait for the team, counted in the team's own hours.

Two things wait on a person from the team: a conversation someone was called to, and a reply the agent
wrote in a subject where the team reads first. `[team]` may give each a limit in minutes, and
`Frontdesk.tick()` tells the team, once per wait, when one is past it.

Outside `[team.hours]` the clock does not run: a message of 22:00 has waited ten minutes at 08:10 the
next morning, not ten hours. A wait for a person ends when the team writes to them or gives the
conversation back, and starts again when the person writes after that."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .config import TeamConfig
from .operator import Notice
from .store import parse_stamp

# the kinds of wait, as `[team]` names their limits: urgent_minutes, person_minutes, draft_minutes
KINDS = ("urgent", "person", "draft")


@dataclass(frozen=True)
class Wait:
    what: str
    contact_id: int
    since: datetime
    # the handoff's number, or the draft's
    ref: int
    subject: str | None = None


def there(team: TeamConfig, local: datetime) -> bool:
    """Whether the team is there at a moment of the business's day."""
    if not team.hours:
        return True
    return any(first <= local.time() < last for first, last in team.hours[local.weekday()])


def minutes(team: TeamConfig, zone, start: datetime, end: datetime) -> float:
    """The minutes of the team's hours between two instants."""
    if end <= start:
        return 0.0
    if not team.hours:
        # in UTC: two moments of one zone subtract as wall clocks, and a night the clocks change is an hour off
        return (end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds() / 60
    a, b = start.astimezone(zone), end.astimezone(zone)
    total, day = 0.0, a.date()
    while day <= b.date():
        for first, last in team.hours[day.weekday()]:
            opens, closes = datetime.combine(day, first, tzinfo=zone), datetime.combine(day, last, tzinfo=zone)
            total += max(0.0, (min(b, closes) - max(a, opens)).total_seconds()) / 60
        day += timedelta(days=1)
    return total


def waiting(store) -> list[Wait]:
    """Every wait in progress: the people a person was called for and has not written to since they last
    wrote, and the replies the agent wrote that nobody has read yet."""
    found = []
    for h in store.open_handoffs():
        since = store.waiting_since(h)
        if since is not None:
            found.append(Wait("urgent" if h.urgent else "person", h.contact_id, since, h.id, h.subject))
    for d in store.pending_drafts(origin="reply"):
        found.append(Wait("draft", d.contact_id, d.at, d.id, d.subject))
    return found


def check(desk) -> int:
    """Tell the team of every wait past its limit, once each. Returns how many it told of."""
    team, zone, now = desk.config.team, desk.config.business.zone, desk.clock()
    told = 0
    for wait in waiting(desk.store):
        limit = team.limit(wait.what)
        waited = minutes(team, zone, wait.since, now)
        if not limit or waited < limit:
            continue
        draft = wait.what == "draft"
        if not desk.store.tell_late("draft" if draft else "handoff", wait.ref, wait.since):
            continue
        what = f"draft {wait.ref} to be read" if draft else "a person"
        desk.notify(
            Notice(
                "late",
                desk.store.contact_by_id(wait.contact_id),
                subject=wait.subject,
                reason=f"{int(waited)} minutes waiting for {what}; the limit is {limit:g}",
                urgent=wait.what == "urgent",
                draft_id=wait.ref if draft else None,
            )
        )
        told += 1
    return told


def answered(store, team: TeamConfig, zone, since: str | None = None) -> dict[str, dict]:
    """How long the team took, by kind of wait, for everything that started on or after `since`: from the
    call to the team's first message (or to the conversation given back), and from a draft to its being
    sent, rewritten or dropped. In minutes of the team's hours."""
    took: dict[str, list[float]] = {what: [] for what in KINDS}
    still = dict.fromkeys(KINDS, 0)
    for row in store.handoff_answers(since):
        what = "urgent" if row["urgent"] else "person"
        if row["answered_at"] is None:
            still[what] += 1
        else:
            took[what].append(minutes(team, zone, parse_stamp(row["opened_at"]), parse_stamp(row["answered_at"])))
    for row in store.draft_answers(since):
        if row["resolved_at"] is None:
            still["draft"] += 1
        else:
            took["draft"].append(minutes(team, zone, parse_stamp(row["created_at"]), parse_stamp(row["resolved_at"])))
    return {what: {"minutes": took[what], "waiting": still[what], "limit": team.limit(what)} for what in KINDS}
