"""A small agenda that serves the contract in docs/AGENDA.md, over MCP on stdin and stdout.

    ai-frontdesk agenda-server --config agenda.toml

It is the agenda of the example and of the tests, and a reference for whoever puts the contract in front of
a real one: opening hours, who does which service on which days, and appointments in a SQLite file. It is
not scheduling software. Every rule the contract asks of a server is here, though: a time is bookable only
if `find_slots` would offer it, and a person reaches only their own appointments."""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import tomllib
import traceback
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import __version__
from .addresses import canonical
from .agenda import CANCELLED, DONE, MISSED, AgendaError, Appointment, Booked, Person, Service, Slot
from .config import DAYS
from .numerals import whole

# the most minutes a visit or a step of the day takes, and the most days ahead a time is offered
A_DAY, TEN_YEARS = 24 * 60, 3650
PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
# how many free times one answer carries: enough to offer, few enough to read
MOST_SLOTS = 12

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY,
  channel TEXT NOT NULL,
  address TEXT NOT NULL,
  name TEXT,
  UNIQUE (channel, address)
);
CREATE TABLE IF NOT EXISTS appointments (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES people(id),
  professional TEXT NOT NULL,
  service TEXT NOT NULL,
  date TEXT NOT NULL,
  time TEXT NOT NULL,
  minutes INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'booked'
);
"""


@dataclass(frozen=True)
class Professional:
    name: str
    services: tuple[str, ...]
    days: tuple[str, ...]


@dataclass(frozen=True)
class Settings:
    zone: ZoneInfo
    services: dict[str, Service]
    professionals: tuple[Professional, ...]
    # weekday -> the stretches the business is open, as (opens, closes)
    hours: dict[str, tuple[tuple[time, time], ...]]
    step: int = 30
    days_ahead: int = 60
    database: Path = Path("agenda.db")


def _length(table: dict, key: str, most: int, unwritten: int | None = None) -> int:
    """A setting that is a number of minutes or of days, from 1 to `most`. `int` would take a true, a "40" and
    the 1 of a 1.9; and a day cut at every 0 minutes is a search for free times that never ends."""
    value = table[key] if unwritten is None else table.get(key, unwritten)
    if type(value) is not int or not 1 <= value <= most:
        raise ValueError(f"`{key}` is {value!r}: it is a whole number from 1 to {most}")
    return value


def load_settings(path: str | Path) -> Settings:
    """The agenda's settings, from their file. One that is not there, is not TOML, lacks a key or writes one
    another way is a ValueError that names the file and what is wrong in it."""
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise ValueError(f"{path}: the settings file cannot be read ({e.strerror})") from None
    except ValueError as e:  # not TOML, or not UTF-8
        raise ValueError(f"{path}: not a TOML file ({e})") from None
    missing = [f"`{key}`" for key in ("timezone", "hours", "services", "professionals") if key not in data]
    if missing:
        raise ValueError(f"{path}: the settings have no {', '.join(missing)} (examples/clinic/agenda.toml has every key)")
    part = "[[services]]"
    try:
        services = {s["name"]: Service(s["name"], _length(s, "minutes", A_DAY)) for s in data["services"]}
        part = "[[professionals]]"
        professionals = tuple(Professional(p["name"], tuple(p["services"]), tuple(p["days"])) for p in data["professionals"])
        part = "[hours]"
        hours = {
            day: tuple((time.fromisoformat(a), time.fromisoformat(b)) for a, b in stretches) for day, stretches in data["hours"].items()
        }
        part = "`timezone`"
        zone = ZoneInfo(data["timezone"])
        part = "`step_minutes`, `days_ahead` or `database`"
        step, days_ahead = _length(data, "step_minutes", A_DAY, 30), _length(data, "days_ahead", TEN_YEARS, 60)
        database = path.parent / data.get("database", "agenda.db")
    except ZoneInfoNotFoundError:
        raise ValueError(
            f"{path}: `timezone` is {data['timezone']!r}, which is no time zone (one is named like America/New_York)"
        ) from None
    except KeyError as e:
        raise ValueError(f"{path}: in {part}, `{e.args[0]}` is missing") from None
    except (TypeError, ValueError, AttributeError) as e:
        raise ValueError(f"{path}: {part} is not written as the agenda reads it ({e})") from None
    for p in professionals:
        if any(s not in services for s in p.services) or any(d not in DAYS for d in p.days):
            raise ValueError(f"{path}: {p.name} lists a service or a day the file does not define")
    if any(day not in DAYS for day in hours):
        raise ValueError(f"{path}: [hours] takes the days {', '.join(DAYS)}")
    return Settings(
        zone=zone, services=services, professionals=professionals, hours=hours, step=step, days_ahead=days_ahead, database=database
    )


class ReferenceAgenda:
    """The agenda itself: `ai_frontdesk.agenda.Agenda`, in this process."""

    def __init__(self, settings: Settings, database: str | Path | None = None, clock: Callable[[], datetime] | None = None):
        self.settings = settings
        self.clock = clock or (lambda: datetime.now(settings.zone))
        path = database if database is not None else settings.database
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._db.executescript(SCHEMA)
        self._one_form()

    def _one_form(self) -> None:
        """Keep each person under the one form of their address (addresses.canonical). A file from an earlier
        version has a WhatsApp number as it was written, and may have one person under two writings of it:
        they become one, with the appointments of both."""
        for row in self._db.execute("SELECT * FROM people ORDER BY id").fetchall():
            address = canonical(row["channel"], row["address"])
            if address == row["address"]:
                continue
            kept = self._db.execute("SELECT id FROM people WHERE channel = ? AND address = ?", (row["channel"], address)).fetchone()
            if kept is None:
                self._db.execute("UPDATE people SET address = ? WHERE id = ?", (address, row["id"]))
                continue
            self._db.execute("UPDATE appointments SET person_id = ? WHERE person_id = ?", (kept["id"], row["id"]))
            self._db.execute("UPDATE people SET name = COALESCE(name, ?) WHERE id = ?", (row["name"], kept["id"]))
            self._db.execute("DELETE FROM people WHERE id = ?", (row["id"],))

    def close(self) -> None:
        self._db.close()

    def _now(self) -> datetime:
        return self.clock().astimezone(self.settings.zone).replace(tzinfo=None)

    # --- reading

    def services(self) -> list[Service]:
        return list(self.settings.services.values())

    def slots(self, service: str, start: str, end: str, professional: str | None = None, after: str | None = None) -> list[Slot]:
        chosen = self._service(service)
        not_before = _time(after) if after else time.min
        who = [p for p in self.settings.professionals if service in p.services and professional in (None, p.name)]
        if professional is not None and not who:
            raise AgendaError(f"{professional} does not do {service} here, or is not on the team")
        now = self._now()
        first, last = max(_day(start), now.date()), min(_day(end), now.date() + timedelta(days=self.settings.days_ahead))
        found: list[Slot] = []
        day = first
        while day <= last and len(found) < MOST_SLOTS:
            for at in self._starts(day, chosen.minutes):
                for p in who:
                    if at < not_before:
                        continue
                    if DAYS[day.weekday()] in p.days and datetime.combine(day, at) > now and self._free(p.name, day, at, chosen.minutes):
                        found.append(Slot(day.isoformat(), f"{at:%H:%M}", p.name, chosen.minutes))
            day += timedelta(days=1)
        return found[:MOST_SLOTS]

    def appointments(self, person: Person, since: str | None = None) -> list[Appointment]:
        first = _day(since).isoformat() if since else self._now().date().isoformat()
        rows = self._db.execute(
            "SELECT a.* FROM appointments a JOIN people p ON p.id = a.person_id WHERE p.channel = ? AND p.address = ? "
            "AND a.status != 'cancelled' AND a.date >= ? ORDER BY a.date, a.time",
            (person.channel, person.address, first),
        ).fetchall()
        return [_appointment(r) for r in rows]

    def between(self, start: str, end: str) -> list[Booked]:
        rows = self._db.execute(
            "SELECT a.*, p.channel, p.address, p.name FROM appointments a JOIN people p ON p.id = a.person_id "
            "WHERE a.date >= ? AND a.date <= ? ORDER BY a.date, a.time, a.id",
            (_day(start).isoformat(), _day(end).isoformat()),
        ).fetchall()
        return [Booked(Person(r["channel"], r["address"], r["name"]), _appointment(r)) for r in rows]

    def mark(self, appointment: str, status: str) -> Appointment:
        """Record that an appointment happened, or that the person did not come. Not part of the contract:
        a real system learns it its own way (a check-in, the professional's notes)."""
        if status not in (DONE, MISSED):
            raise AgendaError(f"an appointment is marked {DONE} or {MISSED}")
        self._db.execute("UPDATE appointments SET status = ? WHERE id = ?", (status, _number(appointment)))
        return self._get(_number(appointment))

    def record(self, person: Person) -> list[Appointment]:
        """Everything the agenda holds for a person, past and cancelled included. Not part of the contract:
        it is how a test or an eval reads what a conversation left behind."""
        rows = self._db.execute(
            "SELECT a.* FROM appointments a JOIN people p ON p.id = a.person_id WHERE p.channel = ? AND p.address = ? ORDER BY a.id",
            (person.channel, person.address),
        ).fetchall()
        return [_appointment(r) for r in rows]

    # --- writing

    def book(self, person: Person, service: str, date: str, time: str, professional: str) -> Appointment:
        date, time = _day(date).isoformat(), f"{_time(time):%H:%M}"  # one form on record: 20260303 and 2026-03-03 are one day
        with self._lock:
            chosen = self._service(service)
            self._bookable(chosen, date, time, professional)
            who = self._person(person)
            cur = self._db.execute(
                "INSERT INTO appointments (person_id, professional, service, date, time, minutes) VALUES (?, ?, ?, ?, ?, ?)",
                (who, professional, service, date, time, chosen.minutes),
            )
            return self._get(cur.lastrowid or 0)

    def cancel(self, person: Person, appointment: str) -> Appointment:
        with self._lock:
            row = self._own(person, appointment)
            self._db.execute("UPDATE appointments SET status = 'cancelled' WHERE id = ?", (row["id"],))
            return self._get(row["id"])

    def move(self, person: Person, appointment: str, date: str, time: str, professional: str) -> Appointment:
        date, time = _day(date).isoformat(), f"{_time(time):%H:%M}"
        with self._lock:
            row = self._own(person, appointment)
            self._bookable(self._service(row["service"]), date, time, professional, moving=row["id"])
            self._db.execute(
                "UPDATE appointments SET date = ?, time = ?, professional = ?, status = 'booked' WHERE id = ?",
                (date, time, professional, row["id"]),
            )
            return self._get(row["id"])

    def confirm(self, person: Person, appointment: str) -> Appointment:
        with self._lock:
            row = self._own(person, appointment)
            self._db.execute("UPDATE appointments SET status = 'confirmed' WHERE id = ?", (row["id"],))
            return self._get(row["id"])

    # --- the rules

    def _service(self, name: str) -> Service:
        if name not in self.settings.services:
            raise AgendaError(f"there is no service called {name!r}; the services are: {', '.join(self.settings.services)}")
        return self.settings.services[name]

    def _starts(self, day: date, minutes: int) -> list[time]:
        """The times of a day a service of this length can start at, by the opening hours alone."""
        starts = []
        for opens, closes in self.settings.hours.get(DAYS[day.weekday()], ()):
            at, end = datetime.combine(day, opens), datetime.combine(day, closes)
            while at + timedelta(minutes=minutes) <= end:
                starts.append(at.time())
                at += timedelta(minutes=self.settings.step)
        return starts

    def _free(self, professional: str, day: date, at: time, minutes: int, moving: int | None = None) -> bool:
        start = datetime.combine(day, at)
        end = start + timedelta(minutes=minutes)
        rows = self._db.execute(
            "SELECT id, time, minutes FROM appointments WHERE professional = ? AND date = ? AND status != 'cancelled'",
            (professional, day.isoformat()),
        ).fetchall()
        for row in rows:
            other = datetime.combine(day, time.fromisoformat(row["time"]))
            if row["id"] != moving and other < end and start < other + timedelta(minutes=row["minutes"]):
                return False
        return True

    def _bookable(self, service: Service, on: str, at: str, professional: str, moving: int | None = None) -> None:
        """Refuse a time `slots` would not offer: outside the hours, with someone who does not do the service,
        in the past, or already taken."""
        day, start = _day(on), _time(at)
        who = next((p for p in self.settings.professionals if p.name == professional), None)
        if who is None or service.name not in who.services:
            raise AgendaError(f"{professional} does not do {service.name} here, or is not on the team")
        now = self._now()
        if datetime.combine(day, start) <= now:
            raise AgendaError("that time has passed")
        if day > now.date() + timedelta(days=self.settings.days_ahead):
            raise AgendaError(f"the agenda is open for the next {self.settings.days_ahead} days only")
        if DAYS[day.weekday()] not in who.days or start not in self._starts(day, service.minutes):
            raise AgendaError(f"{professional} has no {service.name} starting at {at} on {on}: ask for the free times")
        if not self._free(professional, day, start, service.minutes, moving):
            raise AgendaError("that time is no longer free: ask for the free times again")

    def _person(self, person: Person) -> int:
        self._db.execute(
            "INSERT INTO people (channel, address, name) VALUES (?, ?, ?) ON CONFLICT (channel, address) DO UPDATE SET name = COALESCE(excluded.name, name)",
            (person.channel, person.address, person.name),
        )
        return self._db.execute("SELECT id FROM people WHERE channel = ? AND address = ?", (person.channel, person.address)).fetchone()[
            "id"
        ]

    def _own(self, person: Person, appointment: str) -> sqlite3.Row:
        """The person's own appointment, still standing. One that is someone else's does not exist for them:
        the answer is the same as for one that never did."""
        row = self._db.execute(
            "SELECT a.* FROM appointments a JOIN people p ON p.id = a.person_id WHERE a.id = ? AND p.channel = ? AND p.address = ? AND a.status != ?",
            (_number(appointment), person.channel, person.address, CANCELLED),
        ).fetchone()
        if row is None:
            raise AgendaError(f"this person has no appointment {appointment}")
        if datetime.combine(_day(row["date"]), _time(row["time"])) <= self._now():
            raise AgendaError(f"appointment {appointment} has already happened")
        return row

    def _get(self, row_id: int) -> Appointment:
        return _appointment(self._db.execute("SELECT * FROM appointments WHERE id = ?", (row_id,)).fetchone())


def _appointment(row: sqlite3.Row) -> Appointment:
    return Appointment(f"A{row['id']:03d}", row["date"], row["time"], row["professional"], row["service"], row["minutes"], row["status"])


def _number(appointment: str) -> int:
    found = whole(str(appointment).strip().lstrip("Aa"))
    return -1 if found is None else found


def _day(text: str) -> date:
    try:
        return date.fromisoformat(str(text))
    except ValueError:
        raise AgendaError(f"{text!r} is not a date in the form YYYY-MM-DD") from None


def _time(text: str) -> time:
    try:
        return datetime.strptime(str(text).strip(), "%H:%M").time()
    except ValueError:
        raise AgendaError(f"{text!r} is not a time in the form HH:MM") from None


# --- the contract, over MCP

TEXT = {"type": "string"}
PERSON = {
    "type": "object",
    "description": "Who the appointment is for: the address they write from, as the channel gives it.",
    "properties": {"channel": TEXT, "address": TEXT, "name": TEXT},
    "required": ["channel", "address"],
}
DATE = {"type": "string", "description": "YYYY-MM-DD, in the business's time zone."}
TIME = {"type": "string", "description": "HH:MM, 24 hours, in the business's time zone."}


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description, "inputSchema": {"type": "object", "properties": properties, "required": required}}


TOOLS = [
    _tool("list_services", "The services that can be booked, and how long each takes.", {}, []),
    _tool(
        "find_slots",
        f"Free times for a service between two dates, earliest first, at most {MOST_SLOTS}. "
        "`after` leaves out the times of each day before it: 13:00 asks for afternoons.",
        {"service": TEXT, "from": DATE, "to": DATE, "professional": TEXT, "after": TIME},
        ["service", "from", "to"],
    ),
    _tool(
        "list_appointments",
        "The person's appointments from today on, or from `from` on, cancelled ones left out.",
        {"person": PERSON, "from": DATE},
        ["person"],
    ),
    _tool(
        "list_agenda",
        "Every appointment between two dates, with whose it is and its status, cancelled ones included. "
        "For the messages the front desk starts; never shown to the person.",
        {"from": DATE, "to": DATE},
        ["from", "to"],
    ),
    _tool(
        "book_appointment",
        "Book a free time for the person. Refused when find_slots would not offer that time.",
        {"person": PERSON, "service": TEXT, "date": DATE, "time": TIME, "professional": TEXT},
        ["person", "service", "date", "time", "professional"],
    ),
    _tool(
        "cancel_appointment",
        "Cancel one of the person's own appointments.",
        {"person": PERSON, "appointment": TEXT},
        ["person", "appointment"],
    ),
    _tool(
        "move_appointment",
        "Move one of the person's own appointments to another free time.",
        {"person": PERSON, "appointment": TEXT, "date": DATE, "time": TIME, "professional": TEXT},
        ["person", "appointment", "date", "time", "professional"],
    ),
    _tool(
        "confirm_appointment",
        "Record that the person confirmed they are coming.",
        {"person": PERSON, "appointment": TEXT},
        ["person", "appointment"],
    ),
]


NAMES = tuple(t["name"] for t in TOOLS)


def call(agenda: ReferenceAgenda, name: str, args: dict) -> dict:
    """One tool of the contract, on the agenda: what it answers, as a plain object."""
    if name not in NAMES:
        raise LookupError(name)
    if name == "list_services":
        return {"services": [asdict(s) for s in agenda.services()]}
    if name == "find_slots":
        found = agenda.slots(_arg(args, "service"), _arg(args, "from"), _arg(args, "to"), args.get("professional"), args.get("after"))
        return {"slots": [asdict(s) for s in found]}
    if name == "list_agenda":
        held = agenda.between(_arg(args, "from"), _arg(args, "to"))
        return {"appointments": [{**asdict(b.appointment), "person": {k: v for k, v in asdict(b.person).items() if v}} for b in held]}
    who = args.get("person")
    if not isinstance(who, dict) or not who.get("channel") or not who.get("address"):
        raise AgendaError("`person` must say the channel and the address")
    person = Person(str(who["channel"]), str(who["address"]), who.get("name"))
    if name == "list_appointments":
        return {"appointments": [asdict(a) for a in agenda.appointments(person, args.get("from"))]}
    if name == "book_appointment":
        booked = agenda.book(person, _arg(args, "service"), _arg(args, "date"), _arg(args, "time"), _arg(args, "professional"))
    elif name == "cancel_appointment":
        booked = agenda.cancel(person, _arg(args, "appointment"))
    elif name == "move_appointment":
        booked = agenda.move(person, _arg(args, "appointment"), _arg(args, "date"), _arg(args, "time"), _arg(args, "professional"))
    else:
        booked = agenda.confirm(person, _arg(args, "appointment"))
    return {"appointment": asdict(booked)}


def _arg(args: dict, key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AgendaError(f"`{key}` is missing")
    return value.strip()


class Server:
    """The MCP side: JSON-RPC, one message per line."""

    def __init__(self, agenda: ReferenceAgenda, out=None):
        self.agenda = agenda
        self.out = out or sys.stdout.buffer
        self.protocol = PROTOCOLS[0]

    def handle(self, message: dict) -> dict | None:
        method, mid = message.get("method"), message.get("id")
        if mid is None:  # a notification: nothing to answer
            return None
        try:
            return {"jsonrpc": "2.0", "id": mid, "result": self.dispatch(str(method or ""), message.get("params") or {})}
        except LookupError as e:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"not found: {e.args[0]}"}}
        except Exception as e:  # report, and keep serving
            traceback.print_exc(file=sys.stderr)
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": f"internal error ({type(e).__name__})"}}

    def dispatch(self, method: str, params: dict) -> dict:
        if method == "initialize":
            asked = params.get("protocolVersion")
            self.protocol = asked if asked in PROTOCOLS else PROTOCOLS[0]
            return {
                "protocolVersion": self.protocol,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "ai-frontdesk-agenda", "version": __version__},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            args = params.get("arguments") or {}
            try:
                if not isinstance(args, dict):
                    raise AgendaError("the arguments must be an object")
                answer = call(self.agenda, str(params.get("name") or ""), args)
            except AgendaError as e:
                return {"content": [{"type": "text", "text": str(e)}], "isError": True}
            result: dict[str, object] = {"content": [{"type": "text", "text": json.dumps(answer, ensure_ascii=False)}]}
            if self.protocol >= "2025-06-18":
                result["structuredContent"] = answer
            return result
        raise LookupError(method)

    def serve(self, stream=None) -> None:
        for raw in stream or sys.stdin.buffer:
            if not raw.strip():
                continue
            try:
                message = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self.send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            answer = self.handle(message) if isinstance(message, dict) else None
            if answer is not None:
                self.send(answer)

    def send(self, message: dict) -> None:
        self.out.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
        self.out.flush()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) not in (1, 2):
        print("usage: python -m ai_frontdesk.agenda_server <agenda.toml> [<database>]", file=sys.stderr)
        return 2
    try:
        settings = load_settings(args[0])
    except ValueError as e:
        # one line, as the rest of the command says what it cannot use: the desk that started it shows it
        print(f"ai-frontdesk: {e}", file=sys.stderr)
        return 2
    database = args[1] if len(args) == 2 else settings.database
    try:
        agenda = ReferenceAgenda(settings, database)
    except (OSError, sqlite3.Error) as e:
        # the folder it is in cannot be made, or the file cannot be opened: the same one line
        print(f"ai-frontdesk: {args[0]}: the database {database} cannot be opened ({getattr(e, 'strerror', None) or e})", file=sys.stderr)
        return 2
    try:
        Server(agenda).serve()
    finally:
        agenda.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
