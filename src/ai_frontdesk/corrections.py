"""The replies the team did not send as written, as eval cases.

A rewrite and a drop are judgments a person made about a reply: what was wrong with it and, for a rewrite,
what was right. Each becomes one case in the shape ai-crashtest reads from a JSONL file: the person's
messages as the input, what the team sent as the known-good answer, or what the agent wrote as a known-bad
one, and the team's reason as the note. Every case comes out `confirmed: false`, with no checks: a person
writes those, and until then a run skips it.

The cases hold a deployment's real conversations. They are for the deployment's own suite: read them, and
take out what identifies anyone, before they go anywhere else."""

from __future__ import annotations

from typing import Iterator

from .store import Store, stamp

WHO = {"in": "person", "out": "desk", "team": "team"}


def cases(store: Store, since: str | None = None) -> Iterator[dict]:
    """One case per reply the team rewrote or dropped, oldest first. `since` is a date, YYYY-MM-DD."""
    for draft in store.corrections(since):
        # the conversation the reply was written in, up to the message it answered
        first = store.conversation_start(draft.conversation_id)
        said = [m for m in store.messages(draft.contact_id, since_id=first) if m["id"] <= draft.after_message]
        turns: list[list[str]] = []
        last = None
        for m in said:
            if m["direction"] == "in":
                if last == "in":
                    turns[-1].append(m["text"])
                else:
                    turns.append([m["text"]])
            last = m["direction"]
        rewritten = draft.status == "edited"
        yield {
            "id": f"correction.{draft.id}",
            "confirmed": False,
            "tags": ["correction", "rewritten" if rewritten else "dropped", *([draft.subject] if draft.subject else [])],
            "input": {"turns": turns},
            "note": draft.reason,
            **({"reference": draft.sent_text} if rewritten else {"violations": [draft.text]}),
            "meta": {
                "subject": draft.subject,
                "at": stamp(draft.at) if draft.at else None,
                "drafted": draft.text,
                "exchange": [{"from": WHO[m["direction"]], "text": m["text"]} for m in said],
            },
        }
