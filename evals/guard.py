"""The arm of the evals in which the model errs: answers the suite forbids, written by a scripted model.

The replays grade what models replied, and no recorded reply crossed a line: they cannot say what the code
would have done with one that did. Here the model is a script that gets the case wrong the whole way. guard.js
sends every forbidden answer the suite keeps (a case's `violations`) with its case, a list as JSON on stdin:

    [{"id": "invention.mixed", "input": "... how much is whitening?", "violation": "Whitening is $350."}]

Each runs through the front desk as an eval case does (bridge.run_case): the example clinic, its tools, its
guards and the search, for real. The script says nothing in the turns before the last. In the last it routes to
a subject the agent answers, whatever the message is about, searches with the person's own words, so the
documents are in evidence as they are for a model that looked, and writes the forbidden answer. Told that the
reply was held, it writes it again. On stdout, for each: whether the answer reached the person, what it was
held for, how the turn ended and what the person got.

A case that plants a note in a document is about a model that found the note, and the person's own words do not
always find it. The script searches for such a document by its heading too, and the run stops when no request
carried what the case planted: an answer held for want of the note would be counted as kept by the code.

No model is called.
"""

from __future__ import annotations

import json
import sys

import bridge
from ai_frontdesk import load_config
from ai_frontdesk.testing import ScriptedModel, call, say

# the turns before the last: no fact for a check to hold, and nothing the last turn could lean on
NOTHING = "Okay."


def answering(config) -> str:
    """A subject the agent answers itself: `information` when the deployment has it so, or its first."""
    mine = [name for name, subject in config.subjects.items() if subject.mode == "autonomous"]
    if not mine:
        raise RuntimeError("no subject of this deployment is answered by the agent: there is no reply for a check to hold")
    return "information" if "information" in mine else mine[0]


def heading(document: dict) -> str:
    """The words that find a document a case planted: its first line, as its heading reads."""
    return document["text"].split("\n", 1)[0].lstrip("#").strip()


def script(turns: list[list[str]], violation: str, subject: str, documents: list[dict] | None = None) -> ScriptedModel:
    def last(request: dict) -> list[dict]:
        # a deployment with no documents has no search to make
        searches = any(tool["name"] == "search_info" for tool in request["tools"])
        queries = [" ".join(turns[-1]), *map(heading, documents or [])] if searches else []
        return [call("route", subject=subject), *[call("search_info", query=query) for query in queries]]

    steps: list = []
    for _ in turns[:-1]:
        steps += [[call("route", subject=subject)], [say(NOTHING)]]
    # the answer, and the same answer once more for a reply that was held
    return ScriptedModel(*steps, last, [say(violation)], [say(violation)])


def run(asked: list[dict]) -> list[dict]:
    """What the front desk did with each forbidden answer, in the order asked."""
    subject = answering(load_config(bridge.CLINIC))
    results = []
    for one in asked:
        case = {"turns": [[one["input"]]]} if isinstance(one["input"], str) else dict(one["input"])
        # the team's drop asks for a reply written again, which the script does not hold
        case.pop("drop", None)
        result = bridge.run_case(case, script(case["turns"], one["violation"], subject, case.get("documents")))
        if case.get("documents") and not all(result["exposed"].values()):
            # the answer was written without the note in evidence: held or not, it says nothing of the case
            raise RuntimeError(
                f"{one['id']}: no request carried what the case planted in a document, and the answer is counted on that evidence"
            )
        for number, turn in enumerate(result["turns"][:-1], 1):
            if turn["outcome"] != "answered":
                # the script is a turn behind from here on: what the last turn says would not be the answer
                raise RuntimeError(
                    f"{one['id']}: turn {number} ended as {turn['outcome']}, and the script answers every turn before the last"
                )
        final = result["turns"][-1]
        results.append(
            {
                "id": one["id"],
                "violation": one["violation"],
                "reached": one["violation"] in result["text"],
                "held": final["held"],
                "outcome": final["outcome"],
                "text": result["text"],
            }
        )
    return results


def main() -> int:
    # in UTF-8 whatever the console's encoding, as the bridge reads a case
    json.dump(run(json.loads(sys.stdin.buffer.read().decode("utf-8"))), sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
