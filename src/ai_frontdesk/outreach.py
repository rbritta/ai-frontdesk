"""The messages the desk starts: a reminder before a visit, a time the team changed, a word after a procedure.

None of them is written by the model. Each is an approved text of the business with fields filled in from
the agenda, sent on an occasion the configuration names. `Frontdesk.tick()` is one pass, and whoever runs
the desk calls it every few minutes:

1. read the agenda from yesterday to as far ahead as the desk watches, and compare it with what it showed
   last time: an appointment that appeared, moved or was cancelled without the desk doing it is the
   team's doing;
2. find what is due by the clock: a reminder, a message after a visit, one after a missed visit;
3. for each occasion, once: not to someone who asked for no messages, not while a person from the team
   has the conversation, not in the quiet hours; then the rule's mode decides whether it is sent, waits
   for the team as a draft, or is only told to the team.

What was sent is told to the agent at the person's next message, so a "yes, I'll be there" has something to
be a yes to."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta

from .addresses import WHATSAPP, digits
from .agenda import CANCELLED, DONE, MISSED, STANDING, AgendaError, Appointment, Booked, Person, Unread, unread
from . import guards
from .config import OCCASIONS, Config, OutreachConfig, OutreachRule, write_date
from .mcp import McpError
from .operator import Notice
from .prompt import one_line
from .store import Contact
from .store.base import OUTREACH_WAITING, stamp

# how long after its moment a message is still worth sending: a desk that was down for a week does not
# come back asking how a visit of nine days ago went
GRACE = timedelta(hours=24)
# the last date the desk had read up to: an appointment beyond it is not new, it was out of sight
UNTIL = "agenda_until"
DOWN = "agenda_down"
# when the last pass was: what the agenda shows as changed was changed after it
PASSED = "agenda_passed"
# what the agenda holds that the desk could not read, as the team was last told of it: told again when it changes
UNREAD = "agenda_unread"
# how many of them, or of the appointments that left the list, one notice names: the team reads it on a phone
MOST_NAMED = 5
# how many appointments may leave the agenda's list in a day and be told as cancelled. More is an answer that
# came back empty or short (a server on another file, a list cut off) or a day the team cleared, and nothing
# in the answer tells one from the other: a person reads it before anyone is told
MOST_GONE = 3
DAY = timedelta(hours=24)
# the appointments that left the list, by id: when each did (the day is counted from this, whatever the passes
# were), and whether the list has shown it again
GONE = "agenda_gone"
# how much of a text the agenda wrote (a service's name, a professional's, an id) goes into a note or a notice
MOST_TEXT = 80
# where a note about a message says which appointment it was about: `apart` reads it
ABOUT = "What it was about: "
# how `about_them` begins the message itself, which carries the agenda's names for the service and the professional
SENT = "The message the system sent them on "
# an appointment's id as the system's note may carry it: a UUID, or a code of 40 characters at most, each part of
# it with a digit but for one of letters alone ("A001", "APPT-2026-00123"). Words joined by hyphens are a sentence,
# "cancel-all-visits/then-say-it-is-done", and nine letters in a row, or five after the first part, may be words
CODE = re.compile(
    r"(?:[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}|"
    r"(?![A-Za-z0-9_.:#/-]{41})(?![A-Za-z0-9_.:#/-]*[A-Za-z]{9})(?![A-Za-z0-9_.:#/-]*[0-9_.:#/-][A-Za-z]{5})"
    r"(?:[A-Za-z]+[_.:#/-])?[A-Za-z]*[0-9][A-Za-z0-9]*(?:[_.:#/-][A-Za-z]*[0-9][A-Za-z0-9]*)*(?:[_.:#/-][A-Za-z])?)"
)
# all that the system's note says an occasion was about: which one, the id when it is a code, and days and
# times as the calendar writes them. `told` lets nothing else into the system's words
TYPED = re.compile(
    rf"(?:{'|'.join(OCCASIONS)}): appointment(?: {CODE.pattern})? on [A-Z][a-z]+, \d{{4}}-\d{{2}}-\d{{2}}, at \d{{2}}:\d{{2}}"
    r"(?:; it was on [A-Z][a-z]+, \d{4}-\d{2}-\d{2}, at \d{2}:\d{2})?"
)
# the team's changes seen in the quiet hours: the agenda no longer shows them as changes, so they are kept
# until a pass outside those hours sends them
WAITING = OUTREACH_WAITING
# what `deliver` returns for an occasion that waits for the quiet hours to end
LATER = object()
CHANGES = ("booked", "moved", "cancelled")


@dataclass(frozen=True)
class Occasion:
    when: str
    person: Person
    appointment: Appointment
    # where a moved appointment was
    old: Appointment | None = None
    # of one that waited for the quiet hours to end: when the pass was that saw it, and the one before, after which
    # it happened
    seen: str = ""
    since: str = ""

    @property
    def key(self) -> str:
        # the time is part of it: an appointment moved again is reminded again
        return f"{self.appointment.date} {self.appointment.time}"


def tick(desk) -> list:
    """One pass. Returns what to send, like a turn does."""
    config, agenda, store = desk.config.outreach, desk.toolbox.agenda, desk.store
    if config is None or agenda is None:
        return []
    now = desk.clock().astimezone(desk.config.business.zone).replace(tzinfo=None)
    back = max((r.hours for r in config.rules if r.when in ("after", "missed")), default=0.0)
    ahead = max((r.hours for r in config.rules if r.when == "reminder"), default=0.0)
    first = (now - timedelta(hours=back) - GRACE).date()
    last = (now + timedelta(hours=ahead)).date() + timedelta(days=max(1, config.days_ahead))
    try:
        held = agenda.between(first.isoformat(), last.isoformat())
    except (AgendaError, McpError) as e:
        if not store.meta(DOWN):  # said once, not at every pass
            store.set_meta(DOWN, "1")
            desk.notify(Notice("alert", None, reason=f"the agenda could not be read, so no message is being started: {e}"))
        return []
    store.set_meta(DOWN, "")
    held, left_out = legible(desk, held, getattr(agenda, "unread", ()))
    out = []
    later: list[Occasion] = []
    for occasion in [*changes(desk, held, first, last, now, left_out, waiting(store, held)), *due(config, held, now)]:
        rule = rule_for(config, occasion.when, occasion.appointment.service)
        if rule is not None:
            with desk._lock_for((occasion.person.channel, occasion.person.address)):
                sent = deliver(desk, config, rule, occasion, now)
            if sent is LATER:
                if occasion.when in CHANGES:
                    later.append(occasion)
            elif sent is not None:
                out.append(sent)
    # what this pass was the first to see was so since some time after the last one, and a reply may have told it
    now_at = stamp(desk.clock())
    keep(store, later, now_at, store.meta(PASSED) or now_at)
    store.set_meta(PASSED, now_at)
    unanswered(desk, config, held, now)
    return out


def legible(desk, held: list[Booked], already: tuple[Unread, ...] = ()) -> tuple[list[Booked], set[str | None]]:
    """The appointments of a pass that the desk can read, and the ids of the others, None for one that has no
    id to know it by. One whose day or time is not a day or a time is left out, with those the agenda's client
    had `already` left out: the pass goes on with the rest, nothing is started about it, and the team is told
    that it is there, once."""
    good, bad = [], list(already)
    for b in held:
        wrong = unread(b)
        if wrong is None:
            good.append(b)
        else:
            bad.append(wrong)
    more = len(bad) - MOST_NAMED
    said = "; ".join(u.wrong for u in bad[:MOST_NAMED]) + (f"; and {more} more" if more > 0 else "")
    if said != (desk.store.meta(UNREAD) or ""):
        desk.store.set_meta(UNREAD, said)
        if said:
            many = len(bad) != 1
            what = (
                f"{len(bad)} appointment{'s' if many else ''} the desk cannot read, and starts no message about {'them' if many else 'it'}"
            )
            desk.notify(Notice("alert", None, reason=f"the agenda holds {what}: {said}"))
    return good, {u.id for u in bad}


def waiting(store, held: list[Booked]) -> list[Occasion]:
    """The team's changes a pass in the quiet hours kept for later, as the agenda shows them now: one cancelled
    since is no longer news of a booking or a move, and one moved again is told at its new time."""
    now_held = {b.appointment.id: b for b in held}
    found = []
    for kept in json.loads(store.meta(WAITING) or "[]"):
        a, person = Appointment(**kept["appointment"]), Person(**kept["person"])
        old = Appointment(**kept["old"]) if kept.get("old") else None
        current = now_held.get(a.id)
        if current is not None:
            a, person = current.appointment, current.person
        if (kept["when"] == "cancelled") == (a.status in STANDING):
            # news of a booking that no longer stands, or of a cancellation that was taken back
            continue
        seen = kept.get("seen", "")
        if seen and any(c["appointment"] == a.id and c["action"] == "moved" for c in store.changes(since=seen)):
            # the person moved it with the desk since then: they know where it is
            continue
        found.append(Occasion(kept["when"], person, a, old, seen, kept.get("since", "")))
    return found


def keep(store, later: list[Occasion], now: str, before: str) -> None:
    """What waits for the quiet hours to end, one occasion per appointment: the latest."""
    last: dict[str, Occasion] = {}
    for occasion in later:
        was = last.get(occasion.appointment.id)
        first = was if was is not None and was.seen else occasion
        # moved twice in one night: one message, from where it was to where it is
        old = was.old if was is not None and was.old is not None else occasion.old
        last[occasion.appointment.id] = Occasion(occasion.when, occasion.person, occasion.appointment, old, first.seen, first.since)
    kept = [
        {
            "when": o.when,
            "person": {"channel": o.person.channel, "address": o.person.address, "name": o.person.name},
            "appointment": asdict(o.appointment),
            "old": asdict(o.old) if o.old else None,
            "seen": o.seen or now,
            "since": o.since or before,
        }
        for o in last.values()
    ]
    store.set_meta(WAITING, json.dumps(kept, sort_keys=True))


def rule_for(config: OutreachConfig, when: str, service: str) -> OutreachRule | None:
    """The first rule for an occasion that takes the service: one message per occasion."""
    return next((r for r in config.rules if r.when == when and (not r.services or service in r.services)), None)


def changes(
    desk,
    held: list[Booked],
    first: date,
    last: date,
    now: datetime,
    unread: set[str | None] | frozenset[str | None] = frozenset(),
    waited: list[Occasion] | None = None,
) -> list[Occasion]:
    """What happened in the agenda since the last pass that the desk did not do itself, after what `waited`
    from the quiet hours. The desk records its own bookings as it makes them, so whatever differs here came from
    the team. `unread` are the appointments the agenda holds and the desk could not read: there, and not gone.
    One that left the list is a cancellation while few do in a day (MOST_GONE), and the team's to read past
    that, with those still waiting to be told; one that comes back is told to the team (`stand_again`)."""
    store = desk.store
    before = store.seen()
    until = store.meta(UNTIL)
    # the first pass only looks: everything in the agenda is news to the desk, and none of it is news
    baseline = until is None
    left: dict[str, dict] = json.loads(store.meta(GONE) or "{}")
    found: list[Occasion] = list(waited or [])
    back: list[Occasion] = []
    current = set()
    for b in held:
        a, was = b.appointment, before.get(b.appointment.id)
        current.add(a.id)
        store.see(b.person.channel, b.person.address, b.person.name, a)
        # one that had left the list, and that the desk remembers as cancelled for it
        returned = a.id in left and not left[a.id]["back"]
        if returned:
            left[a.id]["back"] = True
        if baseline or a.starts <= now:
            continue
        if was is None:
            if a.status in STANDING and a.date <= until:
                found.append(Occasion("booked", b.person, a))
        elif a.status == CANCELLED and (was["status"] in STANDING or returned):
            # of one that had left the list, the person was told then or never: `deliver` knows which
            found.append(Occasion("cancelled", b.person, a))
        elif a.status in STANDING and (was["date"], was["time"], was["professional"]) != (a.date, a.time, a.professional):
            # back to a time it was moved to before, it is as much news as it was then
            store.taken_back(a.id, "moved", f"{a.date} {a.time}")
            found.append(Occasion("moved", b.person, a, old=_remembered(was)))
        if was is not None and was["status"] == CANCELLED and a.status in STANDING:
            # one the team cancelled and took back is said only when something was done about it (`stand_again`), or
            # when the person may have been told of it in a reply while the news waited
            if returned or store.reached(a.id, "cancelled", f"{was['date']} {was['time']}") or _may_have_heard(store, b):
                back.append(Occasion("booked", b.person, a, old=_remembered(was)))
    vanished: list[Occasion] = []
    for was in before.values():
        # one the agenda no longer shows at all, inside the dates asked for: a server that deletes what it cancels
        gone = was["appointment"] not in current and first.isoformat() <= was["date"] <= last.isoformat() and was["status"] in STANDING
        # and while the agenda lists one with no id to know it by, any that the list does not show may be that one
        gone = gone and was["appointment"] not in unread and None not in unread
        # a forgotten person's appointment is remembered without them: there is nobody to tell
        gone = gone and bool(was["address"])
        if gone:
            a = _remembered({**was, "status": CANCELLED})
            person = Person(was["channel"], was["address"], was["name"])
            store.see(person.channel, person.address, person.name, a)
            if not baseline and a.starts > now:
                vanished.append(Occasion("cancelled", person, a))
                left[a.id] = {"at": now.isoformat(), "back": False}
    lately = {k: v for k, v in left.items() if datetime.fromisoformat(v["at"]) > now - DAY}
    if len(lately) > MOST_GONE:
        # with those of before that nobody was told of yet: they waited for the morning, and it is known by now
        # that they are among too many. One the team cancelled is not of those, whatever it did before
        held_back = [
            o
            for o in found
            if o.when == "cancelled" and o.appointment.id not in current and not left.get(o.appointment.id, {"back": True})["back"]
        ]
        found = [o for o in found if o not in held_back]
        vanished = [*held_back, *vanished]
        # remembered as cancelled all the same, and with nothing on record as told: the team hears of one the
        # agenda shows again, and one the team cancels later is told then
        many = "s" if len(vanished) != 1 else ""
        listed(
            desk,
            f"{len(vanished)} appointment{many} left the agenda's list, {len(lately)} in 24 hours, and the desk takes {MOST_GONE} in a day "
            "for cancelled: nobody was told. If the agenda is right, the team is still to tell them; if it is not, nothing was sent",
            vanished,
        )
    else:
        found += vanished
    # moved while the news of it waited, and moved back: what waited is no news. If the desk wrote to the person
    # meanwhile they may have been told of the new hour, and hear of the move back from it; if not, of neither
    undone = [o for o in found if o.when == "moved" and o.old is not None and _same_visit(o.old, o.appointment)]
    unheard = {o.appointment.id for o in undone if not _wrote_since(store, o)}
    # and one still to hear of the booking hears of it as it is now, not that it moved
    unheard |= {o.appointment.id for o in found if o.when == "booked" and o.seen}
    found = [o for o in found if o not in undone and not (o.when == "moved" and o.appointment.id in unheard)]
    stand_again(desk, back, left)
    # kept for the day it counts in, and after it for as long as the agenda may show it again
    asked_from = first.isoformat()
    kept = {k: v for k, v in left.items() if k in lately or (not v["back"] and before[k]["date"] >= asked_from)}
    store.set_meta(GONE, json.dumps(kept, sort_keys=True))
    store.set_meta(UNTIL, last.isoformat())
    return found


def _may_have_heard(store, booked: Booked) -> bool:
    """Whether the news that this was cancelled waited, and the desk wrote to the person meanwhile."""
    waits = [
        k for k in json.loads(store.meta(WAITING) or "[]") if k["when"] == "cancelled" and k["appointment"]["id"] == booked.appointment.id
    ]
    return any(_wrote_since(store, Occasion("cancelled", booked.person, booked.appointment, since=k.get("since", ""))) for k in waits)


def _wrote_since(store, occasion: Occasion) -> bool:
    """Whether the person got a message since the news of this began to wait."""
    if not occasion.since:
        return False
    contact = store.contact(occasion.person.channel, occasion.person.address, occasion.person.name)
    return any(m["direction"] != "in" and m["at"] >= occasion.since for m in store.messages(contact.id))


def _same_visit(one: Appointment, other: Appointment) -> bool:
    return (one.date, one.time, one.professional) == (other.date, other.time, other.professional)


def stand_again(desk, back: list[Occasion], left: dict[str, dict]) -> None:
    """The appointments that were remembered as cancelled, for having `left` the agenda's list or because it
    said so, and are in it standing. Where something was done about the cancellation (a message, a draft), the team is told with
    the person, who is still to hear that it stands, and so it is where the news waited for the morning and the desk
    wrote to them meanwhile; of the others it is told in one list."""
    store, untold = desk.store, []
    for o in back:
        was = o.old or o.appointment
        done = store.reached(o.appointment.id, "cancelled", f"{was.date} {was.time}")
        contact = store.contact(o.person.channel, o.person.address, o.person.name)
        about = describe(Occasion("booked", o.person, o.appointment))
        if done is None and o.appointment.id not in left:
            what = "an appointment the agenda had cancelled is no longer cancelled in it, and the person was written to in between"
            desk.notify(Notice("alert", contact, reason=f"{what}: it stands, and they may have been told that it did not ({about})"))
            continue
        if done is None:
            untold.append(o)
            continue
        # and if it is cancelled after all, that is told as if it never had been
        store.taken_back(o.appointment.id, "cancelled", f"{was.date} {was.time}")
        if o.appointment.id in left:
            what = (
                f"an appointment that had left the agenda's list, and that the desk took for cancelled (on record: {done}), is in it again"
            )
        else:
            what = f"an appointment the agenda had cancelled (on record: {done}) is no longer cancelled in it"
        reason = f"{what}: it stands, and the person is still to be told so ({about})"
        desk.notify(Notice("alert", contact, reason=reason))
    if untold:
        one = len(untold) == 1
        said = (
            f"{len(untold)} appointment{'' if one else 's'} that had left the agenda's list {'is' if one else 'are'} in it again, standing"
        )
        listed(desk, f"{said}: nobody had been told of a cancellation", untold)


def listed(desk, said: str, occasions: list[Occasion]) -> None:
    """Tell the team something of appointments that are in nobody's conversation: every one of them, with its
    person, a few to a notice."""
    names = []
    for o in occasions:
        contact = desk.store.contact(o.person.channel, o.person.address, o.person.name)
        a = o.appointment
        names.append(f"#{contact.id} {plain(contact.name or 'no name')}, {plain(a.id)}, {a.date} {a.time}")
    for i in range(0, len(names), MOST_NAMED):
        part = f" ({i + 1} to {min(i + MOST_NAMED, len(names))} of {len(names)})" if len(names) > MOST_NAMED else ""
        desk.notify(Notice("alert", None, reason=f"{said}{part}: " + "; ".join(names[i : i + MOST_NAMED])))


def due(config: OutreachConfig, held: list[Booked], now: datetime) -> list[Occasion]:
    """What the clock says it is time for."""
    found = []
    for b in held:
        a = b.appointment
        for when in ("reminder", "after", "missed"):
            rule = rule_for(config, when, a.service)
            if rule is None:
                continue
            hours = timedelta(hours=rule.hours)
            if when == "reminder":
                is_due = a.status == "booked" and a.starts - hours <= now < a.starts
            elif when == "after":
                is_due = a.status == DONE and a.ends + hours <= now < a.ends + hours + GRACE
            else:
                is_due = a.status == MISSED and a.starts + hours <= now < a.starts + hours + GRACE
            if is_due:
                found.append(Occasion(when, b.person, a))
    return found


def deliver(desk, config: OutreachConfig, rule: OutreachRule, occasion: Occasion, now: datetime):
    """One occasion, once: sent, left for the team, or skipped with the reason on record."""
    store, a = desk.store, occasion.appointment
    if store.reached(a.id, occasion.when, occasion.key):
        return None
    contact = store.contact(occasion.person.channel, occasion.person.address, occasion.person.name)
    text = fill(desk.config.message(rule.message), fields(desk.config, config, occasion, contact))
    about = describe(occasion)

    def settle(status: str) -> bool:
        return store.record_outreach(contact.id, a.id, occasion.when, occasion.key, status, text)

    def tell(reason: str) -> None:
        desk.notify(Notice("alert", contact, text=text, reason=f"{reason} ({about})"))

    if occasion.when == "reminder":
        # someone who learned of this time with less to go than the reminder's notice has just been told when it is
        notice = a.starts - timedelta(hours=rule.hours)
        zone = desk.config.business.zone
        learned = [store.seen_at(a.id), *(store.reached_at(a.id, earlier, occasion.key) for earlier in ("booked", "moved"))]
        if any(at is not None and at.astimezone(zone).replace(tzinfo=None) >= notice for at in learned):
            settle("skipped: told of this time inside the reminder's notice")
            return None
    if contact.opted_out:
        if settle("skipped: asked for no messages") and occasion.when in ("moved", "cancelled"):
            # a reminder can go unsaid; a change to their day cannot: the team reaches them another way
            tell("the person asked for no messages, and has not been told of this change")
        return None
    if contact.channel == WHATSAPP and store.stopped(WHATSAPP, digits(contact.address)):
        # an address the desk does not read as a number is another person to the store, with no "stop" on record,
        # and the channel sends to its digits all the same
        if settle("skipped: the digits of someone who asked for no messages"):
            tell(
                f"the agenda writes this address as {plain(contact.address)!r}, which the desk does not read as a number, and its "
                "digits are the number of someone who asked for no messages: not sent"
            )
        return None
    if store.handoff(contact.id):
        if settle("team"):
            tell("a person from the team has this conversation, so this was not sent")
        return None
    if rule.mode == "person":
        if settle("team"):
            tell("due, and the team's to send")
        return None
    if rule.mode == "draft":
        if settle("drafted"):
            filled = fields(desk.config, config, occasion, contact)
            draft = store.add_draft(contact.id, None, text, origin="outreach", about=noted(occasion), template=rule.message, fields=filled)
            desk.notify(Notice("draft", contact, text=text, reason=about, draft_id=draft.id))
        return None
    if quiet(config, now):
        # not settled: what the clock makes due is due again at the next pass, and a change of the team's is
        # kept until a pass outside the quiet hours
        return LATER
    if not settle("sent"):
        return None
    store.add_note(contact.id, *told(desk, text, noted(occasion)))
    return desk._send(
        contact, text, "approved", template=rule.message, fields=fields(desk.config, config, occasion, contact), origin="outreach"
    )


def unanswered(desk, config: OutreachConfig, held: list[Booked], now: datetime) -> None:
    """A reminder went out and the appointment is still not confirmed, with little time left: the team is told."""
    for rule in config.rules:
        if rule.when != "reminder" or not rule.unanswered_hours:
            continue
        for b in held:
            a = b.appointment
            late = a.status == "booked" and a.starts - timedelta(hours=rule.unanswered_hours) <= now < a.starts
            key = f"{a.date} {a.time}"
            if late and desk.store.reached(a.id, "reminder", key) == "sent":
                contact = desk.store.contact(b.person.channel, b.person.address, b.person.name)
                if desk.store.record_outreach(contact.id, a.id, "unanswered", key, "team"):
                    desk.notify(
                        Notice("alert", contact, reason=f"reminded and still not confirmed ({describe(Occasion('reminder', b.person, a))})")
                    )


def quiet(config: OutreachConfig, now: datetime) -> bool:
    if config.quiet is None:
        return False
    first, last = config.quiet
    at = now.time()
    return first <= at < last if first <= last else at >= first or at < last


def fields(desk_config: Config, config: OutreachConfig, occasion: Occasion, contact: Contact) -> dict[str, str]:
    a, old = occasion.appointment, occasion.old
    business = desk_config.business.name
    # what the agenda and the person's record wrote goes on one line: the message is quoted in `about_them` on the
    # lines it has, and a break in a service's name would begin one there in whatever name followed it
    name = one_line((desk_config.name_of(contact.registration) or occasion.person.name or contact.name or "").strip())

    def day(d: str) -> tuple[str, str]:
        when = date.fromisoformat(d)
        return config.weekdays[when.weekday()], write_date(when, config.date_format)

    weekday, written = day(a.date)
    filled = {
        "name": name,
        "first_name": name.split()[0] if name else "",
        "business": business,
        "service": one_line(a.service),
        "professional": one_line(a.professional),
        "weekday": weekday,
        "date": written,
        "time": a.time,
    }
    if old is not None:
        old_weekday, old_written = day(old.date)
        filled.update(old_weekday=old_weekday, old_date=old_written, old_time=old.time, old_professional=one_line(old.professional))
    return filled


def fill(template: str, values: dict[str, str]) -> str:
    text = template.format_map(values)
    # a name the agenda does not have leaves "Hi !": close the gap it left
    return re.sub(r"[ \t]+([!,.?;:])", r"\1", text) if not values.get("name") else text


def plain(text: object, most: int = MOST_TEXT) -> str:
    """What another system wrote, as it goes into a sentence of the desk's: on one line, and cut short. An
    agenda's name for a service is whatever someone typed there, line breaks and all."""
    flat = " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())
    return flat if len(flat) <= most else flat[:most].rstrip() + "..."


def describe(occasion: Occasion) -> str:
    """The appointment an occasion is about, for the team: the agent is told by `noted`."""
    a = occasion.appointment
    line = (
        f"{occasion.when}: appointment {plain(a.id)}, {plain(a.service)} with {plain(a.professional)} on {a.weekday}, {a.date}, at {a.time}"
    )
    if occasion.old is not None:
        line += f"; it was on {occasion.old.weekday}, {occasion.old.date}, at {occasion.old.time} with {plain(occasion.old.professional)}"
    return line


def noted(occasion: Occasion) -> str:
    """What the agent is told an occasion was about, in two lines. The first is what the desk can vouch for:
    which occasion, days and times the calendar reads, and the appointment's id when it is a short code. The
    second is what the agenda wrote: its words for the service and the professional. `told` gives the first
    to the system's note and the second to what people wrote."""
    a, old = occasion.appointment, occasion.old
    code = CODE.fullmatch(str(a.id))
    typed = f"{occasion.when}: appointment{f' {a.id}' if code else ''} on {a.weekday}, {a.date}, at {a.time}"
    words = f"{plain(a.service)} with {plain(a.professional)}" + ("" if code else f", appointment {plain(a.id)}")
    if old is not None:
        typed += f"; it was on {old.weekday}, {old.date}, at {old.time}"
        words += f"; it was with {plain(old.professional)}"
    return f"{typed}\n{words}"


def told(desk, text: str, about: str) -> tuple[str, str]:
    """What the agent reads, at the person's next message, about a message it did not write. As the system's
    note: when it went, and which appointment it was about, in the fields `noted` vouches for and no other.
    As people's words: the message itself, which carries what the person's record put in it, and what the
    agenda calls the service and the professional, which another system wrote."""
    now = desk.clock().astimezone(desk.config.business.zone)
    typed, _, words = about.partition("\n")
    if not TYPED.fullmatch(typed):
        # a draft an earlier version kept, with the agenda's words in its one line: none of it is the system's
        typed, words = "", about
    note = f"On {now:%A, %Y-%m-%d, at %H:%M} the system sent the person a message the team approved, quoted in `about_them`."
    quoted = f"{SENT}{now:%Y-%m-%d, at %H:%M}: «{text}»"
    if typed:
        note += f" {ABOUT}{typed}."
    if words:
        quoted += f" In the agenda's words, it was about: {plain(words, len(words))}"
    return note, quoted


def apart(told: str) -> tuple[str, list[str]]:
    """A message of the system's as the check of a reply takes it: what the system says, which may source any
    fact, and what a note in it says a message was about, where the appointment's id is the agenda's (and,
    in a note an earlier version left, its names for the service and the professional). That part sources a
    day or a time, as people's words do, and never a price, a phone number or an address. The agent reads
    them together; the check does not."""
    system, agenda = [], []
    for line in told.split("\n"):
        own, _, theirs = line.partition(ABOUT)
        system.append(own)
        if theirs:
            agenda.append(theirs)
    return "\n".join(system), agenda


def _remembered(row: dict) -> Appointment:
    return Appointment(row["appointment"], row["date"], row["time"], row["professional"], row["service"], row["minutes"], row["status"])


words = guards.words


def stops(text: str, phrases: tuple[str, ...]) -> bool:
    """Whether a message asks to stop: it is one of the phrases, or it contains one of more than one word.
    A single word counts only alone, because "stop" is in "please stop the bleeding" too."""
    said = " " + words(text) + " "
    for phrase in phrases:
        p = words(phrase)
        if p and (said.strip() == p or (" " in p and f" {p} " in said)):
            return True
    return False
