"""The business's agenda, as the front desk uses it: free times, and the appointments of whoever is writing.

The agenda is someone else's system (the practice's scheduling software), so it is reached over MCP: any
server that offers the seven tools in docs/AGENDA.md can be plugged in. `McpAgenda` is that client;
`ai_frontdesk.agenda_server` is a small agenda that serves the contract, for the example and the tests.

Dates and times are the business's wall clock ("2026-03-03", "09:00"), never an instant with an offset:
that is how an agenda is read and said, and both sides know which time zone the business is in."""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable, Protocol

from .config import AgendaConfig
from .mcp import McpClient, McpError

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class AgendaError(Exception):
    """The agenda said no, with a reason meant to be read: the time was taken, the appointment is someone
    else's. The agent is told the reason and can tell the person."""


@dataclass(frozen=True)
class Person:
    """Who an appointment is for: the address they write from, as the channel gives it."""

    channel: str
    address: str
    name: str | None = None
    # the record's fields the business asked to have with a booking (`agenda = true` on the field)
    details: dict = field(default_factory=dict, compare=False)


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
                problems += [f"{tool}: {key}[{i}]{wrong}" for wrong in _unlike(item, shape)]
            if tool == "list_services" and not items:
                problems.append("list_services: no service, so nothing can be booked")
        return problems

    def _call(self, tool: str, **arguments) -> dict:
        result = self.client.call(tool, {k: v for k, v in arguments.items() if v is not None})
        if result.is_error:
            raise AgendaError(result.text or "the agenda refused, and did not say why")
        if not isinstance(result.data, dict):
            raise AgendaError(f"the agenda server answered {tool} with something that is not an object")
        return result.data

    def services(self) -> list[Service]:
        return [Service(s["name"], int(s["minutes"])) for s in self._call("list_services")["services"]]

    def slots(self, service: str, start: str, end: str, professional: str | None = None, after: str | None = None) -> list[Slot]:
        found = self._call("find_slots", service=service, professional=professional, after=after, **{"from": start, "to": end})
        return [Slot(s["date"], s["time"], s["professional"], int(s["minutes"])) for s in found["slots"]]

    def appointments(self, person: Person, since: str | None = None) -> list[Appointment]:
        found = self._call("list_appointments", person=_person(person), **{"from": since})
        return [_appointment(a) for a in found["appointments"]]

    def between(self, start: str, end: str) -> list[Booked]:
        if not self.lists:
            raise AgendaError("the agenda server does not offer list_agenda, which the messages the desk starts need: see docs/AGENDA.md")
        found = self._call("list_agenda", **{"from": start, "to": end})["appointments"]
        return [Booked(Person(a["person"]["channel"], a["person"]["address"], a["person"].get("name")), _appointment(a)) for a in found]

    def book(self, person: Person, service: str, date: str, time: str, professional: str) -> Appointment:
        booked = self._call("book_appointment", person=_person(person), service=service, date=date, time=time, professional=professional)
        return _appointment(booked["appointment"])

    def cancel(self, person: Person, appointment: str) -> Appointment:
        return _appointment(self._call("cancel_appointment", person=_person(person), appointment=appointment)["appointment"])

    def move(self, person: Person, appointment: str, date: str, time: str, professional: str) -> Appointment:
        moved = self._call(
            "move_appointment", person=_person(person), appointment=appointment, date=date, time=time, professional=professional
        )
        return _appointment(moved["appointment"])

    def confirm(self, person: Person, appointment: str) -> Appointment:
        return _appointment(self._call("confirm_appointment", person=_person(person), appointment=appointment)["appointment"])


class Reopening:
    """An agenda opened again when it went away: a server that stopped, or was not there when the desk
    started. Until it answers, each call raises McpError, as a call to an agenda that does not answer does,
    and a new try waits `pause` seconds after the last one failed. One call does not wait: the first after
    a call the open agenda did not answer. A change that got no answer is read back with it, and a server
    that lost one answer holds nobody off; a second call in a row with no answer starts the pause."""

    def __init__(self, opening: Callable[[], McpAgenda], pause: float = 30.0):
        self._opening = opening
        self._pause = pause
        self._agenda: McpAgenda | None = None
        self._failed: tuple[float, str] | None = None
        # whether the next call is tried whatever the pause says: see the class
        self._at_once = False
        self._lock = threading.Lock()

    @property
    def lists(self) -> bool:
        """Whether the server offers list_agenda: taken to, until it has answered."""
        return getattr(self._agenda, "lists", True)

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
        with self._lock:
            failed, at_once, self._at_once = self._failed, self._at_once and self._agenda is None, False
        if self._agenda is None and failed and not at_once and time.monotonic() - failed[0] < self._pause:
            raise McpError(f"the agenda is not answering ({failed[1]})")
        agenda = self.open()
        try:
            return getattr(agenda, method)(*args)
        except McpError as e:
            # it went away: the next call opens it again, and this one is closed (a server process stopped)
            with self._lock:
                gone = self._agenda is agenda
                if gone:
                    self._agenda, self._failed = None, (time.monotonic(), str(e))
                    # unless this call was itself the one tried at once
                    self._at_once = not at_once
            if gone:
                agenda.close()
            raise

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


# what each item of an answer holds, as the desk reads it: a type, or the pattern a text must match
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
HOUR = re.compile(r"\d{2}:\d{2}")
SERVICE: dict[str, object] = {"name": str, "minutes": int}
SLOT = {"date": DAY, "time": HOUR, "professional": str, "minutes": int}
APPOINTMENT = {"id": object, "date": DAY, "time": HOUR, "professional": str, "service": str, "minutes": int}
BOOKED = {**APPOINTMENT, "person": {"channel": str, "address": str}}


def _unlike(item: object, shape: dict, where: str = "") -> list[str]:
    """How an item differs from its shape: each field missing or of another kind, said briefly."""
    if not isinstance(item, dict):
        return [f"{where} is not an object"]
    problems = []
    for key, kind in shape.items():
        value = item.get(key)
        if value is None:
            problems.append(f"{where} has no `{key}`")
        elif isinstance(kind, dict):
            problems += _unlike(value, kind, f"{where}.{key}")
        elif isinstance(kind, re.Pattern) and not (isinstance(value, str) and kind.fullmatch(value)):
            problems.append(f"{where}: `{key}` is {value!r}, not {'YYYY-MM-DD' if kind is DAY else 'HH:MM'}")
        elif kind is int and (isinstance(value, bool) or not str(value).isdigit()):
            problems.append(f"{where}: `{key}` is {value!r}, not a whole number")
        elif kind is str and not isinstance(value, str):
            problems.append(f"{where}: `{key}` is {value!r}, not text")
    return problems


def _person(person: Person) -> dict:
    return {k: v for k, v in asdict(person).items() if v not in (None, {})}


def _appointment(a: dict) -> Appointment:
    return Appointment(
        id=str(a["id"]),
        date=a["date"],
        time=a["time"],
        professional=a["professional"],
        service=a["service"],
        minutes=int(a["minutes"]),
        status=a.get("status", "booked"),
    )
