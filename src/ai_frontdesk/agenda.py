"""The business's agenda, as the front desk uses it: free times, and the appointments of whoever is writing.

The agenda is someone else's system (the practice's scheduling software), so it is reached over MCP: any
server that offers the seven tools in docs/AGENDA.md can be plugged in. `McpAgenda` is that client;
`ai_frontdesk.agenda_server` is a small agenda that serves the contract, for the example and the tests.

Dates and times are the business's wall clock ("2026-03-03", "09:00"), never an instant with an offset:
that is how an agenda is read and said, and both sides know which time zone the business is in."""

from __future__ import annotations

import os
import sys
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from .config import AgendaConfig
from .mcp import McpClient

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


def open_agenda(config: AgendaConfig, root: str | Path) -> McpAgenda:
    """The agenda a deployment configured: its command is run from the configuration's folder."""
    if config.command:
        # "{python}" is the Python that runs the front desk: the one that has this package, whatever the PATH says
        command = [sys.executable if part == "{python}" else part for part in config.command]
        return McpAgenda(McpClient.stdio(command, cwd=root, timeout=config.timeout))
    token = os.environ.get(config.token_env, "") if config.token_env else ""
    return McpAgenda(McpClient.http(config.url, headers={"Authorization": f"Bearer {token}"} if token else None, timeout=config.timeout))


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
