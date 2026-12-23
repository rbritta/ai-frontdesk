"""The deployment: one `frontdesk.toml` says who the business is, which subjects it handles and how far the
agent may go in each, what it asks a new person, and the fixed messages the team approved.

Nothing in it is code. A key it does not know is refused with the closest one it does, so a typo cannot
silently turn a subject a person must handle into one the agent answers."""

from __future__ import annotations

import difflib
import math
import os
import re
import string
import tomllib
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .addresses import digits

CONFIG_NAME = "frontdesk.toml"
# autonomous: the agent answers. draft: the agent writes, the team sends. person: the agent only calls someone.
MODES = ("autonomous", "draft", "person")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# who serves the model: Claude through the Anthropic API, Claude through the Claude Agent SDK (agent_sdk.py),
# or a GPT model through the Codex CLI (codex.py)
PROVIDERS = ("anthropic", "claude-agent-sdk", "codex")
FIELD_KINDS = ("text", "date", "phone", "email")
NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# said by code, never by the model: who is answering, that a person was called, that something went wrong
REQUIRED_MESSAGES = ("disclosure", "handoff", "trouble")
# when the desk writes first: the team booked, moved or cancelled an appointment; one is coming up; one
# happened; one was missed
OCCASIONS = ("booked", "moved", "cancelled", "reminder", "after", "missed")
# what a message the desk starts may fill in. The old_ ones are where a moved appointment was.
TEMPLATE_FIELDS = ("name", "first_name", "business", "service", "professional", "weekday", "date", "time")
MOVED_FIELDS = ("old_weekday", "old_date", "old_time", "old_professional")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# the weekdays as a table of hours names them, from Monday
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# what becomes of a turn in which the agent reads the person as upset: someone is called, the team is only
# told, or the agent is not asked at all
UPSET = ("person", "note", "off")
# the team's commands, by their own names: [team.commands] gives them others
COMMANDS = ("queue", "send", "drop", "keep", "guide", "withdraw", "say", "back", "clear", "who")
# what the team reads, by key, with the fields each may use: [team.messages] replaces any of them
TEAM_TEXTS = {
    "desk": "the desk",
    "urgent": "URGENT. ",
    "late": "LATE. ",
    "no_subject": "no subject",
    "draft": "{person}, draft {draft} [{about}]:\n{text}",
    "handoff": "{urgent}{person} needs a person [{subject}]: {reason}",
    "they_wrote": "They wrote: {text}",
    "message": "{person} wrote: {text}",
    "document": "{person} sent a file: {text}: {reason}",
    "late_notice": "{urgent}{late}{person}: {reason}",
    "note": "{person}, note: {reason}",
    "note_text": "{person}, note: {reason}: {text}",
    "answer_draft": "> {send} {draft} | {send} {draft} new text | {drop} {draft} reason",
    "answer_person": "> {say} #{number} text | {back} #{number}",
    "answer_clear": "> {clear} #{number}",
    "answer_clear_desk": "> {clear}",
    "nothing_waiting": "Nothing is waiting.",
    "waiting_since": "{urgent}{person}, waiting since {since}",
    "sent": "Sent to {person}.",
    "dropped": "Draft {draft} dropped.",
    "dropped_keep": "Draft {draft} dropped. `{keep} {draft}` makes that reason guidance for its subject.",
    "guidance": "Guidance {number} for `{subject}` ({date}): {text}",
    "no_guidance": "No guidance in force.",
    "withdrawn": "Guidance {number} withdrawn.",
    "not_in_force": "No guidance {number} in force.",
    "given_back": "The agent has {person}'s conversation again.",
    "not_taken": "No one had taken {person}'s conversation.",
    "nobody": "Nobody on record matches '{text}'.",
    "cleared": "{count} cleared.",
    "not_done": "Not done: {why}",
    "card_wrote": "wrote first on {first}, last on {last}",
    "card_talked": "; {count} conversation{s}, the last about {subject} ({outcome})",
    "nothing_routed": "nothing routed",
    "unanswered": "unanswered",
    "card_record": "on record: {fields}",
    "card_missing": "missing from the record: {fields}",
    "card_changes": "through the desk: booked {booked}, moved {moved}, cancelled {cancelled}, confirmed {confirmed}",
    "card_late_changes": "; {count} of the changes less than a day before the appointment",
    "card_team_changes": "changed by the team: moved {moved}, cancelled {cancelled}",
    "card_documents": "documents: {what}",
    "card_waiting_for": "waiting for {kinds}",
    "card_files": "{count} file{s} kept",
    "card_needed": "a person was needed in {count} of {turns} turn{s}",
    "card_opted_out": "asked for no messages the desk starts",
    "card_handoff": "now: a person has the conversation since {since} [{subject}]",
    "card_draft": "now: draft {draft} waits to be read",
    "next_appointment": "next appointment: {service} with {professional} on {weekday}, {date}, at {time} ({status})",
    "last_appointment": "last appointment: {service} with {professional} on {weekday}, {date}, at {time} ({status})",
    "attendance": "the last {days} days: {came} attended, {missed} missed",
    # a command and what it does, a line each: the columns are lined up again once the names are in
    "help": (
        "    {queue}   what waits, everyone: the urgent first, then whoever waited longest\n"
        "    {send} 12   send draft 12 as written\n"
        "    {send} 12 new text   or rewritten\n"
        "    {drop} 12 reason   not this one: the agent is told why and writes it again\n"
        "    {keep} 12 [text]   make that reason (or this text) guidance for the draft's subject\n"
        "    {guide}   the guidance in force\n"
        "    {guide} subject text   a new piece of it\n"
        "    {withdraw} 3   withdraw guidance 3\n"
        "    {say} #5 text   write to person 5 yourself\n"
        "    {back} #5   give person 5's conversation back to the agent\n"
        "    {clear} [#5]   the notes and files of person 5 (or about the desk itself) were read\n"
        "    {who} #5   who person 5 is: their record, their appointments, what happened with them\n"
        "    {who} name   the people a name, a phone number or a detail of the record belongs to"
    ),
}


class ConfigError(ValueError):
    pass


def write_date(day: date, form: str) -> str:
    """A date as `form` writes it (strftime), with %-d and %-m, the day and the month without a leading zero,
    on every system: "%B %-d" is "March 3"."""
    return day.strftime(form.replace("%-d", str(day.day)).replace("%-m", str(day.month)))


@dataclass(frozen=True)
class Business:
    name: str
    kind: str
    timezone: str
    about: str = ""
    # words a reply may use only where a source uses them: medicines, diagnoses, what the front desk must not
    # bring up on its own
    sourced_terms: tuple[str, ...] = ()

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@dataclass(frozen=True)
class Subject:
    name: str
    about: str
    mode: str
    # the approved message the person gets when this subject is a person's to answer
    reply: str = "handoff"
    # phrases that route here before the model is asked: an emergency is not left to a classification
    signals: tuple[str, ...] = ()
    urgent: bool = False


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str = "text"
    required: bool = True
    # "name": the field that holds the person's name, for the agenda, the reminders and the team
    role: str = ""
    # whether the model is shown the value, or only that the record has it: a date of birth is the
    # business's to keep, and the agent has nothing to do with it
    shown: bool = True
    # whether the value goes to the agenda with a booking, for the business's own record of the person
    agenda: bool = False


@dataclass(frozen=True)
class Prices:
    """US dollars per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float


@dataclass(frozen=True)
class ModelConfig:
    name: str = "claude-opus-5-5"
    effort: str = "medium"
    max_tokens: int = 2048
    # on a model that has them, a request its safety classifiers decline is retried on another model
    fallbacks: bool = True
    prices: Prices | None = None
    provider: str = "anthropic"
    # with the Codex CLI: the program to run, and the folder it keeps its login in (nothing else may be there).
    # With the Claude Agent SDK: the `claude` to run, when it is not the one the SDK brings
    command: str = ""
    home: Path | None = None
    # how long one call may take, in seconds, and how many times the API's client tries again: a model that
    # does not answer must not hold a turn, and the person waiting on it, for the SDK's ten minutes
    timeout: float = 60.0
    retries: int = 1


@dataclass(frozen=True)
class Limits:
    # model calls in one turn; past it the turn goes to a person
    rounds: int = 6
    # a conversation is one request prefix that only grows: after this silence, or this many messages, the
    # next message starts a new one from the person's record
    session_idle_hours: float = 12.0
    session_messages: int = 80
    # pieces of guidance the team may keep for one subject: the list is read by the agent in every conversation
    guidance: int = 12
    # how long one turn may take, in seconds: past it, no more calls to the model, and a person takes the turn
    turn_seconds: float = 180.0
    # turns with the model one person may have in an hour, and dollars the model may cost the desk in a day:
    # past either, a person is called instead of the model. 0: no limit.
    person_turns_hour: int = 30
    day_dollars: float = 0.0


@dataclass(frozen=True)
class AgendaConfig:
    """Where the business's agenda is: an MCP server started as a command, or one at a URL."""

    command: tuple[str, ...] = ()
    url: str = ""
    # the environment variable that holds the bearer token of a server at a URL
    token_env: str = ""
    # the environment variables a `command` is given, by name, besides what any program needs to start: the
    # server's own key, say. Nothing else of the desk's environment reaches it
    env: tuple[str, ...] = ()
    # the subject in which the agent works with the agenda; its mode decides how far (see the README)
    subject: str = "scheduling"
    timeout: float = 30.0
    # how far back the person's appointments are read, to tell the team who they are when one is called
    history_days: int = 180
    # someone who missed this many appointments in those days is booked by the team, not by the agent. 0: no rule.
    missed_limit: int = 0
    # the agent moves or cancels an appointment up to this many hours before it; closer than that, the team does. 0: any time.
    notice_hours: float = 0.0


@dataclass(frozen=True)
class DocumentKind:
    """A document the business asks people for: its name in code, what the team calls it, what it is."""

    name: str
    label: str
    about: str = ""


@dataclass(frozen=True)
class DocumentsConfig:
    # where the files people send are written, one folder per person
    folder: Path
    kinds: tuple[DocumentKind, ...] = ()
    types: tuple[str, ...] = ("image/jpeg", "image/png", "application/pdf")
    max_mb: float = 20.0
    # what is kept from one person in 24 hours: this many files, this many megabytes. 0 is no limit
    person_files_day: int = 30
    person_mb_day: float = 100.0


@dataclass(frozen=True)
class OutreachRule:
    """One message the desk starts: on what occasion, which approved text, and how far it goes on its own."""

    when: str
    message: str
    # autonomous: it is sent. draft: it waits for the team. person: the team is only told it is due.
    mode: str = "draft"
    # reminder: this many hours before the appointment. after, missed: this many hours after it.
    hours: float = 24.0
    # only for appointments of these services; empty means any
    services: tuple[str, ...] = ()
    # reminder only: this many hours before the appointment, one still not confirmed is told to the team
    unanswered_hours: float = 0.0


@dataclass(frozen=True)
class OutreachConfig:
    rules: tuple[OutreachRule, ...] = ()
    # nothing is sent between these two times of the business's day: it waits for the next pass
    quiet: tuple[time, time] | None = None
    # stops the messages the desk starts, without asking the model: a one-word phrase when it is the whole
    # message, a longer one wherever it is in it
    stop: tuple[str, ...] = ()
    # the approved message that answers it
    stopped: str = "stopped"
    # how a date is written in a message: the weekdays from Monday, and a strftime format
    weekdays: tuple[str, ...] = WEEKDAYS
    date_format: str = "%Y-%m-%d"
    # how far ahead the desk watches the agenda for what the team changes
    days_ahead: int = 60


@dataclass(frozen=True)
class TeamConfig:
    """The team's side of the deal: what an upset person gets, when the team is there, and how long a person
    may wait for it."""

    upset: str = "person"
    # the team's hours, by weekday from Monday, each a tuple of (from, to): a wait is counted only inside
    # them. Empty: the team is always there.
    hours: tuple[tuple[tuple[time, time], ...], ...] = ()
    # the approved message a person also gets when someone is called outside those hours
    away: str = ""
    # how many minutes of the team's hours a person may wait before the team is told again: for a call marked
    # urgent, for any other call, and for a reply the agent wrote that waits to be read. 0: no limit.
    urgent_minutes: float = 0.0
    person_minutes: float = 0.0
    draft_minutes: float = 0.0
    # what the team reads, where it is not TEAM_TEXTS: key -> text
    messages: dict[str, str] = field(default_factory=dict)
    # other names for the commands: the name the team writes -> the command
    commands: dict[str, str] = field(default_factory=dict)
    # the language the agent writes in for the team (a handoff's reason, a note), when not English
    language: str = ""
    # the registration field whose role is the name: the name the team's lines give a person the channel gave none
    named: str = ""

    def limit(self, what: str) -> float:
        """The limit, in minutes, of a kind of wait: urgent, person or draft."""
        return {"urgent": self.urgent_minutes, "person": self.person_minutes, "draft": self.draft_minutes}[what]

    def text(self, key: str, **fields) -> str:
        """A text for the team, in the business's words when it gave them."""
        return self.messages.get(key, TEAM_TEXTS[key]).format(**fields)

    def command(self, name: str) -> str:
        """The command a word the team wrote stands for: its own name, or one the business gave it."""
        return self.commands.get(name, name)

    def name_of(self, command: str) -> str:
        """What the team writes for a command: the first name the business gave it, else its own."""
        return next((alias for alias, c in self.commands.items() if c == command), command)


@dataclass(frozen=True)
class WhatsAppConfig:
    """The WhatsApp Cloud API as a channel. The secrets are named, not written: each is read from the
    environment variable the configuration points at."""

    phone_number_id: str
    token_env: str = "WHATSAPP_TOKEN"
    # signs every webhook: a request without a valid signature is refused
    secret_env: str = "WHATSAPP_APP_SECRET"
    # what Meta sends back when it checks the webhook's address
    verify_env: str = "WHATSAPP_VERIFY_TOKEN"
    api: str = "https://graph.facebook.com/v26.0"
    # the team's own numbers: what they write is a command, and they are sent the notices
    team: tuple[str, ...] = ()
    # messages one person sends within this many seconds of each other are one turn. A file gives 0.1 or more:
    # at 0, which only a table built in code can ask for, the turn runs inside the delivery, and that is for tests
    wait_seconds: float = 8.0
    # how often the desk makes its pass over the agenda, for the messages it starts
    tick_minutes: float = 5.0
    # the approved messages Meta knows as templates: the key in [messages] -> the template's name
    templates: dict[str, str] = field(default_factory=dict)
    language: str = "en_US"


@dataclass(frozen=True)
class Config:
    root: Path
    business: Business
    subjects: dict[str, Subject]
    messages: dict[str, str]
    model: ModelConfig = field(default_factory=ModelConfig)
    limits: Limits = field(default_factory=Limits)
    registration: tuple[Field, ...] = ()
    store: Path = Path(".frontdesk/frontdesk.db")
    knowledge: Path | None = None
    passages: int = 4
    agenda: AgendaConfig | None = None
    outreach: OutreachConfig | None = None
    documents: DocumentsConfig | None = None
    whatsapp: WhatsAppConfig | None = None
    team: TeamConfig = field(default_factory=TeamConfig)

    def message(self, key: str) -> str:
        return self.messages[key]

    def name_of(self, record: dict) -> str | None:
        """The person's name as their record has it: the field whose role is the name, else one called
        `full_name` or `name`."""
        return name_in(record, next((f.name for f in self.registration if f.role == "name"), ""))

    def for_agenda(self, record: dict) -> dict[str, str]:
        """The record's fields the business wants in its agenda with a booking."""
        return {f.name: record[f.name] for f in self.registration if f.agenda and record.get(f.name)}


def find_config(path: str | os.PathLike | None = None, cwd: str | os.PathLike | None = None) -> Path | None:
    """`path`, then $AI_FRONTDESK_CONFIG, then frontdesk.toml in the working folder or any folder above it."""
    named = path or os.environ.get("AI_FRONTDESK_CONFIG")
    if named:
        p = Path(named)
        return p / CONFIG_NAME if p.is_dir() else p
    here = Path(cwd or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / CONFIG_NAME).is_file():
            return folder / CONFIG_NAME
    return None


def load_config(path: str | os.PathLike | None = None, cwd: str | os.PathLike | None = None) -> Config:
    p = find_config(path, cwd)
    if p is None or not p.is_file():
        raise ConfigError(f"no {CONFIG_NAME} here or above: pass --config" if p is None else f"{p}: no such file")
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8-sig"))  # -sig: Notepad's BOM is not an error
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{p}: {e}") from e
    return parse_config(data, p.parent)


def _only(table: dict, allowed: tuple[str, ...], where: str) -> None:
    for key in table:
        if key not in allowed:
            close = difflib.get_close_matches(key, allowed, n=1)
            hint = f"did you mean {close[0]!r}?" if close else f"known: {', '.join(allowed)}"
            raise ConfigError(f"{where}: unknown key {key!r}; {hint}")


def _table(data: dict, key: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a table")
    return value


def _text(table: dict, key: str, where: str, default: str | None = None) -> str:
    value = table.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}: `{key}` must be text" + ("" if key in table else " (it is missing)"))
    return value.strip()


def _number(table: dict, key: str, where: str, default, kind=int, least=1, most=None):
    value = table.get(key, default)
    wanted = f"{where}: `{key}` must be a number, " + (f"{least} or more" if most is None else f"from {least} to {most}")
    if isinstance(value, bool) or not isinstance(value, (int, float) if kind is float else int):
        raise ConfigError(wanted)
    # TOML writes `inf` and `nan` as numbers, and neither is a time or an amount: a wait of `inf` never ends,
    # and `nan` is under no least and over no most
    if isinstance(value, float) and not math.isfinite(value):
        raise ConfigError(f"{wanted}, and {value} is not one")
    if value < least or (most is not None and value > most):
        raise ConfigError(wanted)
    return kind(value)


def _flag(table: dict, key: str, where: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: `{key}` must be true or false")
    return value


def parse_config(data: dict, root: str | os.PathLike) -> Config:
    root = Path(root)
    _only(
        data,
        (
            "business",
            "model",
            "limits",
            "store",
            "knowledge",
            "agenda",
            "outreach",
            "documents",
            "whatsapp",
            "team",
            "registration",
            "subjects",
            "messages",
        ),
        "frontdesk.toml",
    )

    b = _table(data, "business")
    _only(b, ("name", "kind", "timezone", "about", "sourced_terms"), "[business]")
    business = Business(
        name=_text(b, "name", "[business]"),
        kind=_text(b, "kind", "[business]"),
        timezone=_text(b, "timezone", "[business]"),
        about=str(b.get("about", "")).strip(),
        sourced_terms=_phrases(b, "sourced_terms", "[business]"),
    )
    try:
        business.zone
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ConfigError(f"[business]: `timezone` {business.timezone!r} is not a time zone (an IANA name, like Europe/Lisbon)") from e

    messages = _table(data, "messages")
    for key, text in messages.items():
        if not isinstance(text, str) or not text.strip():
            raise ConfigError(f"[messages]: `{key}` must be text")
    messages = {key: text.strip() for key, text in messages.items()}
    for key in REQUIRED_MESSAGES:
        if key not in messages:
            raise ConfigError(f"[messages]: `{key}` is missing (the agent never writes that one itself)")

    subjects: dict[str, Subject] = {}
    for name, s in _table(data, "subjects").items():
        where = f"[subjects.{name}]"
        if not NAME.match(name):
            raise ConfigError(f"{where}: a subject's name is lowercase letters, digits and _, starting with a letter")
        if not isinstance(s, dict):
            raise ConfigError(f"{where} must be a table")
        _only(s, ("about", "mode", "reply", "signals", "urgent"), where)
        mode = s.get("mode")
        if mode not in MODES:
            raise ConfigError(f"{where}: `mode` must be one of {', '.join(MODES)}")
        signals = s.get("signals", [])
        if not isinstance(signals, list) or not all(isinstance(x, str) and x.strip() for x in signals):
            raise ConfigError(f"{where}: `signals` must be a list of phrases")
        if signals and mode != "person":
            raise ConfigError(
                f"{where}: `signals` call a person before the agent is asked, so they belong to a subject whose mode is person"
            )
        reply = _text(s, "reply", where, "handoff")
        if reply not in messages:
            raise ConfigError(f"{where}: `reply` names the message {reply!r}, and [messages] has none by that name")
        subjects[name] = Subject(
            name=name,
            about=_text(s, "about", where),
            mode=mode,
            reply=reply,
            signals=tuple(x.strip() for x in signals),
            urgent=_flag(s, "urgent", where, False),
        )
    if not subjects:
        raise ConfigError("[subjects]: declare at least one subject")
    if all(s.mode == "person" for s in subjects.values()):
        raise ConfigError("[subjects]: every subject is a person's; the agent would have nothing to answer")

    fields: list[Field] = []
    raw_fields = data.get("registration", [])
    if not isinstance(raw_fields, list):
        raise ConfigError("[[registration]] must be a list of fields")
    for i, f in enumerate(raw_fields, 1):
        where = f"[[registration]] #{i}"
        if not isinstance(f, dict):
            raise ConfigError(f"{where} must be a table")
        _only(f, ("name", "label", "kind", "required", "role", "shown", "agenda"), where)
        name = _text(f, "name", where)
        if not NAME.match(name):
            raise ConfigError(f"{where}: `name` is lowercase letters, digits and _, starting with a letter")
        if name in {x.name for x in fields}:
            raise ConfigError(f"{where}: the field {name!r} is defined twice")
        kind = f.get("kind", "text")
        if kind not in FIELD_KINDS:
            raise ConfigError(f"{where}: `kind` must be one of {', '.join(FIELD_KINDS)}")
        role = f.get("role", "")
        if role not in ("", "name"):
            raise ConfigError(f'{where}: `role` can only be "name": the field that holds the person\'s name')
        if role and any(x.role == role for x in fields):
            raise ConfigError(f"{where}: another field already has the role {role!r}")
        fields.append(
            Field(
                name=name,
                label=_text(f, "label", where, name),
                kind=kind,
                required=_flag(f, "required", where, True),
                role=role,
                shown=_flag(f, "shown", where, True),
                agenda=_flag(f, "agenda", where, False),
            )
        )

    m = _table(data, "model")
    _only(m, ("name", "effort", "max_tokens", "fallbacks", "prices", "provider", "command", "home", "timeout", "retries"), "[model]")
    provider = m.get("provider", "anthropic")
    if provider not in PROVIDERS:
        raise ConfigError(f"[model]: `provider` must be one of {', '.join(PROVIDERS)}")
    if provider == "anthropic" and "command" in m:
        raise ConfigError('[model]: `command` is for `provider = "codex"` or `"claude-agent-sdk"`: the program to run')
    if provider != "codex" and "home" in m:
        raise ConfigError('[model]: `home` is for `provider = "codex"`: the folder Codex keeps its login in')
    if provider == "codex" and "name" not in m:
        raise ConfigError('[model]: `provider = "codex"` needs `name`, the model Codex is to use')
    effort = m.get("effort", "medium")
    if effort not in EFFORTS:
        raise ConfigError(f"[model]: `effort` must be one of {', '.join(EFFORTS)}")
    prices = None
    if "prices" in m:
        p = m["prices"]
        keys = ("input", "output", "cache_read", "cache_write")
        if not isinstance(p, dict):
            raise ConfigError("[model]: `prices` must be a table")
        _only(p, keys, "[model] prices")
        prices = Prices(**{k: _number(p, k, "[model] prices", None, float, 0) for k in keys})
    model = ModelConfig(
        name=_text(m, "name", "[model]", "claude-opus-5-5"),
        effort=effort,
        max_tokens=_number(m, "max_tokens", "[model]", 2048, int, 256),
        fallbacks=_flag(m, "fallbacks", "[model]", True),
        prices=prices,
        provider=provider,
        command=_text(m, "command", "[model]") if "command" in m else ("codex" if provider == "codex" else ""),
        home=root / _text(m, "home", "[model]", ".frontdesk/codex") if provider == "codex" else None,
        # the command-line connectors start a program at every call, which takes longer than the API
        timeout=_number(m, "timeout", "[model]", 60.0 if provider == "anthropic" else 300.0, float, 1),
        retries=_number(m, "retries", "[model]", 1, int, 0),
    )

    lim = _table(data, "limits")
    _only(
        lim,
        ("rounds", "session_idle_hours", "session_messages", "guidance", "turn_seconds", "person_turns_hour", "day_dollars"),
        "[limits]",
    )
    limits = Limits(
        rounds=_number(lim, "rounds", "[limits]", 6, int, 2),
        session_idle_hours=_number(lim, "session_idle_hours", "[limits]", 12.0, float, 0.01),
        session_messages=_number(lim, "session_messages", "[limits]", 80, int, 4),
        guidance=_number(lim, "guidance", "[limits]", 12, int, 0),
        turn_seconds=_number(lim, "turn_seconds", "[limits]", 180.0, float, 10),
        person_turns_hour=_number(lim, "person_turns_hour", "[limits]", 30, int, 0),
        day_dollars=_number(lim, "day_dollars", "[limits]", 0.0, float, 0),
    )

    agenda = None
    if "agenda" in data:
        a = _table(data, "agenda")
        _only(a, ("command", "url", "token_env", "env", "subject", "timeout", "history_days", "missed_limit", "notice_hours"), "[agenda]")
        command = a.get("command", [])
        if not isinstance(command, list) or not all(isinstance(x, str) and x for x in command):
            raise ConfigError("[agenda]: `command` must be a list: the program that serves the agenda over MCP, and its arguments")
        url = a.get("url", "")
        if not isinstance(url, str) or (url and not url.startswith(("http://", "https://"))):
            raise ConfigError("[agenda]: `url` must be the http(s) address of an MCP server")
        if bool(command) == bool(url):
            raise ConfigError("[agenda]: give `command` or `url`, one of them: where the agenda's MCP server is")
        env = _phrases(a, "env", "[agenda]")
        if env and not command:
            raise ConfigError(
                "[agenda]: `env` names the environment variables a `command` is given, and a server at a `url` is not started"
            )
        subject = _text(a, "subject", "[agenda]", "scheduling")
        if subject not in subjects:
            raise ConfigError(f"[agenda]: `subject` names {subject!r}, and [subjects] has none by that name")
        agenda = AgendaConfig(
            command=tuple(command),
            url=url,
            token_env=str(a.get("token_env", "")),
            env=env,
            subject=subject,
            timeout=_number(a, "timeout", "[agenda]", 30.0, float, 1),
            history_days=_number(a, "history_days", "[agenda]", 180, int, 0),
            missed_limit=_number(a, "missed_limit", "[agenda]", 0, int, 0),
            notice_hours=_number(a, "notice_hours", "[agenda]", 0.0, float, 0),
        )
    outreach = _outreach(data, messages, agenda) if "outreach" in data else None

    st = _table(data, "store")
    _only(st, ("path",), "[store]")
    k = _table(data, "knowledge")
    _only(k, ("config", "passages"), "[knowledge]")
    return Config(
        root=root,
        business=business,
        subjects=subjects,
        messages=messages,
        model=model,
        limits=limits,
        registration=tuple(fields),
        store=root / _text(st, "path", "[store]", ".frontdesk/frontdesk.db"),
        knowledge=root / _text(k, "config", "[knowledge]") if "config" in k else None,
        passages=_number(k, "passages", "[knowledge]", 4, int, 1),
        agenda=agenda,
        outreach=outreach,
        documents=_documents(data, root) if "documents" in data else None,
        whatsapp=_whatsapp(data, messages) if "whatsapp" in data else None,
        team=replace(_team(data, messages), named=next((f.name for f in fields if f.role == "name"), "")),
    )


def _fields(text: str, where: str) -> list[str]:
    """The {fields} a text uses, by name: `{}` is one with no name, which no text is given."""
    try:
        return [name for _, name, _, _ in string.Formatter().parse(text) if name is not None]
    except ValueError as e:
        raise ConfigError(f"{where} is not a text with {{fields}} ({e}): a brace that is meant is written twice, {{{{ or }}}}") from e


def name_in(record: dict, key: str = "") -> str | None:
    """The person's name as their record has it: `key`, the field whose role is the name when there is
    one, else one called `full_name` or `name`."""
    found = record.get(key) if key else record.get("full_name") or record.get("name")
    return str(found).strip() or None if found else None


def _team(data: dict, messages: dict[str, str]) -> TeamConfig:
    """[team]: what an upset person gets, the team's hours, and how long a person may wait for the team."""
    t = _table(data, "team")
    _only(t, ("upset", "hours", "away", "urgent_minutes", "person_minutes", "draft_minutes", "messages", "commands", "language"), "[team]")
    upset = t.get("upset", "person")
    if upset not in UPSET:
        raise ConfigError(f"[team]: `upset` must be one of {', '.join(UPSET)}")
    raw = t.get("hours", {})
    if not isinstance(raw, dict):
        raise ConfigError("[team.hours] must be a table: a weekday, and the hours the team is there on it")
    _only(raw, DAYS, "[team.hours]")
    week = []
    for day in DAYS:
        try:
            spans = tuple((datetime.strptime(a, "%H:%M").time(), datetime.strptime(b, "%H:%M").time()) for a, b in raw.get(day, []))
        except (TypeError, ValueError):
            spans = None
        if spans is None or any(first >= last for first, last in spans):
            raise ConfigError(f'[team.hours]: `{day}` is a list of two times each, the first before the second, like [["08:00", "18:00"]]')
        week.append(spans)
    away = str(t.get("away", "")).strip()
    if away and away not in messages:
        raise ConfigError(f"[team]: `away` names the message {away!r}, and [messages] has none by that name")
    if away and not raw:
        raise ConfigError("[team]: `away` is said outside the team's hours, and there is no [team.hours]")
    texts = t.get("messages", {})
    if not isinstance(texts, dict) or not all(isinstance(v, str) and v.strip() for v in texts.values()):
        raise ConfigError("[team.messages] maps a key of what the team reads to its text")
    for key, text in texts.items():
        if key not in TEAM_TEXTS:
            near = difflib.get_close_matches(key, TEAM_TEXTS, n=1)
            raise ConfigError(f"[team.messages]: no text is called {key!r}" + (f" (did you mean {near[0]!r}?)" if near else ""))
        given = set(_fields(text, f"[team.messages]: `{key}`"))
        known = set(_fields(TEAM_TEXTS[key], key))
        if given - known:
            can = ", ".join(f"{{{x}}}" for x in sorted(known)) or "no field"
            raise ConfigError(f"[team.messages]: `{key}` can use {can}, and it uses {', '.join(f'{{{x}}}' for x in sorted(given - known))}")
    names = t.get("commands", {})
    if not isinstance(names, dict):
        raise ConfigError("[team.commands] maps a word the team writes to the command it stands for")
    for alias, command in names.items():
        if command not in COMMANDS:
            raise ConfigError(f"[team.commands]: `{alias}` stands for {command!r}, and the commands are {', '.join(COMMANDS)}")
        if not re.fullmatch(r"[^\W\d_][\w-]*", alias) or alias != alias.lower():
            raise ConfigError(f"[team.commands]: `{alias}` must be one word in lowercase")
        if alias in COMMANDS and alias != command:
            raise ConfigError(f"[team.commands]: `{alias}` is already the name of a command")
    return TeamConfig(
        upset=upset,
        hours=tuple(week) if raw else (),
        away=away,
        urgent_minutes=_number(t, "urgent_minutes", "[team]", 0.0, float, 0),
        person_minutes=_number(t, "person_minutes", "[team]", 0.0, float, 0),
        draft_minutes=_number(t, "draft_minutes", "[team]", 0.0, float, 0),
        messages={k: v.strip("\n") for k, v in texts.items()},
        commands=dict(names),
        language=str(t.get("language", "")).strip(),
    )


def _whatsapp(data: dict, messages: dict[str, str]) -> WhatsAppConfig:
    """[whatsapp]: the Cloud API's phone number, where its secrets are, the team's numbers, the templates."""
    w = _table(data, "whatsapp")
    keys = (
        "phone_number_id",
        "token_env",
        "secret_env",
        "verify_env",
        "api",
        "team",
        "wait_seconds",
        "tick_minutes",
        "templates",
        "language",
    )
    _only(w, keys, "[whatsapp]")
    templates = w.get("templates", {})
    if not isinstance(templates, dict) or not all(isinstance(v, str) and v.strip() for v in templates.values()):
        raise ConfigError("[whatsapp.templates] maps a key of [messages] to the name of the template Meta approved for it")
    for key in templates:
        if key not in messages:
            raise ConfigError(f"[whatsapp.templates]: [messages] has no {key!r}")
    # the two the channel sends of its own: what it can fill them with
    for key, allowed in (("team_notice", {"what"}), ("reply_waiting", set())):
        extra = sorted(set(_fields(messages.get(key, ""), f"[messages]: `{key}`")) - allowed)
        if key in templates and extra:
            can = f"only {{{', '.join(sorted(allowed))}}}" if allowed else "no field"
            raise ConfigError(f"[messages]: `{key}` can use {can}, and it uses {', '.join(f'{{{x}}}' for x in extra)}")
    team = tuple(digits(n) for n in _phrases(w, "team", "[whatsapp]"))
    if not team or not all(team):
        raise ConfigError(
            "[whatsapp]: `team` lists the team's own phone numbers, with the country code: drafts and calls for a person go to them"
        )
    defaults = WhatsAppConfig(phone_number_id="")
    return WhatsAppConfig(
        phone_number_id=_text(w, "phone_number_id", "[whatsapp]"),
        token_env=_text(w, "token_env", "[whatsapp]", defaults.token_env),
        secret_env=_text(w, "secret_env", "[whatsapp]", defaults.secret_env),
        verify_env=_text(w, "verify_env", "[whatsapp]", defaults.verify_env),
        api=_text(w, "api", "[whatsapp]", defaults.api).rstrip("/"),
        team=team,
        # the most: past it nobody is answered while the desk waits, and a wait no timer takes answers nobody
        wait_seconds=_number(w, "wait_seconds", "[whatsapp]", defaults.wait_seconds, float, 0.1, 60),
        # a day at most: above what the platform's timer takes, the thread of the passes would die waiting
        tick_minutes=_number(w, "tick_minutes", "[whatsapp]", defaults.tick_minutes, float, 0.1, 1440),
        templates={k: v.strip() for k, v in templates.items()},
        language=_text(w, "language", "[whatsapp]", defaults.language),
    )


def _documents(data: dict, root: Path) -> DocumentsConfig:
    """[documents]: the files the business takes from people, and the documents it asks them for."""
    d = _table(data, "documents")
    _only(d, ("folder", "types", "max_mb", "person_files_day", "person_mb_day", "kinds"), "[documents]")
    kinds: list[DocumentKind] = []
    raw = d.get("kinds", [])
    if not isinstance(raw, list):
        raise ConfigError("[[documents.kinds]] must be a list")
    for i, k in enumerate(raw, 1):
        where = f"[[documents.kinds]] #{i}"
        if not isinstance(k, dict):
            raise ConfigError(f"{where} must be a table")
        _only(k, ("name", "label", "about"), where)
        name = _text(k, "name", where)
        if not NAME.match(name):
            raise ConfigError(f"{where}: `name` is lowercase letters, digits and _, starting with a letter")
        if name in {x.name for x in kinds}:
            raise ConfigError(f"{where}: the document {name!r} is defined twice")
        kinds.append(DocumentKind(name=name, label=_text(k, "label", where, name), about=str(k.get("about", "")).strip()))
    return DocumentsConfig(
        folder=root / _text(d, "folder", "[documents]", ".frontdesk/files"),
        kinds=tuple(kinds),
        types=_phrases(d, "types", "[documents]") or DocumentsConfig.types,
        max_mb=_number(d, "max_mb", "[documents]", 20.0, float, 0.01),
        person_files_day=_number(d, "person_files_day", "[documents]", 30, int, 0),
        person_mb_day=_number(d, "person_mb_day", "[documents]", 100.0, float, 0),
    )


def _phrases(table: dict, key: str, where: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        raise ConfigError(f"{where}: `{key}` must be a list of texts")
    return tuple(x.strip() for x in value)


def _outreach(data: dict, messages: dict[str, str], agenda: AgendaConfig | None) -> OutreachConfig:
    """[outreach]: the messages the desk starts. Each is an approved text with fields; none is written by the model."""
    o = _table(data, "outreach")
    _only(o, ("quiet", "stop", "stopped", "weekdays", "date_format", "days_ahead", "messages"), "[outreach]")
    if agenda is None:
        raise ConfigError("[outreach]: the messages the desk starts follow the agenda, and there is no [agenda]")
    quiet = None
    if "quiet" in o:
        try:
            first, last = (datetime.strptime(x, "%H:%M").time() for x in o["quiet"])
        except (TypeError, ValueError):
            raise ConfigError('[outreach]: `quiet` is two times, like ["20:00", "08:00"]: nothing is sent between them') from None
        quiet = (first, last)
    stop = _phrases(o, "stop", "[outreach]")
    stopped = _text(o, "stopped", "[outreach]", "stopped")
    if stop and stopped not in messages:
        raise ConfigError(f"[outreach]: `stop` needs the message that answers it, and [messages] has no {stopped!r}")
    weekdays = _phrases(o, "weekdays", "[outreach]") or WEEKDAYS
    if len(weekdays) != 7:
        raise ConfigError("[outreach]: `weekdays` is the seven names, from Monday")
    date_format = _text(o, "date_format", "[outreach]", "%Y-%m-%d")
    try:
        written = write_date(date(2026, 1, 2), date_format)
    except ValueError:
        written = ""
    if not any(c.isdigit() for c in written):
        raise ConfigError("[outreach]: `date_format` must be a strftime format that writes the date, like %d/%m/%Y")

    rules = []
    raw = o.get("messages", [])
    if not isinstance(raw, list):
        raise ConfigError("[[outreach.messages]] must be a list")
    for i, r in enumerate(raw, 1):
        where = f"[[outreach.messages]] #{i}"
        if not isinstance(r, dict):
            raise ConfigError(f"{where} must be a table")
        _only(r, ("when", "message", "mode", "hours", "services", "unanswered_hours"), where)
        when = r.get("when")
        if when not in OCCASIONS:
            raise ConfigError(f"{where}: `when` must be one of {', '.join(OCCASIONS)}")
        key = _text(r, "message", where)
        if key not in messages:
            raise ConfigError(f"{where}: `message` names {key!r}, and [messages] has none by that name")
        allowed = TEMPLATE_FIELDS + (MOVED_FIELDS if when == "moved" else ())
        for name in _fields(messages[key], f"[messages]: `{key}`"):
            if name not in allowed:
                raise ConfigError(f"[messages]: `{key}` uses {{{name}}}; a {when} message can fill in: {', '.join(allowed)}")
        mode = r.get("mode", "draft")
        if mode not in MODES:
            raise ConfigError(f"{where}: `mode` must be one of {', '.join(MODES)}")
        timed = when in ("reminder", "after", "missed")
        if not timed and "hours" in r:
            raise ConfigError(f"{where}: `hours` belongs to a reminder, an after or a missed message; a {when} one goes when it happens")
        hours = _number(r, "hours", where, 24.0 if when == "reminder" else 0.0, float, 0)
        unanswered = _number(r, "unanswered_hours", where, 0.0, float, 0)
        if unanswered and (when != "reminder" or unanswered >= hours):
            raise ConfigError(f"{where}: `unanswered_hours` belongs to a reminder, and is fewer hours than its `hours`")
        rules.append(
            OutreachRule(
                when=when, message=key, mode=mode, hours=hours, services=_phrases(r, "services", where), unanswered_hours=unanswered
            )
        )
    return OutreachConfig(
        rules=tuple(rules),
        quiet=quiet,
        stop=stop,
        stopped=stopped,
        weekdays=weekdays,
        date_format=date_format,
        days_ahead=_number(o, "days_ahead", "[outreach]", 60, int, 1),
    )
