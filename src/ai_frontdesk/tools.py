"""What the agent can do, and the rules each call passes before it does it.

A tool never takes "whose record" as an argument: every call runs for the person who wrote the message,
and that comes from the channel, not from the model. So no wording of a request can reach someone else's
data, because there is no parameter to put it in."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from .config import Config, Field, Subject
from .knowledge import Knowledge
from .store import Contact, Store

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class Turn:
    """One turn's state: who wrote, what it is about, and whether a person has taken it."""

    contact: Contact
    today: date
    subject: Subject | None = None
    # why the turn ended before the agent wrote anything: a person's subject, or the agent asked for someone
    ended: str | None = None
    reason: str = ""
    tools: list[str] = field(default_factory=list)

    def end(self, why: str, reason: str) -> None:
        if self.ended is None:
            self.ended, self.reason = why, reason


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    run: Callable[[Turn, dict], dict]

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "strict": True, "input_schema": self.schema}


def obj(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def problem(schema: dict, value) -> str | None:
    """What is wrong with a tool's input, or None. Strict tool use already promises the shape on the models
    that support it; this is the check that does not depend on the promise."""
    if not isinstance(value, dict):
        return "the input must be an object"
    props = schema.get("properties", {})
    for key in value:
        if key not in props:
            return f"unknown field {key!r}"
    for key in schema.get("required", []):
        if key not in value:
            return f"the field {key!r} is missing"
    for key, v in value.items():
        if not isinstance(v, str):
            return f"the field {key!r} must be text"
        allowed = props[key].get("enum")
        if allowed and v not in allowed:
            return f"{key!r} must be one of: {', '.join(allowed)}"
    return None


class ToolBox:
    def __init__(self, config: Config, store: Store, knowledge: Knowledge | None = None):
        self.config = config
        self.store = store
        self.knowledge = knowledge
        tools = [self._route(), self._search_info(), self._hand_off()]
        if config.registration:
            tools.append(self._save_registration())
        self.tools = {t.name: t for t in tools}

    def definitions(self) -> list[dict]:
        return [t.definition() for t in self.tools.values()]

    def run(self, turn: Turn, calls: list[dict]) -> list[dict]:
        """Run one reply's tool calls and return a result for every one of them, in the order asked.
        `route` runs first whatever its position: it decides whether the others may run at all."""
        results = {}
        for call in sorted(calls, key=lambda c: c["name"] != "route"):
            results[call["id"]] = self._one(turn, call)
        return [results[c["id"]] for c in calls]

    def _one(self, turn: Turn, call: dict) -> dict:
        def result(body: dict | str, error: bool = False) -> dict:
            text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
            return {"type": "tool_result", "tool_use_id": call["id"], "content": text, **({"is_error": True} if error else {})}

        tool = self.tools.get(call["name"])
        if tool is None:
            return result(f"There is no tool named {call['name']!r}.", error=True)
        wrong = problem(tool.schema, call.get("input"))
        if wrong:
            return result(f"Not run: {wrong}.", error=True)
        if turn.ended:
            return result("Not run: a person has taken this conversation.")
        if tool.name != "route" and turn.subject is None:
            return result("Not run: call `route` first, with the subject of the person's latest messages.", error=True)
        turn.tools.append(tool.name)
        try:
            return result(tool.run(turn, call["input"]))
        except Exception as e:  # a tool's bug must not strand the conversation: the model is told, and can hand off
            return result(f"The tool failed ({type(e).__name__}). Do not retry it; hand the conversation off.", error=True)

    # --- the tools

    def _route(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            subject = self.config.subjects[args["subject"]]
            turn.subject = subject
            if subject.mode == "person":
                turn.end("person", f"subject: {subject.name}")
                return {
                    "subject": subject.name,
                    "answered_by": "a person",
                    "note": "The team has been called and the person told so. Nothing more to do in this turn.",
                }
            if subject.mode == "draft":
                return {
                    "subject": subject.name,
                    "answered_by": "you, after the team reads it",
                    "note": "Write the reply as it should be sent.",
                }
            return {"subject": subject.name, "answered_by": "you"}

        return Tool(
            name="route",
            description="Say what the person's latest messages are about. Call it first in every turn, before any other tool and "
            "before writing: the subject decides whether you answer, you draft for the team, or a person answers.",
            schema=obj({"subject": {"type": "string", "enum": list(self.config.subjects)}}, ["subject"]),
            run=run,
        )

    def _search_info(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            passages = self.knowledge.search(args["query"], self.config.passages) if self.knowledge else []
            if not passages:
                return {
                    "passages": [],
                    "note": "Nothing found. Do not answer from memory: say you do not have this information and offer to pass the question to the team.",
                }
            return {"passages": [{"ref": p.ref, "title": p.title, "text": p.text} for p in passages]}

        return Tool(
            name="search_info",
            description="Search what the business has written down: hours, address, services, payment, how to prepare for a visit, "
            "its rules. The only source for facts about the business besides your instructions. Search in the words such a "
            "document would use, and again with other words if the first search comes back thin.",
            schema=obj({"query": {"type": "string", "description": "What to look for, in a few words."}}, ["query"]),
            run=run,
        )

    def _hand_off(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            turn.end("handoff", args["reason"].strip()[:500] or "the agent asked for a person")
            return {"answered_by": "a person", "note": "The team has been called and the person told so. Nothing more to do in this turn."}

        return Tool(
            name="hand_off",
            description="Bring in a person from the team: when the person asks for one, when you cannot help with what they need, "
            "or when the information they want is not written down. The team sees your reason, so say what the person needs.",
            schema=obj(
                {"reason": {"type": "string", "description": "What the person needs, in one or two sentences, for the team."}}, ["reason"]
            ),
            run=run,
        )

    def _save_registration(self) -> Tool:
        fields = {f.name: f for f in self.config.registration}

        def run(turn: Turn, args: dict) -> dict:
            saved, rejected = {}, {}
            for name, raw in args.items():
                value, wrong = clean(fields[name], raw, turn.today)
                if wrong:
                    rejected[name] = wrong
                else:
                    saved[name] = value
            record = self.store.save_registration(turn.contact.id, saved) if saved else turn.contact.registration
            turn.contact.registration = record
            return {"saved": saved, "rejected": rejected, "still_missing": missing(self.config.registration, record)}

        hints = {"date": " A date, as YYYY-MM-DD.", "phone": " A phone number, with the area code.", "email": " An email address."}
        return Tool(
            name="save_registration",
            description="Save details the person gave about themselves, as you learn them: send only the fields you have just "
            "learned. The result says what was saved, what was refused and why, and what is still missing.",
            schema=obj({f.name: {"type": "string", "description": f.label + "." + hints.get(f.kind, "")} for f in fields.values()}, []),
            run=run,
        )


def missing(fields: tuple[Field, ...], record: dict) -> list[str]:
    return [f.name for f in fields if f.required and not record.get(f.name)]


def clean(f: Field, raw: str, today: date) -> tuple[str, str | None]:
    """A registration value as it is kept, or why it is refused."""
    value = " ".join(raw.split())
    if not value:
        return "", "empty"
    if len(value) > 200:
        return "", "too long"
    if f.kind == "date":
        try:
            day = date.fromisoformat(value)
        except ValueError:
            return "", "not a date in the form YYYY-MM-DD; if the person's date is ambiguous, ask them"
        if not date(1900, 1, 1) <= day <= today:
            return "", "a date in the future, or before 1900"
        return day.isoformat(), None
    if f.kind == "phone":
        digits = re.sub(r"\D", "", value)
        if not 8 <= len(digits) <= 15:
            return "", "not a phone number (8 to 15 digits)"
        return ("+" if value.startswith("+") else "") + digits, None
    if f.kind == "email":
        if not EMAIL.match(value):
            return "", "not an email address"
        return value.lower(), None
    return value, None
