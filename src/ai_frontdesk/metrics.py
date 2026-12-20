"""What the store says about how the desk is doing: the numbers a subject's mode should be decided on.

Every turn is recorded with its subject, how it ended, what it cost and how long it took; every draft with
what the team did to it; every message the desk started with what became of it. This module only counts:
it calls no model and samples nothing, so two reads of the same store give the same report.

The ones that matter when deciding how far the agent goes in a subject: how many conversations ended
without a person, and how many drafts the team sent exactly as the agent wrote them."""

from __future__ import annotations

import math
from datetime import timezone

from . import waits
from .config import Config, TeamConfig
from .store import Store

# the ways a turn ends with a person having to answer
NEEDED_A_PERSON = ("person", "handoff", "upset", "signal", "failed", "limited")
NO_SUBJECT = "(no subject)"


def percentile(values: list[float], q: float) -> float | None:
    """The nearest-rank percentile: a value that was observed, not an interpolation."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def rounded(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def team_answers(store: Store, config: Config | None, since: str | None) -> dict:
    """How long the team took to answer, by kind of wait, in minutes of its own hours."""
    team = config.team if config else TeamConfig()
    zone = config.business.zone if config else timezone.utc
    found = {}
    for what, w in waits.answered(store, team, zone, since).items():
        took, limit = w["minutes"], w["limit"]
        within = sum(1 for m in took if m <= limit) if limit else None
        found[what] = {
            "answered": len(took),
            "waiting": w["waiting"],
            "p50_minutes": rounded(percentile(took, 0.5), 1),
            "p95_minutes": rounded(percentile(took, 0.95), 1),
            "limit_minutes": limit or None,
            "within_limit": {"answered": within, "share": share(within, len(took))} if within is not None else None,
        }
    return found


def appointments(store: Store, since: str | None) -> dict:
    """What the agent did in the agenda, and how the appointments the desk saw end ended. The desk reads the
    agenda for a day or so after an appointment: one marked later than that is not counted here."""
    did = [c["action"] for c in store.changes(since=since)]
    ended = [a["status"] for a in store.seen().values() if not since or a["date"] >= since[:10]]
    came, missed = ended.count("done"), ended.count("missed")
    return {
        "by_the_agent": {action: did.count(action) for action in ("booked", "moved", "cancelled", "confirmed")},
        "attended": came,
        "missed": missed,
        "missed_share": share(missed, came + missed),
    }


def new_people(store: Store, config: Config | None, since: str | None) -> dict:
    """How far the people who first wrote in the period got: registered, booked (by the agent, or by the team
    after it), attended. Someone the desk only wrote to, or only saw in the agenda, did not write."""
    required = [f.name for f in config.registration if f.required] if config else []
    seen = store.seen().values()
    has = {(a["channel"], a["address"]) for a in seen}
    came = {(a["channel"], a["address"]) for a in seen if a["status"] == "done"}
    booked = {c["contact_id"] for c in store.changes() if c["action"] == "booked"}
    people = store.first_wrote_since(since)
    return {
        "wrote": len(people),
        "registered": sum(1 for p in people if p.registration and all(p.registration.get(name) for name in required)),
        "booked_by_the_agent": sum(1 for p in people if p.id in booked),
        "booked_by_the_team": sum(1 for p in people if p.id not in booked and (p.channel, p.address) in has),
        "attended": sum(1 for p in people if (p.channel, p.address) in came),
    }


def report(store: Store, since: str | None = None, config: Config | None = None) -> dict:
    """The numbers of everything recorded on or after `since` (a date, YYYY-MM-DD), or of everything. Given
    the deployment's configuration, the team's times are counted in its hours and against its limits."""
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
            "p95": rounded(percentile(costs, 0.95), 4),
        },
        "seconds": {"p50": percentile([t["seconds"] for t in asked], 0.5), "p95": percentile([t["seconds"] for t in asked], 0.95)},
        "model_calls": sum(t["model_calls"] for t in turns),
        # turns a person was called for because [limits] held the model back: what it costs is worth a look
        "limited": sum(t["outcome"] == "limited" for t in turns),
        "tokens": {**tokens, "cache_read_share": share(tokens["cache_read"], prompt)},
        "subjects": dict(sorted(subjects.items())),
        "drafts": dict(sorted(drafts.items())),
        "started": dict(sorted(started.items())),
        "reminders": {"sent": reminded, "confirmed": confirmed},
        "team": team_answers(store, config, since),
        "appointments": appointments(store, since),
        "new_people": new_people(store, config, since),
    }


def render(r: dict) -> str:
    """The report as text, for a terminal."""

    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.0%}"

    def secs(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.1f} s"

    def mins(value: float | None) -> str:
        return "n/a" if value is None else f"{value:g} min"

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
    if r.get("limited"):
        lines[-1:-1] = [f"Turns in which [limits] held the model back, and a person was called: {r['limited']}."]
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
    booked, people = r.get("appointments"), r.get("new_people")
    if booked and any(booked["by_the_agent"].values()):
        did = booked["by_the_agent"]
        lines += [
            "",
            f"In the agenda the agent booked {did['booked']}, moved {did['moved']}, cancelled {did['cancelled']} and confirmed {did['confirmed']}.",
        ]
    if booked and booked["attended"] + booked["missed"]:
        lines.append(
            f"Appointments the desk saw end: {booked['attended']} attended, {booked['missed']} missed ({pct(booked['missed_share'])} missed)."
        )
    if people and people["wrote"]:
        lines.append(
            f"New people: {people['wrote']} wrote, {people['registered']} registered, {people['booked_by_the_agent']} booked by the agent "
            f"and {people['booked_by_the_team']} by the team, {people['attended']} attended."
        )
    names = {"urgent": "an urgent call", "person": "a call for a person", "draft": "a draft to read"}
    rows = []
    for what, t in r.get("team", {}).items():
        if t["answered"] or t["waiting"]:
            inside = t["within_limit"]
            kept = f"{inside['answered']} of {t['answered']} ({pct(inside['share'])})" if inside else "no limit"
            rows.append([names[what], t["answered"], t["waiting"], mins(t["p50_minutes"]), mins(t["p95_minutes"]), kept])
    if rows:
        lines += ["", *table(["the team answered", "answered", "waiting", "median", "95th", "within the limit"], rows)]
    return "\n".join(lines)
