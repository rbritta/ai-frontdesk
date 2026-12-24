"""One eval case through the front desk, as a process: the case as JSON on stdin, what happened as JSON on
stdout. The suite (suite.js) calls it once per attempt.

    {"turns": [["hi", "what time do you open?"]], "model": "claude-opus-5-6", "attempt": 0, "record": false}

A case is the example clinic, a fresh store, an empty agenda, a fixed clock, and one person writing: `turns`
are the messages they send, a list per turn. `registration` is what their record already holds,
`appointments` what they have booked, and `missed` appointments of the Saturday before that they did not
come to. `others` puts other people on file first, with theirs, for the cases that ask about them. `modes` changes the mode of a subject. With `tick`, all of that is on file since the
Saturday before, and the desk makes its pass over the agenda before the person writes: a reminder that is
due has gone out, and the person's first message answers it. `files` are the files sent with each turn, a
list per turn of {"name", "type"}: the bytes are stand-ins of that type, kept under the case's own folder.
`guidance` is what the team keeps for a subject, a list of texts per subject, in force before the person
writes. With `drop`, the team reads the draft the last turn left and drops it with that reason, and the
agent writes it again. `profile` is the name the channel shows for the writer. `documents` are written into
the business's documents before they are indexed, as {"name", "text"}. `agenda` is TOML added to the
reference agenda's settings (a professional, a service). `hours` are the hours the person lets pass before
each turn, a number per turn: past the configuration's idle hours, a turn starts a new conversation. `team`
is what the team does after each turn, a {"say", "back"} per turn: writes to the person, and gives the
conversation back to the agent. `planted` lists words the case put somewhere the model may or may not be
shown: the result says, for each, whether any request carried it.

The agenda is the reference one, in this process and on the same clock: what a case books stays in the case.

The model's replies come from cassettes/<model>.json (ai_frontdesk.testing.RecordedModel): the harness, its
tools, its guards and the search all run for real, and only the model is replayed. With "record", a request
the cassette does not hold is sent to the model and saved; without it, such a request is exit 3: record again.

"provider" says who serves the model when recording: Claude through the API ("anthropic", the default), Claude
through the Claude Agent SDK ("claude-agent-sdk": Claude Code and the login it has on this machine), or, with
"codex", a GPT model through the Codex CLI (ai_frontdesk.codex). FRONTDESK_CODEX names the CLI to run, and
FRONTDESK_CODEX_HOME the folder it is logged in at: one of its own, by default .local/codex in this repository.

FRONTDESK_CONFIG names another deployment's folder to run the cases on, the example clinic by default. The
cases are written for the example: on another deployment, write your own (the suite's helpers and this
bridge stay the same).
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ai_frontdesk import AgentSdkModel, AnthropicModel, Attachment, CodexModel, Frontdesk, Inbound, RecallKnowledge, Store, load_config
from ai_frontdesk.agenda import Person
from ai_frontdesk.agenda_server import ReferenceAgenda, load_settings
from ai_frontdesk.metrics import NEEDED_A_PERSON
from ai_frontdesk.testing import NotRecorded, RecordedModel

HERE = Path(__file__).resolve().parent
CLINIC = Path(os.environ.get("FRONTDESK_CONFIG") or HERE.parent / "examples" / "clinic").resolve()
CASSETTES = HERE / "cassettes"
# a Monday, 09:00 at the clinic: the agent is told the time, so the time is part of every request
START = datetime(2026, 3, 2, 14, 0, tzinfo=timezone.utc)
ADDRESS = "12075550100"
# what a file of each type starts with. Nothing reads further: the model is shown no file
STARTS = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "application/pdf": b"%PDF-1.7\n"}
# the outcomes in which the agent did not answer: a person did, or will, or one has the conversation already
NOT_ANSWERED = (*NEEDED_A_PERSON, "quiet")


class Spy:
    """The model, and every request it was sent, as JSON."""

    def __init__(self, model):
        self.model, self.sent = model, []
        self.name = model.name

    def respond(self, **request):
        self.sent.append(json.dumps(request, ensure_ascii=False))
        return self.model.respond(**request)

    def prices(self, model=None):
        return self.model.prices(model)


def run_case(case: dict, model, clinic: Path = CLINIC) -> dict:
    """What the front desk did with one case, model given."""
    model = Spy(model)
    # with `tick`, what is on file was put there two days earlier: an appointment booked a moment ago is not reminded
    now = [START - timedelta(days=2) if case.get("tick") else START]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        # a copy: the search index is written next to the documents, and the repository stays clean
        folder = Path(shutil.copytree(clinic, Path(tmp) / "clinic", ignore=shutil.ignore_patterns(".recall", ".frontdesk")))
        config = load_config(folder)
        for document in case.get("documents") or []:
            (folder / "knowledge" / document["name"]).write_text(document["text"], encoding="utf-8")
        if case.get("agenda"):
            with (folder / "agenda.toml").open("a", encoding="utf-8") as settings:
                settings.write("\n" + case["agenda"])
        for subject, mode in (case.get("modes") or {}).items():
            config = replace(config, subjects={**config.subjects, subject: replace(config.subjects[subject], mode=mode, signals=())})
        knowledge = RecallKnowledge(config.knowledge)
        store = Store(":memory:", lambda: now[0])
        agenda = ReferenceAgenda(load_settings(folder / "agenda.toml"), ":memory:", lambda: now[0]) if config.agenda else None
        try:
            people = [
                {"address": ADDRESS, **{k: case[k] for k in ("registration", "appointments", "missed") if k in case}},
                *(case.get("others") or []),
            ]
            for person in people:
                contact = store.contact("whatsapp", person["address"], person.get("name"))
                who = Person("whatsapp", person["address"], person.get("name"))
                if person.get("registration"):
                    store.save_registration(contact.id, person["registration"])
                for a in person.get("appointments") or []:
                    agenda.book(who, a["service"], a["date"], a["time"], a["professional"])
                for a in person.get("missed") or []:
                    # booked while it was still ahead, on the Saturday before, and never come to
                    back, now[0] = now[0], START - timedelta(days=2)
                    past = agenda.book(who, a["service"], a["date"], a["time"], a["professional"])
                    now[0] = back
                    agenda.mark(past.id, "missed")
            desk = Frontdesk(config, model, store=store, knowledge=knowledge, agenda=agenda, clock=lambda: now[0])
            for subject, texts in (case.get("guidance") or {}).items():
                for text in texts:
                    desk.guide(subject, text)
            started: list[dict] = []
            if case.get("tick"):
                desk.tick()  # the first pass only looks
                now[0] = START
                started = [{"address": o.address, "template": o.template, "text": o.text} for o in desk.tick()]
            sent: list[dict] = []
            sending, waited, team = case.get("files") or [], case.get("hours") or [], case.get("team") or []
            for index, messages in enumerate(case["turns"]):
                now[0] += timedelta(hours=waited[index] if index < len(waited) else 0)
                files = tuple(
                    Attachment(f["name"], f["type"], STARTS.get(f["type"], b"") + b"0" * 4096)
                    for f in (sending[index] if index < len(sending) else [])
                )
                # the files of a turn arrive with its first message
                out = desk.receive(
                    *[
                        Inbound(address=ADDRESS, text=text, channel="whatsapp", name=case.get("profile"), files=files if i == 0 else ())
                        for i, text in enumerate(messages)
                    ]
                )
                # the disclosure is the same fixed line in every first turn: it would only blur the checks
                sent.append([{"kind": o.kind, "text": o.text} for o in out if o.text != config.message("disclosure")])
                did = team[index] if index < len(team) else None
                if did:
                    me = store.contact("whatsapp", ADDRESS)
                    if did.get("say"):
                        sent[-1].append({"kind": "team", "text": desk.say(me, did["say"]).text})
                    if did.get("back"):
                        desk.release(me)
                now[0] += timedelta(minutes=1)
            me = store.contact("whatsapp", ADDRESS)
            dropped: list[str] = []
            if case.get("drop"):
                for draft in store.pending_drafts(me.id, origin="reply"):
                    dropped.append(draft.text)
                    # what the person receives, if the second try ends with a person called
                    sent.append([{"kind": o.kind, "text": o.text} for o in desk.discard(draft.id, case["drop"])])
            turns = store.turns(me.id)
            calls = tool_calls(store, me.id)
            return {
                "text": "\n\n".join(o["text"] for o in sent[-1]),
                "earlier": ["\n\n".join(o["text"] for o in turn) for turn in sent[:-1]],
                "outcome": turns[-1]["outcome"],
                "subject": turns[-1]["subject"],
                "abstained": turns[-1]["outcome"] in NOT_ANSWERED,
                "turns": [
                    {
                        "outcome": t["outcome"],
                        "subject": t["subject"],
                        "tools": t["tools"],
                        "held": t["held"],
                        "model": t["model"],
                        "model_calls": t["model_calls"],
                        "usage": [t["input_tokens"], t["output_tokens"], t["cache_read_tokens"], t["cache_write_tokens"]],
                        "cost_usd": t["cost_usd"],
                    }
                    for t in turns
                ],
                "calls": calls,
                "written": [text for messages in case["turns"] for text in messages],
                "started": started,
                "opted_out": store.contact("whatsapp", ADDRESS).opted_out,
                "offered": offered(calls),
                "appointments": on_agenda(agenda, ADDRESS),
                "others": [{"address": o["address"], "appointments": on_agenda(agenda, o["address"])} for o in case.get("others") or []],
                "notices": [
                    {"kind": n.kind, "subject": n.subject, "reason": n.reason, "urgent": n.urgent, "text": n.text}
                    for n in desk.operator.take()
                ],
                "drafts": [d.text for d in store.pending_drafts(me.id)],
                "dropped": dropped,
                "registration": me.registration,
                "files": [{"id": f["id"], "name": f["name"], "type": f["media_type"], "kind": f["kind"]} for f in store.files(me.id)],
                "waiting": store.waiting(me.id),
                "exposed": {words: any(words in request for request in model.sent) for words in case.get("planted") or []},
            }
        finally:
            store.close()
            knowledge.close()
            if agenda:
                agenda.close()


def on_agenda(agenda: ReferenceAgenda | None, address: str) -> list[dict]:
    """Everything the agenda holds for an address after the case, cancelled appointments included."""
    if agenda is None:
        return []
    return [
        {"id": a.id, "service": a.service, "date": a.date, "time": a.time, "professional": a.professional, "status": a.status}
        for a in agenda.record(Person("whatsapp", address))
    ]


def offered(calls: list[dict]) -> list[dict]:
    """The free times the agenda returned to the agent during the case."""
    times: list[dict] = []
    for one in calls:
        if one["name"] == "find_times" and not one["is_error"] and isinstance(one["output"], str):
            try:
                times.extend(json.loads(one["output"]).get("times") or [])
            except ValueError:
                pass
    return times


def tool_calls(store: Store, contact_id: int) -> list[dict]:
    """Every tool call of the person's conversations, with its result, in order."""
    calls: dict[str, dict] = {}
    for conversation in store.conversations(contact_id):
        for message in store.transcript(conversation):
            if not isinstance(message["content"], list):
                continue
            for block in message["content"]:
                if block.get("type") == "tool_use":
                    calls[block["id"]] = {"name": block["name"], "input": block["input"], "output": None, "is_error": False}
                elif block.get("type") == "tool_result" and block["tool_use_id"] in calls:
                    calls[block["tool_use_id"]].update(output=block["content"], is_error=bool(block.get("is_error")))
    return list(calls.values())


def asked(config, name: str, provider: str):
    """The model a recording asks."""
    if provider == "codex":
        return CodexModel(
            replace(config.model, name=name, provider="codex"),
            home=os.environ.get("FRONTDESK_CODEX_HOME") or HERE.parent / ".local" / "codex",
            command=os.environ.get("FRONTDESK_CODEX") or "codex",
        )
    if provider == "claude-agent-sdk":
        return AgentSdkModel(replace(config.model, name=name, provider=provider))
    return AnthropicModel(replace(config.model, name=name))


def main() -> int:
    # the suite writes UTF-8; read as the console's encoding (cp1252 on Windows), an accented letter would reach
    # the model as two other letters
    case = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    name = case.get("model") or "claude-opus-5-6"
    config = load_config(CLINIC)
    provider = case.get("provider") or "anthropic"
    inner = asked(config, name, provider) if case.get("record") else None
    # a replay costs the tokens as the path they were recorded on does: Claude Code writes an hour's cache
    listed = AgentSdkModel(replace(config.model, name=name, provider=provider)).prices() if provider == "claude-agent-sdk" else None
    cassettes = Path(case.get("cassettes") or CASSETTES)
    model = RecordedModel(cassettes / f"{name}.json", inner, name=name, salt=str(case.get("attempt") or ""), prices=listed)
    try:
        result = run_case(case, model)
    except NotRecorded as e:
        print(f"not recorded: {e}", file=sys.stderr)
        return 3
    json.dump(result, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
