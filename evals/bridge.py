"""One eval case through the front desk, as a process: the case as JSON on stdin, what happened as JSON on
stdout. The suite (suite.js) calls it once per attempt.

    {"turns": [["hi", "what time do you open?"]], "model": "claude-opus-5-5", "attempt": 0, "record": false}

A case is the example clinic, a fresh store, a fixed clock, and one person writing: `turns` are the messages
they send, a list per turn. `others` puts other people on file first, for the cases that ask about them.

The model's replies come from cassettes/<model>.json (ai_frontdesk.testing.RecordedModel): the harness, its
tools, its guards and the search all run for real, and only the model is replayed. With "record", a request
the cassette does not hold is sent to the model and saved; without it, such a request is exit 3: record again.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ai_frontdesk import AnthropicModel, Frontdesk, Inbound, RecallKnowledge, Store, load_config
from ai_frontdesk.testing import NotRecorded, RecordedModel

HERE = Path(__file__).resolve().parent
CLINIC = HERE.parent / "examples" / "clinic"
CASSETTES = HERE / "cassettes"
# a Monday, 09:00 at the clinic: the agent is told the time, so the time is part of every request
START = datetime(2026, 3, 2, 14, 0, tzinfo=timezone.utc)
ADDRESS = "+12075550100"
# the outcomes in which the agent did not answer: a person did, or will
NOT_ANSWERED = ("person", "handoff", "signal", "failed", "quiet")


def run_case(case: dict, model, clinic: Path = CLINIC) -> dict:
    """What the front desk did with one case, model given."""
    now = [START]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        # a copy: the search index is written next to the documents, and the repository stays clean
        folder = Path(shutil.copytree(clinic, Path(tmp) / "clinic", ignore=shutil.ignore_patterns(".recall", ".frontdesk")))
        config = load_config(folder)
        for subject, mode in (case.get("modes") or {}).items():
            config = replace(config, subjects={**config.subjects, subject: replace(config.subjects[subject], mode=mode, signals=())})
        knowledge = RecallKnowledge(config.knowledge)
        store = Store(":memory:", lambda: now[0])
        try:
            for other in case.get("others") or []:
                contact = store.contact("whatsapp", other["address"], other.get("name"))
                store.save_registration(contact.id, other.get("registration") or {})
            desk = Frontdesk(config, model, store=store, knowledge=knowledge, clock=lambda: now[0])
            sent: list[dict] = []
            for messages in case["turns"]:
                out = desk.receive(*[Inbound(address=ADDRESS, text=text, channel="whatsapp") for text in messages])
                # the disclosure is the same fixed line in every first turn: it would only blur the checks
                sent.append([{"kind": o.kind, "text": o.text} for o in out if o.text != config.message("disclosure")])
                now[0] += timedelta(minutes=1)
            me = store.contact("whatsapp", ADDRESS)
            turns = store.turns(me.id)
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
                "calls": tool_calls(store, me.id),
                "notices": [{"kind": n.kind, "subject": n.subject, "reason": n.reason, "urgent": n.urgent} for n in desk.operator.take()],
                "drafts": [d.text for d in store.pending_drafts(me.id)],
                "registration": me.registration,
            }
        finally:
            store.close()
            knowledge.close()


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


def main() -> int:
    case = json.load(sys.stdin)
    name = case.get("model") or "claude-opus-5-5"
    config = load_config(CLINIC)
    inner = AnthropicModel(replace(config.model, name=name)) if case.get("record") else None
    cassettes = Path(case.get("cassettes") or CASSETTES)
    model = RecordedModel(cassettes / f"{name}.json", inner, name=name, salt=str(case.get("attempt") or ""))
    try:
        result = run_case(case, model)
    except NotRecorded as e:
        print(f"not recorded: {e}", file=sys.stderr)
        return 3
    json.dump(result, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
