"""The business's agenda, as the front desk uses it: free times, and the appointments of whoever is writing.

The agenda is someone else's system (the practice's scheduling software), so it is reached over MCP: any
server that offers the seven tools in docs/AGENDA.md can be plugged in. `McpAgenda` is that client;
`ai_frontdesk.agenda_server` is a small agenda that serves the contract, for the example and the tests.

Dates and times are the business's wall clock ("2026-03-03", "09:00"), never an instant with an offset:
that is how an agenda is read and said, and both sides know which time zone the business is in."""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as clock_time, timedelta
from pathlib import Path
from typing import Callable, Protocol

from .addresses import WHATSAPP, canonical
from .config import WEEKDAYS, AgendaConfig
from .mcp import McpClient, McpError

log = logging.getLogger(__name__)


class AgendaError(Exception):
    """The agenda said no, with a reason meant to be read: the time was taken, the appointment is someone
    else's. The agent is told the reason and can tell the person."""


class Unreadable(McpError):
    """The server answered, and not in the shape the contract gives that answer. To the desk it did not
    answer: what it holds is not known from this, and after a change that is no refusal, because the change
    may have been made. It is logged where it is read, with the tool and what in the answer is wrong."""

    def __init__(self, tool: str, wrong: str):
        super().__init__(f"the agenda server answered {tool} in another shape than the contract's: {wrong.strip()} (docs/AGENDA.md)")
        log.warning("%s", self)


@dataclass(frozen=True)
class Person:
    """Who an appointment is for: the address they write from, as the channel gives it."""

    channel: str
    address: str
    name: str | None = None
    # the record's fields the business asked to have with a booking (`agenda = true` on the field)
    details: dict = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        # in the one form the desk keeps people under: whoever names this person, an agenda's list or the
        # desk's own store, names the same one
        object.__setattr__(self, "address", canonical(self.channel, self.address))


# the statuses the front desk reads. A server may have more; these are the ones that mean something here:
# an appointment that stands, one that will not happen, one that happened, one the person did not come to
STANDING = ("booked", "confirmed")
CANCELLED = "cancelled"
DONE = "done"
MISSED = "missed"


@dataclass(frozen=True)
class Service:
    name: str
    minutes: int


@dataclass(frozen=True)
class Slot:
    date: str
    time: str
    professional: str
    minutes: int

    @property
    def weekday(self) -> str:
        return WEEKDAYS[date.fromisoformat(self.date).weekday()]


@dataclass(frozen=True)
class Appointment:
    id: str
    date: str
    time: str
    professional: str
    service: str
    minutes: int
    status: str = "booked"

    @property
    def weekday(self) -> str:
        return WEEKDAYS[date.fromisoformat(self.date).weekday()]

    @property
    def starts(self) -> datetime:
        """When it starts, on the business's own clock."""
        return datetime.fromisoformat(f"{self.date}T{self.time}")

    @property
    def ends(self) -> datetime:
        return self.starts + timedelta(minutes=self.minutes)


@dataclass(frozen=True)
class Booked:
    """An appointment and whose it is: how the agenda answers what it holds between two dates."""

    person: Person
    appointment: Appointment


@dataclass(frozen=True)
class Unread:
    """An appointment the agenda holds and the desk could not read: its id, when that much could be read, and
    what is wrong with it. The desk starts no message about it, and does not take it for one that is gone."""

    id: str | None
    wrong: str


class Agenda(Protocol):
    def services(self) -> list[Service]: ...

    def slots(self, service: str, start: str, end: str, professional: str | None = None, after: str | None = None) -> list[Slot]: ...

    def appointments(self, person: Person, since: str | None = None) -> list[Appointment]: ...

    def between(self, start: str, end: str) -> list[Booked]: ...

    def book(self, person: Person, service: str, date: str, time: str, professional: str) -> Appointment: ...

    def cancel(self, person: Person, appointment: str) -> Appointment: ...

    def move(self, person: Person, appointment: str, date: str, time: str, professional: str) -> Appointment: ...

    def confirm(self, person: Person, appointment: str) -> Appointment: ...


class McpAgenda:
    """An agenda behind an MCP server that offers the contract's tools."""

    TOOLS = (
        "list_services",
        "find_slots",
        "list_appointments",
        "book_appointment",
        "cancel_appointment",
        "move_appointment",
        "confirm_appointment",
    )

    def __init__(self, client: McpClient):
        self.client = client
        offered = {t["name"] for t in client.tools()}
        missing = [name for name in self.TOOLS if name not in offered]
        if missing:
            raise AgendaError(f"the agenda server does not offer {', '.join(missing)}: see docs/AGENDA.md for the contract")
        # the one tool a server may leave out: without it the desk answers, and starts no message of its own
        self.lists = "list_agenda" in offered

    # what the last `between` left out of its list
    unread: tuple[Unread, ...] = ()

    def close(self) -> None:
        self.client.close()

    def conformance(self, today: date) -> list[str]:
        """What in the server's answers is not in the contract's shape, asking only what reads: the services,
        the first one's free times for two weeks, and the agenda of those weeks when the server offers it.
        Empty when the desk can read them all."""
        problems: list[str] = []
        end = (today + timedelta(days=14)).isoformat()
        asks: list[tuple[str, dict, str, dict]] = [("list_services", {}, "services", SERVICE)]
        try:
            services = self._call("list_services").get("services")
            first = services[0]["name"] if isinstance(services, list) and services and isinstance(services[0], dict) else None
        except (AgendaError, McpError):
            first = None
        if first:
            asks.append(("find_slots", {"service": first, "from": today.isoformat(), "to": end}, "slots", SLOT))
        if self.lists:
            asks.append(("list_agenda", {"from": (today - timedelta(days=2)).isoformat(), "to": end}, "appointments", BOOKED))
        for tool, arguments, key, shape in asks:
            try:
                answer = self._call(tool, **arguments)
            except (AgendaError, McpError) as e:
                problems.append(f"{tool}: {e}")
                continue
            items = answer.get(key)
            if not isinstance(items, list):
                problems.append(f'{tool}: the answer has no list "{key}"')
                continue
            for i, item in enumerate(items):
                problems += [f"{tool}: {key}[{i}]{wrong}" for wrong in _unlike(item, shape) or _typed(item)]
            if tool == "list_services" and not items:
                problems.append("list_services: no service, so nothing can be booked")
        return problems

    def _call(self, tool: str, **arguments) -> dict:
        result = self.client.call(tool, {k: v for k, v in arguments.items() if v is not None})
        if result.is_error:
            raise AgendaError(result.text or "the agenda refused, and did not say why")
        if not isinstance(result.data, dict):
            raise Unreadable(tool, "the answer is not an object")
        return result.data

    def _items(self, tool: str, key: str, shape: dict, **arguments) -> list[dict]:
        """The list an answer carries, every item in its shape: a list is read whole or not at all, so that
        nobody is shown part of one as all there is."""
        items = self._call(tool, **arguments).get(key)
        if not isinstance(items, list):
            raise Unreadable(tool, f"the answer has no list `{key}`")
        for i, item in enumerate(items):
            for wrong in _unlike(item, shape, f"{key}[{i}]"):
                raise Unreadable(tool, wrong)
        return items

    def _changed(self, tool: str, **arguments) -> Appointment:
        """The appointment a change answers with. An answer in another shape is an Unreadable, not a KeyError
        nor a refusal: whoever asked for the change reads the agenda again to learn whether it was made."""
        answer = self._call(tool, **arguments)
        if answer.get("appointment") is None:
            raise Unreadable(tool, "the answer has no `appointment`")
        for wrong in _unlike(answer["appointment"], APPOINTMENT, "appointment"):
            raise Unreadable(tool, wrong)
        return _appointment(answer["appointment"])

    def services(self) -> list[Service]:
        return [Service(s["name"], int(s["minutes"])) for s in self._items("list_services", "services", SERVICE)]

    def slots(self, service: str, start: str, end: str, professional: str | None = None, after: str | None = None) -> list[Slot]:
        found = self._items(
            "find_slots", "slots", SLOT, service=service, professional=professional, after=after, **{"from": start, "to": end}
        )
        return [Slot(s["date"], s["time"], s["professional"], int(s["minutes"])) for s in found]

    def appointments(self, person: Person, since: str | None = None) -> list[Appointment]:
        found = self._items("list_appointments", "appointments", APPOINTMENT, person=_person(person), **{"from": since})
        return [_appointment(a) for a in found]

    def between(self, start: str, end: str) -> list[Booked]:
        if not self.lists:
            raise AgendaError("the agenda server does not offer list_agenda, which the messages the desk starts need: see docs/AGENDA.md")
        found = self._call("list_agenda", **{"from": start, "to": end}).get("appointments")
        if not isinstance(found, list):
            raise Unreadable("list_agenda", "the answer has no list `appointments`")
        # read one by one, unlike a person's own list: an appointment in another shape is left out and kept in
        # `unread`, and is not every other person's reminder
        held, unread = [], []
        for i, a in enumerate(found):
            # a number, and not a yes or a no, which Python counts as 1 and 0: an agenda's first appointment is 1
            real = isinstance(a, dict) and isinstance(a.get("id"), ID) and not isinstance(a["id"], bool) and a["id"] != ""
            known = str(a["id"]) if real else None
            wrong = _unlike(a, BOOKED, f"appointment {known}" if known else f"appointments[{i}]")
            if wrong:
                unread.append(Unread(known, wrong[0]))
            else:
                held.append(Booked(Person(a["person"]["channel"], a["person"]["address"], a["person"].get("name")), _appointment(a)))
        self.unread = tuple(unread)
        return held

    def book(self, person: Person, service: str, date: str, time: str, professional: str) -> Appointment:
        return self._changed("book_appointment", person=_person(person), service=service, date=date, time=time, professional=professional)

    def cancel(self, person: Person, appointment: str) -> Appointment:
        return self._changed("cancel_appointment", person=_person(person), appointment=appointment)

    def move(self, person: Person, appointment: str, date: str, time: str, professional: str) -> Appointment:
        return self._changed(
            "move_appointment", person=_person(person), appointment=appointment, date=date, time=time, professional=professional
        )

    def confirm(self, person: Person, appointment: str) -> Appointment:
        return self._changed("confirm_appointment", person=_person(person), appointment=appointment)


class Reopening:
    """An agenda opened again when it went away: a server that stopped, or was not there when the desk
    started. Until it answers, each call raises McpError, as a call to an agenda that does not answer does,
    and a new try waits `pause` seconds after the last one failed. One call does not wait: the next of each
    thread whose call the open agenda did not answer, which is the turn that made it. A change that got no
    answer is read back with it, whoever else calls meanwhile, and a server that lost one answer holds nobody
    off; a second call in a row with no answer starts the pause."""

    def __init__(self, opening: Callable[[], McpAgenda], pause: float = 30.0):
        self._opening = opening
        self._pause = pause
        self._agenda: McpAgenda | None = None
        self._failed: tuple[float, str] | None = None
        # the threads whose next call is tried whatever the pause says: see the class
        self._at_once: set[int] = set()
        self._lock = threading.Lock()

    @property
    def lists(self) -> bool:
        """Whether the server offers list_agenda: taken to, until it has answered."""
        return getattr(self._agenda, "lists", True)

    @property
    def unread(self) -> tuple[Unread, ...]:
        """What the server's last list of the whole agenda held that the desk could not read."""
        return getattr(self._agenda, "unread", ())

    @property
    def down(self) -> str | None:
        """Why the agenda is not open, when it is not."""
        return None if self._agenda is not None else self._failed[1] if self._failed else "it was not opened yet"

    def open(self) -> McpAgenda:
        """The agenda, opened now when it is not open. A server that answers without the contract's tools
        is an AgendaError, as at the start."""
        with self._lock:
            if self._agenda is not None:
                return self._agenda
            try:
                self._agenda = self._opening()
            except McpError as e:
                self._failed = (time.monotonic(), str(e))
                raise
            self._failed = None
            return self._agenda

    def close(self) -> None:
        with self._lock:
            agenda, self._agenda = self._agenda, None
        if agenda is not None:
            agenda.close()

    def _use(self, method: str, *args):
        me = threading.get_ident()
        with self._lock:
            failed, at_once = self._failed, me in self._at_once and self._agenda is None
            self._at_once.discard(me)
        if self._agenda is None and failed and not at_once and time.monotonic() - failed[0] < self._pause:
            raise McpError(f"the agenda is not answering ({failed[1]})")
        agenda = self.open()
        try:
            answer = getattr(agenda, method)(*args)
        except Unreadable:
            raise  # it is there, and answered: what it said is the matter, and opening it again changes nothing
        except McpError as e:
            # it went away: the next call opens it again, and this one is closed (a server process stopped)
            with self._lock:
                gone = self._agenda is agenda
                if gone:
                    self._agenda, self._failed = None, (time.monotonic(), str(e))
                # another's call may have closed it first, and this one got no answer all the same
                if not at_once:
                    self._at_once.add(me)
            if gone:
                agenda.close()
            raise
        if self._at_once:
            # it answers: whoever got no answer before finds it open, and has no call to be tried at once
            with self._lock:
                self._at_once.clear()
        return answer

    def services(self) -> list[Service]:
        return self._use("services")

    def slots(self, service: str, start: str, end: str, professional: str | None = None, after: str | None = None) -> list[Slot]:
        return self._use("slots", service, start, end, professional, after)

    def appointments(self, person: Person, since: str | None = None) -> list[Appointment]:
        return self._use("appointments", person, since)

    def between(self, start: str, end: str) -> list[Booked]:
        return self._use("between", start, end)

    def book(self, person: Person, service: str, date: str, time: str, professional: str) -> Appointment:
        return self._use("book", person, service, date, time, professional)

    def cancel(self, person: Person, appointment: str) -> Appointment:
        return self._use("cancel", person, appointment)

    def move(self, person: Person, appointment: str, date: str, time: str, professional: str) -> Appointment:
        return self._use("move", person, appointment, date, time, professional)

    def confirm(self, person: Person, appointment: str) -> Appointment:
        return self._use("confirm", person, appointment)


def open_agenda(config: AgendaConfig, root: str | Path) -> McpAgenda:
    """The agenda a deployment configured: its command is run from the configuration's folder."""
    if config.command:
        # "{python}" is the Python that runs the front desk: the one that has this package, whatever the PATH says
        command = [sys.executable if part == "{python}" else part for part in config.command]
        # of the desk's environment the server gets what any program needs, and the variables the configuration names
        named = {name: os.environ[name] for name in config.env if name in os.environ}
        return McpAgenda(McpClient.stdio(command, cwd=root, env=named, timeout=config.timeout))
    token = os.environ.get(config.token_env, "") if config.token_env else ""
    return McpAgenda(McpClient.http(config.url, headers={"Authorization": f"Bearer {token}"} if token else None, timeout=config.timeout))


# what each item of an answer holds, as the desk reads it: a type, or the pattern a text must match. A key
# that ends in "?" may be left out
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
HOUR = re.compile(r"\d{2}:\d{2}")
# an id is the server's own: text, or a number, which is read as its digits
ID = (str, int)
SERVICE: dict[str, object] = {"name": str, "minutes": int}
SLOT = {"date": DAY, "time": HOUR, "professional": str, "minutes": int}
APPOINTMENT = {"id": ID, "date": DAY, "time": HOUR, "professional": str, "service": str, "minutes": int, "status?": str}
BOOKED = {**APPOINTMENT, "person": {"channel": str, "address": str}}
# how much of a value that is not what it should be is repeated: it goes to a log and to the team
SHOWN = 60


def _unlike(item: object, shape: dict, where: str = "") -> list[str]:
    """How an item differs from its shape: each field missing or of another kind, said briefly."""
    if not isinstance(item, dict):
        return [f"{where} is not an object"]
    problems = []
    for name, kind in shape.items():
        key = name.rstrip("?")
        value = item.get(key)
        shown = repr(value) if len(repr(value)) <= SHOWN else repr(value)[:SHOWN] + "..."
        if value is None or (kind is ID and value == ""):
            if key == name:
                problems.append(f"{where} has no `{key}`")
        elif isinstance(kind, dict):
            problems += _unlike(value, kind, f"{where}.{key}")
        elif isinstance(kind, re.Pattern) and not (isinstance(value, str) and kind.fullmatch(value) and _real(kind, value)):
            problems.append(f"{where}: `{key}` is {shown}, not {'YYYY-MM-DD' if kind is DAY else 'HH:MM'}")
        elif kind is int and not _whole(value):
            problems.append(f"{where}: `{key}` is {shown}, not a whole number")
        elif kind in (str, ID) and (isinstance(value, bool) or not isinstance(value, kind)):
            problems.append(f"{where}: `{key}` is {shown}, not text")
    return problems


def _typed(item: dict) -> list[str]:
    """A WhatsApp address written otherwise than the contract writes it, in an item of the right shape. The
    desk reads the number in it all the same; what it sends is the digits, and a server that matches a
    person by the phone as someone typed it finds nobody. So `check` says it, and a pass does not."""
    who = item.get("person")
    if not who or who["channel"] != WHATSAPP or who["address"].isdigit():
        return []
    read = canonical(WHATSAPP, who["address"])
    return [f".person: `address` is {who['address']!r}, not the number's digits" + (f" ({read})" if read != who["address"] else "")]


def _real(kind: re.Pattern, value: str) -> bool:
    """Whether a text in the form of a day or of an hour is one: 2026-02-30 and 24:30 have the form."""
    try:
        date.fromisoformat(value) if kind is DAY else clock_time.fromisoformat(value)
    except ValueError:
        return False
    return True


def _whole(value: object) -> bool:
    """Whether a value is a whole number as `int` reads it, in digits or as text, and of a size a length in
    minutes could have. So is the float some systems keep a whole number in, which they write as 40.0."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return isinstance(value, (int, str)) and str(value).isdecimal() and len(str(value)) < 10


def unread(booked: Booked) -> Unread | None:
    """What keeps the desk from reading an appointment an agenda handed it as an object, or None. A server's
    answers are compared with the contract as they arrive; this is the same reading for an agenda that is code
    in this process, whose day or time nothing compared with anything."""
    a, who = booked.appointment, booked.person
    known = a.id if isinstance(a.id, str) and a.id else None
    wrong = _unlike(
        {**asdict(a), "person": {"channel": who.channel, "address": who.address}}, BOOKED, f"appointment {known or ''}".rstrip()
    )
    if not wrong and not isinstance(a.minutes, int):
        wrong = [f"appointment {known}: `minutes` is {a.minutes!r}, not a whole number"]
    return Unread(known, wrong[0]) if wrong else None


def _person(person: Person) -> dict:
    return {k: v for k, v in asdict(person).items() if v not in (None, {})}


def _appointment(a: dict) -> Appointment:
    """An appointment of an answer, already found in its shape."""
    return Appointment(
        id=str(a["id"]),
        date=a["date"],
        time=a["time"],
        professional=a["professional"],
        service=a["service"],
        minutes=int(a["minutes"]),
        status=a.get("status") or "booked",
    )
