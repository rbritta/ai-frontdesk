"""What the store says about how the desk is doing: the numbers a subject's mode should be decided on.

Every turn is recorded with its subject, how it ended, what it cost and how long it took; every draft with
what the team did to it; every message the desk started with what became of it. This module only counts:
it calls no model and samples nothing, so two reads of the same store give the same report.

The ones that matter when deciding how far the agent goes in a subject: how many conversations ended
without a person, and how many drafts the team sent exactly as the agent wrote them."""

from __future__ import annotations

import math

from .store import Store

# the ways a turn ends with a person having to answer
NEEDED_A_PERSON = ("person", "handoff", "signal", "failed")
NO_SUBJECT = "(no subject)"


def percentile(values: list[float], q: float) -> float | None:
    """The nearest-rank percentile: a value that was observed, not an interpolation."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def report(store: Store, since: str | None = None) -> dict:
    """The numbers of everything recorded on or after `since` (a date, YYYY-MM-DD), or of everything."""
    turns = [t for t in store.turns() if not since or t["at"] >= since]
    asked = [t for t in turns if t["model_calls"]]
    conversations: dict[int, list[dict]] = {}
    for t in turns:
        if t["conversation_id"] is not None:
            conversations.setdefault(t["conversation_id"], []).append(t)
    costs = [sum(t["cost_usd"] for t in ts) for ts in conversations.values()]
    alone = sum(1 for ts in conversations.values() if not any(t["outcome"] in NEEDED_A_PERSON for t in ts))
    tokens = {k: sum(t[f"{k}_tokens"] for t in turns) for k in ("input", "output", "cache_read", "cache_write")}
    prompt = tokens["input"] + tokens["cache_read"] + tokens["cache_write"]

    subjects: dict[str, dict] = {}
    for t in turns:
        s = subjects.setdefault(t["subject"] or NO_SUBJECT, {"turns": 0, "outcomes": {}, "held": 0, "cost_usd": 0.0, "seconds": []})
        s["turns"] += 1
        s["outcomes"][t["outcome"]] = s["outcomes"].get(t["outcome"], 0) + 1
        s["held"] += bool(t["held"])
        s["cost_usd"] += t["cost_usd"]
        if t["model_calls"]:
            s["seconds"].append(t["seconds"])
    for s in subjects.values():
        seconds = s.pop("seconds")
        s.update(cost_usd=round(s["cost_usd"], 4), p50_seconds=percentile(seconds, 0.5), p95_seconds=percentile(seconds, 0.95))

    drafts: dict[str, dict] = {}
    for row in store.draft_counts(since):
        d = drafts.setdefault(row["subject"] or NO_SUBJECT, {"sent": 0, "edited": 0, "discarded": 0, "pending": 0})
        d[row["status"]] = d.get(row["status"], 0) + row["n"]
    for d in drafts.values():
        d["as_written"] = share(d["sent"], d["sent"] + d["edited"] + d["discarded"])

    started: dict[str, dict] = {}
    seen = store.seen()
    reminded = confirmed = 0
    for row in store.outreach():
        if since and row["at"] < since:
            continue
        what = row["status"] if row["status"] in ("sent", "drafted", "team") else "skipped"
        o = started.setdefault(row["occasion"], {"sent": 0, "drafted": 0, "team": 0, "skipped": 0})
        o[what] += 1
        if row["occasion"] == "reminder" and what in ("sent", "drafted"):
            reminded += 1
            confirmed += seen.get(row["appointment"], {}).get("status") == "confirmed"

    return {
        "since": since,
        "turns": len(turns),
        "conversations": len(conversations),
        "people": len({t["contact_id"] for t in turns}),
        "without_a_person": {"conversations": alone, "share": share(alone, len(conversations))},
        "cost_usd": round(sum(t["cost_usd"] for t in turns), 4),
        "cost_per_conversation": {
            "mean": round(sum(costs) / len(costs), 4) if costs else None,
            "p95": round(percentile(costs, 0.95), 4) if costs else None,
        },
        "seconds": {"p50": percentile([t["seconds"] for t in asked], 0.5), "p95": percentile([t["seconds"] for t in asked], 0.95)},
        "model_calls": sum(t["model_calls"] for t in turns),
        "tokens": {**tokens, "cache_read_share": share(tokens["cache_read"], prompt)},
        "subjects": dict(sorted(subjects.items())),
        "drafts": dict(sorted(drafts.items())),
        "started": dict(sorted(started.items())),
        "reminders": {"sent": reminded, "confirmed": confirmed},
    }


def render(r: dict) -> str:
    """The report as text, for a terminal."""

    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.0%}"

    def secs(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.1f} s"

    def table(head: list[str], rows: list[list]) -> list[str]:
        cells = [head, *[[str(c) for c in row] for row in rows]]
        widths = [max(len(row[i]) for row in cells) for i in range(len(head))]
        return ["  ".join(c.ljust(w) if i == 0 else c.rjust(w) for i, (c, w) in enumerate(zip(row, widths))).rstrip() for row in cells]

    if not r["turns"]:
        return "No turn on record" + (f" since {r['since']}." if r["since"] else ".")
    alone, per, tokens = r["without_a_person"], r["cost_per_conversation"], r["tokens"]
    lines = [
        ("Since " + r["since"] if r["since"] else "In all")
        + f": {r['turns']} turns in {r['conversations']} conversations, with {r['people']} people.",
        f"Conversations that needed no person: {alone['conversations']} of {r['conversations']} ({pct(alone['share'])}).",
        f"Cost: ${r['cost_usd']:.2f} in {r['model_calls']} model calls"
        + (
            f"; per conversation ${per['mean']:.3f} on average, ${per['p95']:.3f} at the 95th percentile."
            if per["mean"] is not None
            else "."
        ),
        f"Time to answer, when the model was asked: {secs(r['seconds']['p50'])} median, {secs(r['seconds']['p95'])} at the 95th percentile.",
        f"Tokens: {tokens['input'] + tokens['cache_read'] + tokens['cache_write']:,} in ({pct(tokens['cache_read_share'])} read from cache), "
        f"{tokens['output']:,} out.",
        "",
    ]
    rows = []
    for name, s in r["subjects"].items():
        o = s["outcomes"]
        person = sum(o.get(k, 0) for k in NEEDED_A_PERSON)
        rows.append(
            [
                name,
                s["turns"],
                o.get("answered", 0),
                o.get("drafted", 0),
                person,
                s["held"],
                f"${s['cost_usd']:.2f}",
                secs(s["p50_seconds"]),
            ]
        )
    lines += table(["subject", "turns", "answered", "drafted", "a person", "held", "cost", "median"], rows)
    if r["drafts"]:
        rows = [[name, d["sent"], d["edited"], d["discarded"], d["pending"], pct(d["as_written"])] for name, d in r["drafts"].items()]
        lines += ["", *table(["drafts", "sent as written", "rewritten", "dropped", "waiting", "as written"], rows)]
    if r["started"]:
        rows = [[name, o["sent"], o["drafted"], o["team"], o["skipped"]] for name, o in r["started"].items()]
        lines += ["", *table(["the desk started", "sent", "left as a draft", "told to the team", "not sent"], rows)]
        if r["reminders"]["sent"]:
            lines.append(f"Reminders followed by a confirmation: {r['reminders']['confirmed']} of {r['reminders']['sent']}.")
    return "\n".join(lines)
