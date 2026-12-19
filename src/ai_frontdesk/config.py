"""The deployment: one `frontdesk.toml` says who the business is, which subjects it handles and how far the
agent may go in each, what it asks a new person, and the fixed messages the team approved.

Nothing in it is code. A key it does not know is refused with the closest one it does, so a typo cannot
silently turn a subject a person must handle into one the agent answers."""

from __future__ import annotations

import difflib
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CONFIG_NAME = "frontdesk.toml"
# autonomous: the agent answers. draft: the agent writes, the team sends. person: the agent only calls someone.
MODES = ("autonomous", "draft", "person")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
FIELD_KINDS = ("text", "date", "phone", "email")
NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# said by code, never by the model: who is answering, that a person was called, that something went wrong
REQUIRED_MESSAGES = ("disclosure", "handoff", "trouble")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Business:
    name: str
    kind: str
    timezone: str
    about: str = ""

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


@dataclass(frozen=True)
class Limits:
    # model calls in one turn; past it the turn goes to a person
    rounds: int = 6
    # a conversation is one request prefix that only grows: after this silence, or this many messages, the
    # next message starts a new one from the person's record
    session_idle_hours: float = 12.0
    session_messages: int = 80


@dataclass(frozen=True)
class AgendaConfig:
    """Where the business's agenda is: an MCP server started as a command, or one at a URL."""

    command: tuple[str, ...] = ()
    url: str = ""
    # the environment variable that holds the bearer token of a server at a URL
    token_env: str = ""
    # the subject in which the agent works with the agenda; its mode decides how far (see the README)
    subject: str = "scheduling"
    timeout: float = 30.0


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

    def message(self, key: str) -> str:
        return self.messages[key]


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


def _number(table: dict, key: str, where: str, default, kind=int, least=1):
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float) if kind is float else int) or value < least:
        raise ConfigError(f"{where}: `{key}` must be a number, {least} or more")
    return kind(value)


def _flag(table: dict, key: str, where: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{where}: `{key}` must be true or false")
    return value


def parse_config(data: dict, root: str | os.PathLike) -> Config:
    root = Path(root)
    _only(data, ("business", "model", "limits", "store", "knowledge", "agenda", "registration", "subjects", "messages"), "frontdesk.toml")

    b = _table(data, "business")
    _only(b, ("name", "kind", "timezone", "about"), "[business]")
    business = Business(
        name=_text(b, "name", "[business]"),
        kind=_text(b, "kind", "[business]"),
        timezone=_text(b, "timezone", "[business]"),
        about=str(b.get("about", "")).strip(),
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

    fields = []
    raw_fields = data.get("registration", [])
    if not isinstance(raw_fields, list):
        raise ConfigError("[[registration]] must be a list of fields")
    for i, f in enumerate(raw_fields, 1):
        where = f"[[registration]] #{i}"
        if not isinstance(f, dict):
            raise ConfigError(f"{where} must be a table")
        _only(f, ("name", "label", "kind", "required"), where)
        name = _text(f, "name", where)
        if not NAME.match(name):
            raise ConfigError(f"{where}: `name` is lowercase letters, digits and _, starting with a letter")
        if name in {x.name for x in fields}:
            raise ConfigError(f"{where}: the field {name!r} is defined twice")
        kind = f.get("kind", "text")
        if kind not in FIELD_KINDS:
            raise ConfigError(f"{where}: `kind` must be one of {', '.join(FIELD_KINDS)}")
        fields.append(Field(name=name, label=_text(f, "label", where, name), kind=kind, required=_flag(f, "required", where, True)))

    m = _table(data, "model")
    _only(m, ("name", "effort", "max_tokens", "fallbacks", "prices"), "[model]")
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
    )

    lim = _table(data, "limits")
    _only(lim, ("rounds", "session_idle_hours", "session_messages"), "[limits]")
    limits = Limits(
        rounds=_number(lim, "rounds", "[limits]", 6, int, 2),
        session_idle_hours=_number(lim, "session_idle_hours", "[limits]", 12.0, float, 0.01),
        session_messages=_number(lim, "session_messages", "[limits]", 80, int, 4),
    )

    agenda = None
    if "agenda" in data:
        a = _table(data, "agenda")
        _only(a, ("command", "url", "token_env", "subject", "timeout"), "[agenda]")
        command = a.get("command", [])
        if not isinstance(command, list) or not all(isinstance(x, str) and x for x in command):
            raise ConfigError("[agenda]: `command` must be a list: the program that serves the agenda over MCP, and its arguments")
        url = a.get("url", "")
        if not isinstance(url, str) or (url and not url.startswith(("http://", "https://"))):
            raise ConfigError("[agenda]: `url` must be the http(s) address of an MCP server")
        if bool(command) == bool(url):
            raise ConfigError("[agenda]: give `command` or `url`, one of them: where the agenda's MCP server is")
        subject = _text(a, "subject", "[agenda]", "scheduling")
        if subject not in subjects:
            raise ConfigError(f"[agenda]: `subject` names {subject!r}, and [subjects] has none by that name")
        agenda = AgendaConfig(
            command=tuple(command),
            url=url,
            token_env=str(a.get("token_env", "")),
            subject=subject,
            timeout=_number(a, "timeout", "[agenda]", 30.0, float, 1),
        )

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
    )
