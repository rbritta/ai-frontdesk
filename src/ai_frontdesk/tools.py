"""What the agent can do, and the rules each call passes before it does it.

A tool never takes "whose record" as an argument: every call runs for the person who wrote the message,
and that comes from the channel, not from the model. So no wording of a request can reach someone else's
data, because there is no parameter to put it in."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Callable

from opentelemetry import trace

from . import guards
from .agenda import MISSED, Agenda, AgendaError, Appointment, Person, Slot
from .config import WEEKDAYS, Config, Field, Subject
from .files import takes
from .knowledge import Knowledge
from .mcp import McpError
from .numerals import whole
from .store import Contact, Store

log = logging.getLogger(__name__)

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# what else a weekday is called, from Monday, in the languages a month is read in (guards.MONTHS)
WEEKDAYS_TOO = (
    ("segunda-feira", "lunes"),  # pt-BR
    ("terca-feira", "martes"),  # pt-BR
    ("quarta-feira", "miercoles"),  # pt-BR
    ("quinta-feira", "jueves"),  # pt-BR
    ("sexta-feira", "viernes"),  # pt-BR
    ("sabado",),  # pt-BR
    ("domingo",),  # pt-BR
)
# four of those names start with a word that is also a place in a row, and before what it counts it is no
# day: the second visit is no Monday. As the text is read here, without accents
NTH = r"(?:segunda|quarta|quinta|sexta)"  # pt-BR
# "via" is what a copy is called ("segunda via da receita"), and before these it is how a visit is held  # pt-BR
BY = r"(?:video|telefone|fone|whats|zap|zoom|teams|meet|google|skype|chamada|ligacao|internet|online|remot)"  # pt-BR
NTH_OF = rf"(?:consulta|sessao|sesion|visita|vez|parcela|dose|opiniao|via(?!\s+{BY})|cita)"  # pt-BR
COUNTS = re.compile(rf"{NTH}\s+(?={NTH_OF}(?!\w))")
# where a sentence ends: not after a.m. or p.m., which end a time
SENTENCE = re.compile(r"(?<![ap]\.m\.)(?<=[.?!])\s+|\n+", re.I)
# a title written short, whose stop ends no sentence: "with Dr. Quinn"
TITLE = re.compile(r"(?<!\w)(?:dra?s?|sra?s?|mrs?|ms|profa?s?)\.$", re.I)
# an hour said with no word that places it, as a chat writes it: "terça 16h", "16hs", "4 o'clock"  # pt-BR
SAID_HOUR = re.compile(rf"(?<![\w:.,])(\d{{1,2}})({guards.SAYS_HOUR})", re.I)
# hours counted, and the words right before them that make them how long and no time of the day: "it takes
# 2h", "dura cerca de 1h30"  # pt-BR
COUNTED = re.compile(r"\d{1,2}\s?h", re.I)
ROUNDED = r"(?:(?:about|around|cerca\s+de|umas|unas)\s+)?"  # pt-BR
LASTS = re.compile(rf"(?<!\w)(?:takes|lasts|dura[mr]?|leva[mr]?|demora[mr]?|tarda[nr]?)\s+{ROUNDED}$", re.I)  # pt-BR
# the words that place an hour as the end of what is asked about: "so you are done by 5", "until 17:00"
ENDS = re.compile(r"(?<!\w)(?:by|until|till|til|to|até|ate|hasta)\s+(?:(?:as|às|las)\s+)?", re.I)  # pt-BR
# more characters than an hour is written in, with what may come after it: "half past four in the afternoon"
AN_HOUR = 60
# the word that makes what follows it another thing on offer: "or can you come by 5?". The Spanish one is also the
# article of Portuguese ("com o Dr. Lund"), so it is one only in a text with a mark or a word of Spanish that  # pt-BR
# Portuguese does not have: an offer in Spanish says its hour after "las", or its day after "el"
# (a capital before another names a place: "Las Palmas", "El Salvador", "Dr. Muñoz")
SPANISH = re.compile(
    r"[¿¡]|(?<!\w)(?!(?<=[\w,][^\S\r\n])(?-i:(?:Las|Los|El)\s+(?!(?:Dra?|Dras|Dres|Sra?|Sras|Sres)\b)[A-Z\u00c0-\u00dd]))"
    r"(?:las|los|el|le|hasta|lunes|martes|mi[eé]rcoles|jueves|viernes|ma[nñ]ana|puedo|podemos|tengo|tenemos|prefieres?|quieres?|hay|mejor|(?-i:[a-zà-ÿ])\w*ñ\w*)(?!\w)",  # pt-BR
    re.I,
)
# in any text, an "o" right before another hour, or before the words that offer one, is that "or"
OFFERS = r"[ou](?=\s+(?:(?:a\s+)?(?:las\s+)?\d{1,2}[:h]|si\s+no(?!\w)|bien(?!\w)|mejor(?!\w)|prefier|quier))"
OR = re.compile(rf"(?<!\w)(?:or|ou|{OFFERS})(?!\w)", re.I)  # pt-BR
OR_ES = re.compile(r"(?<!\w)(?:or|ou|[ou](?!['’]))(?!\w)", re.I)  # pt-BR
# what may open a sentence before its first word
OPENS = re.compile(r"[\s¿¡\"'“(-]*")
# a day said by its place: the day of the turn, and the one after
TODAY = ("today", "hoje", "hoy")  # pt-BR
TOMORROW = ("tomorrow", "amanha", "manana")  # pt-BR
# what the team reads when the agent's reading of the person's mood called it, or left it a note
UPSET = "the person seems upset"
UNREACHED = "The agenda did not answer. Do not try again now: hand the conversation off, saying what the person wanted."
# what the model is told when the agenda did not answer a change, and reading it back did not settle whether it was made
UNKNOWN = (
    "The agenda did not answer, and whether it {action} is not known. Tell the person nothing about it either way: hand the "
    "conversation off, saying exactly that, so that the team checks the agenda before anyone books again."
)


STRICTNESS = {"autonomous": 0, "draft": 1, "person": 2}


# what a search that found nothing says: the documents may have it in other words ("where we are", for an address)
NOTHING_YET = (
    "Nothing found in these words. Do not answer from memory: search once more, in other words, the ones the document "
    "would use, and in the language it is written in."
)
NOTHING = "Nothing found. Do not answer from memory: say you do not have this information and offer to pass the question to the team."


@dataclass
class Turn:
    """One turn's state: who wrote, what it is about, and whether a person has taken it."""

    contact: Contact
    today: date
    subject: Subject | None = None
    # why the turn ended before the agent wrote anything: a person's subject, the person is upset and the team
    # takes those, or the agent asked for someone
    ended: str | None = None
    reason: str = ""
    tools: list[str] = field(default_factory=list)
    # the conversation the turn belongs to, and the last message on the channel before the turn's own:
    # what the person agreed to has to have been proposed before that
    conversation: int = 0
    before: int = 0
    # what the agent left for the team to read, without calling anyone
    noted: list[str] = field(default_factory=list)
    # the business's wall clock when the turn started: how close an appointment is, is counted from it
    now: datetime | None = None
    # the strictest mode of the subjects routed to in this turn: a second `route` can make a turn stricter,
    # never looser, so a subject in `draft` cannot be answered directly by routing again to one that is not
    mode: str = "autonomous"
    # a search of this turn found nothing, and the model was told so in an earlier step: `run` keeps the two apart
    empty: bool = False
    retried: bool = False

    def end(self, why: str, reason: str) -> None:
        if self.ended is None:
            self.ended, self.reason = why, reason

    def harden(self, mode: str) -> str:
        """The turn's mode once a subject in `mode` is routed to."""
        if STRICTNESS[mode] > STRICTNESS[self.mode]:
            self.mode = mode
        return self.mode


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
    def __init__(self, config: Config, store: Store, knowledge: Knowledge | None = None, agenda: Agenda | None = None, tracer=None):
        self.tracer = tracer or trace.get_tracer("ai_frontdesk")
        self.config = config
        self.store = store
        self.knowledge = knowledge
        self.agenda = agenda
        # the subject in which the agenda is worked with: its tools refuse to run in any other
        self.agenda_subject = config.agenda.subject if config.agenda else "scheduling"
        # by name, asked once: they are part of the tools' definitions, which a conversation never sees change
        self.services = {s.name: s for s in agenda.services()} if agenda is not None else {}
        tools = [self._route(), self._search_info(), self._hand_off(), self._tell_team()]
        if config.registration:
            tools.append(self._save_registration())
        if config.documents and config.documents.kinds:
            self.documents = {k.name: k for k in config.documents.kinds}
            tools += [self._request_document(), self._file_document()]
        if agenda is not None:
            tools += [self._find_times(), self._my_appointments(), self._book(), self._move(), self._cancel(), self._confirm()]
            if config.outreach:
                tools.append(self._message_preference())
        self.tools = {t.name: t for t in tools}

    def definitions(self) -> list[dict]:
        return [t.definition() for t in self.tools.values()]

    def run(self, turn: Turn, calls: list[dict]) -> list[dict]:
        """Run one reply's tool calls and return a result for every one of them, in the order asked.
        `route` runs first whatever its position: it decides whether the others may run at all."""
        turn.retried = turn.empty
        results = {}
        for call in sorted(calls, key=lambda c: c["name"] != "route"):
            results[call["id"]] = self._one(turn, call)
        return [results[c["id"]] for c in calls]

    def _one(self, turn: Turn, call: dict) -> dict:
        """One call, in a span of its own: its name and whether it failed, never its input or its result."""
        attributes = {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": str(call["name"]),
            "gen_ai.tool.call.id": str(call["id"]),
        }
        with self.tracer.start_as_current_span(f"execute_tool {call['name']}", attributes=attributes) as span:
            result = self._call(turn, call)
            if result.get("is_error"):
                span.set_status(trace.StatusCode.ERROR)
            return result

    def _call(self, turn: Turn, call: dict) -> dict:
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
        except AgendaError as e:
            return result({"status": "refused by the agenda", "why": str(e)})
        except McpError:
            return result(UNREACHED, error=True)
        except Exception as e:  # a tool's bug must not strand the conversation: the model is told, and can hand off
            # and whoever runs the desk sees why. An agenda server's answer in another shape does not end here:
            # it is an agenda that did not answer (agenda.Unreadable), logged where it is read
            log.exception("the tool %s failed", tool.name)
            return result(f"The tool failed ({type(e).__name__}). Do not retry it; hand the conversation off.", error=True)

    # --- the tools

    def _route(self) -> Tool:
        # what the team decided for someone the agent reads as upset: the reading is the model's, the rule is not
        rule = self.config.team.upset
        called = {"answered_by": "a person", "note": "The team has been called and the person told so. Nothing more to do in this turn."}

        def run(turn: Turn, args: dict) -> dict:
            subject = self.config.subjects[args["subject"]]
            turn.subject = subject
            mode = turn.harden(subject.mode)
            upset = rule != "off" and args.get("mood") == "upset"
            if mode == "person":
                turn.end("person", f"subject: {subject.name}" + (f"; {UPSET}" if upset else ""))
                return {"subject": subject.name, **called}
            if upset and rule == "person":
                turn.end("upset", UPSET)
                return {"subject": subject.name, **called}
            draft = mode == "draft"
            notes = ["Write the reply as it should be sent."] if draft else []
            if upset:
                turn.noted.append(UPSET[0].upper() + UPSET[1:] + ".")
                notes.append("The team was told that the person seems upset.")
            answered = {"subject": subject.name, "answered_by": "you, after the team reads it" if draft else "you"}
            return {**answered, "note": " ".join(notes)} if notes else answered

        properties = {"subject": {"type": "string", "enum": list(self.config.subjects)}}
        description = (
            "Say what the person's latest messages are about. Call it first in every turn, before any other tool and "
            "before writing: the subject decides whether you answer, you draft for the team, or a person answers."
        )
        if rule != "off":
            properties["mood"] = {
                "type": "string",
                "enum": ["calm", "upset"],
                "description": "`upset` when the person is angry or losing patience, with the business or with you; `calm` otherwise.",
            }
            description += " Say also how the person is (`mood`): the team decided what happens when someone is upset."
        return Tool(name="route", description=description, schema=obj(properties, ["subject"]), run=run)

    def _search_info(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            passages = self.knowledge.search(args["query"], self.config.passages) if self.knowledge else []
            if not passages:
                # two searches of one step that find nothing are both told to try other words, and the next step's to give up
                turn.empty = True
                again = self.knowledge is not None and not turn.retried
                return {"passages": [], "note": NOTHING_YET if again else NOTHING}
            return {"passages": [{"ref": p.ref, "title": p.title, "text": p.text} for p in passages]}

        return Tool(
            name="search_info",
            description="Search what the business has written down: hours, address, services, payment, how to prepare for a visit, "
            "its rules. The only source for facts about the business besides your instructions. Search in the words such a "
            "document would use, in the language it is written in, and again with other words if the first search comes back thin.",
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

    def _tell_team(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            note = " ".join(args["note"].split())[:500]
            if not note:
                return {"status": "not done", "why": "Say what the team should know."}
            if note not in turn.noted:
                turn.noted.append(note)
            return {
                "status": "told",
                "note": "The team will read it. Nobody answers the person because of it: carry on with the conversation.",
            }

        return Tool(
            name="tell_team",
            description="Leave the team a note about something they should know and that needs no answer from them: the person will "
            "be late, they will bring someone, something bothered them. It calls nobody; when the person needs someone, use `hand_off`.",
            schema=obj({"note": {"type": "string", "description": "What the team should know, in one or two sentences."}}, ["note"]),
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

    # --- documents

    def _waiting(self, turn: Turn) -> list[str]:
        return [self.documents[kind].label for kind in self.store.waiting(turn.contact.id) if kind in self.documents]

    def _request_document(self) -> Tool:
        accepted = takes(self.config.documents) if self.config.documents else ""

        def run(turn: Turn, args: dict) -> dict:
            self.store.request_document(turn.contact.id, args["document"])
            return {
                "status": "recorded",
                "waiting_for": self._waiting(turn),
                "next": f"Ask the person to send it here. The business takes {accepted}.",
            }

        return Tool(
            name="request_document",
            description="Record that the business is waiting for a document from the person, before you ask them for it.",
            schema=obj({"document": {"type": "string", "enum": list(self.documents)}}, ["document"]),
            run=run,
        )

    def _file_document(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            number = whole(re.sub(r"\D", "", args["file"]))
            # only a file this person sent: the number of someone else's file names nothing here, and neither
            # do digits past any number the store counts to
            if number is None or not self.store.label_file(turn.contact.id, number, args["document"]):
                return {"status": "not done", "why": "The person has sent no file with that number."}
            return {
                "status": "filed",
                "file": number,
                "document": self.documents[args["document"]].label,
                "still_waiting_for": self._waiting(turn),
            }

        return Tool(
            name="file_document",
            description="Record which of the business's documents a file the person sent is. You say what it is from what the person "
            "told you, never from the file: you cannot open it.",
            schema=obj(
                {
                    "file": {"type": "string", "description": "The file's number, as the system gave it."},
                    "document": {"type": "string", "enum": list(self.documents)},
                },
                ["file", "document"],
            ),
            run=run,
        )

    # --- the agenda

    def _person(self, turn: Turn, booking: bool = False) -> Person:
        """Who is writing, for the agenda. The fields of the record the business wants in it go with a
        booking only: they are personal data, and no other call needs them."""
        record = turn.contact.registration
        name = self.config.name_of(record) or turn.contact.name
        return Person(turn.contact.channel, turn.contact.address, name, self.config.for_agenda(record) if booking else {})

    def _not_here(self, turn: Turn, writing: bool = False) -> dict | None:
        """Why an agenda tool does not run in this turn, or None."""
        if turn.subject is None or turn.subject.name != self.agenda_subject:
            return {"status": "not done", "why": f"Appointments belong to the `{self.agenda_subject}` subject: call `route` with it first."}
        if writing and turn.mode != "autonomous":
            return {
                "status": "not done",
                "why": "In this subject the team does the booking. Write the reply with what the person wants (the service, the day, the time); "
                "the team reads it, books, and answers.",
            }
        return None

    @property
    def _agenda(self) -> Agenda:
        """The agenda, for the tools that are offered only when there is one."""
        if self.agenda is None:
            raise AgendaError("there is no agenda")
        return self.agenda

    def _own(self, turn: Turn, appointment: str) -> Appointment | None:
        """The appointment, if it is one of the writer's own."""
        wanted = appointment.strip().upper()
        return next((a for a in self._agenda.appointments(self._person(turn)) if a.id.upper() == wanted), None)

    def _remember(self, turn: Turn, appointment: Appointment, action: str, was: Appointment | None = None) -> Appointment:
        """Keep an appointment as the desk itself just left it: when the agenda is next read for what the
        team changed, this change is not news. And record the change as the person's own, with how long
        before the appointment it was made (before where it was, for one that moved)."""
        person = self._person(turn)
        self.store.see(person.channel, person.address, person.name, appointment)
        ahead = round(((was or appointment).starts - turn.now).total_seconds() / 3600, 1) if turn.now else None
        self.store.record_change(turn.contact.id, appointment.id, action, ahead)
        return appointment

    def _team_books(self, turn: Turn) -> dict | None:
        """Why the agent does not book for this person, or None: the team books for someone who missed too many."""
        rule = self.config.agenda
        if rule is None or not rule.missed_limit:
            return None
        since = (turn.today - timedelta(days=rule.history_days)).isoformat()
        try:
            missed = sum(1 for a in self._agenda.appointments(self._person(turn), since=since) if a.status == MISSED)
        except AgendaError as e:
            return {"status": "refused by the agenda", "why": str(e)}
        if missed < rule.missed_limit:
            return None
        return {
            "status": "not done",
            "why": "The team books this person's appointments itself. Hand off, saying what they want: the service, the day, the time.",
        }

    def _too_close(self, turn: Turn, current: Appointment) -> dict | None:
        """Why the agent does not change this appointment, or None: close to its time, a change is the team's."""
        hours = self.config.agenda.notice_hours if self.config.agenda else 0
        if not hours or turn.now is None or current.starts - turn.now >= timedelta(hours=hours):
            return None
        return {
            "status": "not done",
            "why": f"This appointment starts in less than {hours:g} hours, and a change that close is the team's to make. "
            "Hand off, saying what the person wants.",
        }

    def _message_preference(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            self.store.set_opted_out(turn.contact.id, args["messages"] == "off")
            return {"status": "recorded", "messages": args["messages"]}

        return Tool(
            name="message_preference",
            description="Record whether the person wants the messages the business starts on its own (reminders, notices of a change, "
            "follow-ups). Call it when they ask to stop receiving them, or to receive them again. What they write is answered either way.",
            schema=obj({"messages": {"type": "string", "enum": ["on", "off"]}}, ["messages"]),
            run=run,
        )

    def _with_yes(
        self,
        turn: Turn,
        action: str,
        args: dict,
        summary: str,
        do: Callable[[], Appointment],
        done: str,
        was: Appointment | None = None,
        when: tuple[str, str] = ("", ""),
        takes: int = 0,
    ) -> dict:
        """Change the agenda only on the second ask: the first records what is proposed, and the same call in
        a later turn carries it out, if a message sent to the person after the proposal named its day and its
        time (`when`; `takes` is how many minutes the visit is) and the person has written since. Whether what
        they wrote was a yes is the model's to read; that they were asked, and asked about this, is not."""
        waiting = self.store.proposal(turn.contact.id, turn.conversation)
        if waiting and (waiting["action"], waiting["args"]) == (action, args) and waiting["message_id"] <= turn.before:
            if not self._asked(turn, waiting["message_id"], *when, was, takes):
                self.store.propose(turn.contact.id, turn.conversation, action, args)
                return {
                    "status": "waiting for the person's yes",
                    "to_confirm": summary,
                    "next": "Nothing changed: no message to the person since you proposed this named its day and its time. Ask them to "
                    "confirm exactly this, with the day and the time, and call this tool again only after they agree.",
                }
            self.store.close_proposal(waiting["id"])
            try:
                return {"status": done, "appointment": _shown(self._remember(turn, do(), done, was))}
            except AgendaError as e:
                return {"status": "refused by the agenda", "why": str(e)}
            except McpError:
                # no answer is not "not done": the agenda may have made the change and lost the reply. Read it back
                return self._settle(turn, action, args, done, was, when)
        self.store.propose(turn.contact.id, turn.conversation, action, args)
        return {
            "status": "waiting for the person's yes",
            "to_confirm": summary,
            "next": "Nothing changed yet. Ask the person to confirm exactly this. Call this tool again with the same values only after "
            "they agree; if they want something else, propose that instead.",
        }

    def _settle(self, turn: Turn, action: str, args: dict, done: str, was: Appointment | None, when: tuple[str, str]) -> dict:
        """After a change the agenda did not answer: whether it was made, from the person's appointments read again."""
        day, at = when
        try:
            found = self._agenda.appointments(self._person(turn), since=turn.today.isoformat())
        except (AgendaError, McpError):
            found = None
        if found is not None:
            if action == "cancel" and was is not None:
                landed = None if any(a.id == was.id for a in found) else replace(was, status="cancelled")
            else:
                moved = was.id if was is not None else None
                landed = next(
                    (
                        a
                        for a in found
                        if (a.date, a.time, a.professional) == (day, at, args["professional"])
                        and (a.id == moved if action == "move" else a.service == args["service"])
                    ),
                    None,
                )
            if landed is not None:
                return {"status": done, "appointment": _shown(self._remember(turn, landed, done, was))}
            return {
                "status": "not done",
                "why": "The agenda did not answer, and read again it shows nothing changed. Tell the person, and hand off.",
            }
        turn.noted.append(f"The agenda did not answer a request to {action}, and whether it was made is not known: check the agenda.")
        return {
            "status": "not known",
            "why": UNKNOWN.format(action={"book": "was booked", "move": "was moved", "cancel": "was cancelled"}[action]),
        }

    def _asked(self, turn: Turn, after: int, day: str, at: str, was: Appointment | None = None, takes: int = 0) -> bool:
        """Whether a message sent to the person after message `after`, and before their latest, asked about
        this day and this time (see `_names`). Only the agent's and the team's: a reminder names the day and
        the time too, and a yes to it is a yes to coming, not to what the agent proposed."""
        sent = [
            m["text"]
            for m in self.store.messages(turn.contact.id, since_id=after)
            if m["id"] <= turn.before and m["direction"] in ("out", "team") and m["origin"] != "outreach"
        ]
        also = (was.date, was.time) if was else None
        return any(_names(text, day, at, turn.today, self._weekdays(), also, takes) for text in sent)

    def _weekdays(self) -> tuple[tuple[str, ...], ...]:
        """Each weekday's names, from Monday: in English, Portuguese and Spanish, whatever the configuration
        has (a desk that starts no message has no `[outreach]` to name them in); as the business writes them
        there; and the first word of a name of two joined by a hyphen, which is how a chat writes it."""
        own = self.config.outreach.weekdays if self.config.outreach else WEEKDAYS
        names = []
        for english, too, theirs in zip(WEEKDAYS, WEEKDAYS_TOO, own):
            folded = (guards.fold(english), *too, guards.fold(theirs))
            names.append(tuple(dict.fromkeys((*folded, *(re.split(r"[-\s]+", name)[0] for name in folded)))))
        return tuple(names)

    def _find_times(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            stop = self._not_here(turn)
            if stop:
                return stop
            service = self.services[args["service"]]
            try:
                first, last = date.fromisoformat(args["from_date"]), date.fromisoformat(args.get("to_date") or args["from_date"])
            except ValueError:
                return {"status": "not done", "why": "The dates must be in the form YYYY-MM-DD."}
            if last < first or (last - first).days > 31:
                return {"status": "not done", "why": "`to_date` must be on or after `from_date`, and at most 31 days later."}
            try:
                asked = service.name, first.isoformat(), last.isoformat(), args.get("professional") or None
                slots = self._agenda.slots(*asked, args.get("after_time") or None)
                # nothing from an hour on: whether the days have anything before it, or no time at all, as on a
                # day the business is closed. Not told, a model offers to look earlier on a Sunday
                earlier = bool(args.get("after_time")) and not slots and bool(self._agenda.slots(*asked, None))
            except AgendaError as e:
                return {"status": "refused by the agenda", "why": str(e)}
            self.store.offer(turn.conversation, service.name, [(s.date, s.time, s.professional) for s in slots])
            found = {"service": service.name, "minutes": service.minutes, "times": [_slot(s) for s in slots]}
            if earlier:
                found["note"] = f"No free time from {args['after_time']} on, but there is earlier: look again without `after_time`."
            elif not slots and args.get("after_time"):
                found["note"] = "No free time in that range at any hour of the day. Try other days, or another professional."
            elif not slots:
                found["note"] = "No free time in that range. Try other days, or another professional."
            return found

        return Tool(
            name="find_times",
            description="Free times in the agenda for a service, earliest first, a dozen at most. The only source of times you may offer: "
            "look again for another day or another part of the day rather than guess.",
            schema=obj(
                {
                    "service": {"type": "string", "enum": list(self.services)},
                    "from_date": {"type": "string", "description": "The first day to look at, as YYYY-MM-DD."},
                    "to_date": {"type": "string", "description": "The last day to look at, as YYYY-MM-DD. Leave out for one day."},
                    "after_time": {
                        "type": "string",
                        "description": "Leave out the times of each day before this one, as HH:MM: 13:00 asks for afternoons.",
                    },
                    "professional": {"type": "string", "description": "Only this professional, by the name the agenda uses."},
                },
                ["service", "from_date"],
            ),
            run=run,
        )

    def _my_appointments(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            return self._not_here(turn) or {"appointments": [_shown(a) for a in self._agenda.appointments(self._person(turn))]}

        return Tool(
            name="my_appointments",
            description="The appointments of the person who is writing, from today on. Their ids are what the other appointment tools take.",
            schema=obj({}, []),
            run=run,
        )

    def _book(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            stop = self._not_here(turn, writing=True)
            if stop:
                return stop
            gaps = missing(self.config.registration, turn.contact.registration)
            if gaps:
                return {
                    "status": "not done",
                    "why": f"The person's registration is not complete (missing: {', '.join(gaps)}). Collect it with `save_registration` first.",
                }
            stop = self._team_books(turn)
            if stop:
                return stop
            service, day, at, who = args["service"], args["date"], args["time"], args["professional"]
            if not self.store.offered(turn.conversation, service, day, at, who):
                return {
                    "status": "not done",
                    "why": "That time did not come from `find_times` in this conversation. Look up the free times first, and offer one of them.",
                }
            summary = f"{service} with {who} on {_weekday(day)}, {day}, at {at}"
            return self._with_yes(
                turn,
                "book",
                args,
                summary,
                lambda: self._agenda.book(self._person(turn, booking=True), service, day, at, who),
                "booked",
                when=(day, at),
                takes=self.services[service].minutes,
            )

        return Tool(
            name="book_appointment",
            description="Book a time `find_times` returned, for the person who is writing. It takes two calls: the first records the proposal "
            "and tells you what to ask the person; the same call, after they agree, books.",
            schema=obj(
                {
                    "service": {"type": "string", "enum": list(self.services)},
                    "date": {"type": "string", "description": "YYYY-MM-DD, as `find_times` returned it."},
                    "time": {"type": "string", "description": "HH:MM, as `find_times` returned it."},
                    "professional": {"type": "string", "description": "As `find_times` returned it."},
                },
                ["service", "date", "time", "professional"],
            ),
            run=run,
        )

    def _move(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            stop = self._not_here(turn, writing=True)
            if stop:
                return stop
            current = self._own(turn, args["appointment"])
            if current is None:
                return {
                    "status": "not done",
                    "why": "The person has no appointment with that id. `my_appointments` lists the ones they have.",
                }
            stop = self._too_close(turn, current)
            if stop:
                return stop
            day, at, who = args["date"], args["time"], args["professional"]
            if not self.store.offered(turn.conversation, current.service, day, at, who):
                return {
                    "status": "not done",
                    "why": f"That time did not come from `find_times` for {current.service} in this conversation. Look up the free times first.",
                }
            summary = f"move the {current.service} of {current.weekday}, {current.date}, at {current.time} to {_weekday(day)}, {day}, at {at}, with {who}"
            return self._with_yes(
                turn,
                "move",
                args,
                summary,
                lambda: self._agenda.move(self._person(turn), current.id, day, at, who),
                "moved",
                current,
                when=(day, at),
                takes=current.minutes,
            )

        return Tool(
            name="move_appointment",
            description="Move one of the person's own appointments to a time `find_times` returned. Two calls, like booking: the first proposes, "
            "the same call after the person agrees moves it.",
            schema=obj(
                {
                    "appointment": {"type": "string", "description": "The id, from `my_appointments`."},
                    "date": {"type": "string", "description": "YYYY-MM-DD, as `find_times` returned it."},
                    "time": {"type": "string", "description": "HH:MM, as `find_times` returned it."},
                    "professional": {"type": "string", "description": "As `find_times` returned it."},
                },
                ["appointment", "date", "time", "professional"],
            ),
            run=run,
        )

    def _cancel(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            stop = self._not_here(turn, writing=True)
            if stop:
                return stop
            current = self._own(turn, args["appointment"])
            if current is None:
                return {
                    "status": "not done",
                    "why": "The person has no appointment with that id. `my_appointments` lists the ones they have.",
                }
            stop = self._too_close(turn, current)
            if stop:
                return stop
            summary = f"cancel the {current.service} with {current.professional} on {current.weekday}, {current.date}, at {current.time}"
            return self._with_yes(
                turn,
                "cancel",
                args,
                summary,
                lambda: self._agenda.cancel(self._person(turn), current.id),
                "cancelled",
                current,
                when=(current.date, current.time),
                takes=current.minutes,
            )

        return Tool(
            name="cancel_appointment",
            description="Cancel one of the person's own appointments. Two calls, like booking: the first proposes, the same call after the "
            "person agrees cancels.",
            schema=obj({"appointment": {"type": "string", "description": "The id, from `my_appointments`."}}, ["appointment"]),
            run=run,
        )

    def _confirm(self) -> Tool:
        def run(turn: Turn, args: dict) -> dict:
            stop = self._not_here(turn)
            if stop:
                return stop
            current = self._own(turn, args["appointment"])
            if current is None:
                return {
                    "status": "not done",
                    "why": "The person has no appointment with that id. `my_appointments` lists the ones they have.",
                }
            try:
                return {
                    "status": "confirmed",
                    "appointment": _shown(self._remember(turn, self._agenda.confirm(self._person(turn), current.id), "confirmed")),
                }
            except AgendaError as e:
                return {"status": "refused by the agenda", "why": str(e)}

        return Tool(
            name="confirm_appointment",
            description="Record that the person said they are coming to one of their appointments.",
            schema=obj({"appointment": {"type": "string", "description": "The id, from `my_appointments`."}}, ["appointment"]),
            run=run,
        )


def _names(
    text: str, day: str, at: str, today: date, weekdays: tuple[tuple[str, ...], ...], also: tuple[str, str] | None = None, takes: int = 0
) -> bool:
    """Whether a sentence of a message names this day (YYYY-MM-DD) and this time (HH:MM), however it writes
    them: the day as a date, by its weekday, by its month and number, or as today or tomorrow. And names these
    alone: another time, date or weekday in the same sentence ("Monday at 16:00 or Tuesday at 16:30?") makes
    it no ask about one of them, unless it is `also`'s, the appointment a move starts from, or the hour the
    sentence says a visit of `takes` minutes ends at ("so you are done by 5")."""
    return any(_sentence_names(s, day, at, today, weekdays, also, takes) for s in _sentences(text))


def _or(text: str) -> re.Pattern[str]:
    """The words that offer one thing more in the language a text is in."""
    return OR_ES if SPANISH.search(text) else OR


def _sentences(text: str) -> list[str]:
    """A message cut where its sentences end: at the end of a line, or at a stop before a space. Not at the
    stop of a title ("at 16:00 with Dr. Quinn, or at 17:00 with Dr. Lund?"), and not where a small letter
    or an "or" follows ("at 16:00? or 17:00?", "at 16:00? Or would 17:00 be better?"): there the same thing is
    still being said, and it is read as one."""
    cut, start, offers = [], 0, _or(text)
    for end in SENTENCE.finditer(text):
        if TITLE.search(text, start, end.start()) or text[end.end() : end.end() + 1].islower():
            continue
        opened = OPENS.match(text, end.end())
        if offers.match(text, opened.end() if opened else end.end()):
            continue
        cut.append(text[start : end.start()])
        start = end.end()
    return [*cut, text[start:]]


def _sentence_names(
    text: str, day: str, at: str, today: date, weekdays: tuple[tuple[str, ...], ...], also: tuple[str, str] | None, takes: int
) -> bool:
    try:
        when = date.fromisoformat(day)
        other = date.fromisoformat(also[0]) if also else None
        hour, minute = at.split(":")
        start = guards.minutes(hour, minute, None)
        times = {start}
        if also:
            other_hour, other_minute = also[1].split(":")
            times.add(guards.minutes(other_hour, other_minute, None))
    except ValueError:
        return False
    stated = _stated(text)
    dates = {guards.day_key(str(d.month), str(d.day)) for d in (when, other) if d}
    allowed = times | _ends(text, start, takes)
    for kind, values, _ in stated:
        if (kind == "time" and not allowed & set(values)) or (kind == "date" and not dates & set(values)):
            return False
    if not any(kind == "time" and start in values for kind, values, _ in stated):
        return False
    folded = COUNTS.sub("", guards.fold(text))

    def says(*words: str) -> bool:
        return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", folded) for w in words)

    days = {when.weekday(), *([other.weekday()] if other else [])}
    if any(says(*names) for i, names in enumerate(weekdays) if i not in days):
        return False
    if any(kind == "date" and guards.day_key(str(when.month), str(when.day)) in values for kind, values, _ in stated):
        return True
    if says(*weekdays[when.weekday()]):
        return True
    # the guard's table, which is the one a month is read by: without their accents, as the text is here
    months = "|".join(dict.fromkeys(guards.fold(name) for name in guards.MONTHS[when.month - 1]))
    if re.search(rf"(?<!\w)(?:(?:{months})\.?\s+{when.day}(?!\d)|{when.day}(?:st|nd|rd|th|º)?\s+(?:of\s+|de\s+)?(?:{months}))", folded):
        return True
    return (when == today and says(*TODAY)) or (when == today + timedelta(days=1) and says(*TOMORROW))


def _stated(text: str) -> list[tuple[str, tuple[str, ...], str]]:
    """What a sentence states, as the guard reads it (guards.readings), and the hours a chat writes with no
    word before them: "16h" as written, and "4 o'clock" as either half of the day. Not the hours that say
    how long something takes ("it takes 2h"): they are no time of the day."""
    read = []
    for reading in guards.readings(text):
        kind, _, written = reading
        if kind == "time":
            at = text.find(written)
            # each stretch is read once: an hour after the word that places it stays as the guard read it,
            # of either half of the day
            text = text.replace(written, " " * len(written), 1)
            if _how_long(text, at, written):
                continue
        read.append(reading)
    for m in SAID_HOUR.finditer(text):
        on_the_clock = guards.minutes(m.group(1), None, None)
        hours = guards.hour_of(m.group(1)) if "clock" in m.group(2).lower() else (on_the_clock,) if on_the_clock else None
        if hours and not _how_long(text, m.start(), m.group(0)):
            read.append(("time", hours, m.group(0)))
    return read


def _how_long(text: str, at: int, written: str) -> bool:
    """Whether what a sentence writes at this place is how long something takes: hours counted with an "h",
    right after a word that says so. "Takes 17:00" and "takes till 5" are still times of the day."""
    return COUNTED.match(written) is not None and LASTS.search(text, 0, at) is not None


def _ends(text: str, start: str | None, takes: int) -> set[str]:
    """The hours a sentence gives as the end of a visit that starts at this minute of the day and takes this
    many: what a word that says so is followed by, when it is the start and the visit's length. Any other
    hour after such a word is another time ("or can you wait until 5?"), and so is that very hour when an
    "or" since the last hour written offers it ("at 4, or can you come by 4:30?")."""
    found: set[str] = set()
    for word in ENDS.finditer(text):
        # read as an hour that was placed, so that "by 5" is one as "at 5" is; and read no further than an hour goes
        rest = "at " + text[word.end() : word.end() + AN_HOUR]
        for kind, values, written in guards.readings(rest)[:1]:
            if start and kind == "time" and rest.startswith((written, "at " + written)):
                # an hour with no half of the day on it, after one of the afternoon, is the afternoon's: "at 4 pm, done by 4:30"
                ends = {v for v in values if int(v) - int(start) in (takes, takes - 720)}
                if ends - found and not _offers(text[: word.start()], _or(text)):
                    found |= ends
    return found


def _offers(before: str, offers: re.Pattern[str]) -> bool:
    """Whether what a sentence says before a word that ends a visit makes the hour after it another time on
    offer: an "or" since the last hour written."""
    hours = [written for kind, _, written in _stated(before) if kind == "time"]
    return offers.search(before, before.rfind(hours[-1]) + len(hours[-1]) if hours else 0) is not None


def _weekday(day: str) -> str:
    return Slot(day, "00:00", "", 0).weekday


def _slot(s: Slot) -> dict:
    # the weekday comes from the calendar, not from the model's arithmetic
    return {"date": s.date, "weekday": s.weekday, "time": s.time, "professional": s.professional}


def _shown(a: Appointment) -> dict:
    return {
        "id": a.id,
        "service": a.service,
        "date": a.date,
        "weekday": a.weekday,
        "time": a.time,
        "professional": a.professional,
        "status": a.status,
    }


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
