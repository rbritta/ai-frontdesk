"""The report: counted from what the store recorded, and the spans a turn leaves."""

from __future__ import annotations

import json
import shutil

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from ai_frontdesk import Frontdesk, Inbound, Store, Usage, load_config
from ai_frontdesk.cli import main
from ai_frontdesk.config import Prices
from ai_frontdesk.metrics import percentile, render, report
from ai_frontdesk.testing import ScriptedModel, call, say

from conftest import CLINIC, HOURS, Shelf, lookup, with_mode

ANSWER = "We're open Monday to Friday, 8:00 to 18:00, and Saturday 9:00 to 13:00."
PRICED = {
    "usage": Usage(input=1000, output=100, cache_read=3000),
    "prices": Prices(input=4.0, output=20.0, cache_read=0.2, cache_write=5.0),
}


@pytest.fixture
def busy(desk_of, config, clock):
    """A desk after a morning: two answered, one drafted and rewritten, one drafted and dropped, one for a person."""
    desk = desk_of(
        lookup(),
        [say("We open at 7:30.")],
        [say(ANSWER)],
        lookup(subject="other"),
        [say(ANSWER)],
        [call("route", subject="prices")],
        lookup(subject="other"),
        [say(ANSWER)],
        [say("Weekdays 8:00 to 18:00.")],
        config=with_mode(config, "other", "draft"),
        **PRICED,
    )
    desk.receive(Inbound("+1", "hours?"))
    desk.receive(Inbound("+2", "hours, please"))
    desk.approve(1, "We open at 8:00.")
    desk.receive(Inbound("+3", "how much is an implant?"))
    desk.receive(Inbound("+3", "hello?"))
    clock.advance(days=1)
    desk.receive(Inbound("+4", "hours?"))
    desk.discard(2, "Too long.")
    return desk


def test_the_report_counts_what_was_recorded(busy):
    r = report(busy.store)
    assert (r["turns"], r["conversations"], r["people"], r["model_calls"]) == (6, 4, 4, 9)
    assert r["without_a_person"] == {"conversations": 3, "share": 0.75}
    one_call = (1000 * 4.0 + 100 * 20.0 + 3000 * 0.2) / 1_000_000
    assert r["cost_usd"] == round(9 * one_call, 4) and r["cost_per_conversation"]["mean"] == round(9 * one_call / 4, 4)
    assert r["tokens"] == {"input": 9000, "output": 900, "cache_read": 27000, "cache_write": 0, "cache_read_share": 0.75}
    assert r["subjects"]["information"]["outcomes"] == {"answered": 1} and r["subjects"]["information"]["held"] == 1
    assert r["subjects"]["other"]["outcomes"] == {"drafted": 3} and r["subjects"]["prices"]["outcomes"] == {"person": 1}
    assert r["subjects"]["(no subject)"]["outcomes"] == {"quiet": 1}, "a message while a person has the conversation"
    assert r["drafts"] == {"other": {"sent": 0, "edited": 1, "discarded": 1, "pending": 1, "as_written": 0.0}}
    assert r["started"] == {} and r["reminders"] == {"sent": 0, "confirmed": 0}

    later = report(busy.store, "2026-03-03")
    assert (later["turns"], later["conversations"]) == (2, 1) and later["drafts"]["other"] == {
        "sent": 0,
        "edited": 0,
        "discarded": 1,
        "pending": 1,
        "as_written": 0.0,
    }
    assert report(busy.store, "2027-01-01")["cost_per_conversation"] == {"mean": None, "p95": None}


def test_the_report_as_text(busy):
    text = render(report(busy.store))
    assert text.splitlines()[:2] == [
        "In all: 6 turns in 4 conversations, with 4 people.",
        "Conversations that needed no person: 3 of 4 (75%).",
    ]
    assert "Tokens: 36,000 in (75% read from cache), 900 out." in text
    lines = {line.split()[0]: line.split() for line in text.splitlines() if line and line.split()[0] in ("information", "other", "prices")}
    assert lines["information"][1:6] == ["1", "1", "0", "0", "1"] and lines["prices"][1:5] == ["1", "0", "0", "1"]
    assert lines["other"] == ["other", "0", "1", "1", "1", "0%"], "the drafts table comes last for a subject with drafts"
    assert render(report(busy.store, "2027-01-01")) == "No turn on record since 2027-01-01."


def test_the_messages_the_desk_started_are_counted(desk_of, agenda, clock):
    from ai_frontdesk.agenda import Person

    desk = desk_of([call("route", subject="scheduling"), call("my_appointments")], agenda=agenda)
    person = Person("console", "+1", "Ada")
    agenda.book(person, "Check-up and cleaning", "2026-03-04", "10:00", "Dr. Mara Quinn")
    desk.tick()
    clock.advance(days=1, hours=1)
    assert [o.template for o in desk.tick()] == ["reminder"]
    r = report(desk.store)
    assert r["started"] == {"reminder": {"sent": 1, "drafted": 0, "team": 0, "skipped": 0}} and r["reminders"] == {
        "sent": 1,
        "confirmed": 0,
    }
    (booked,) = agenda.record(person)
    agenda.confirm(person, booked.id)
    desk.tick()
    assert report(desk.store)["reminders"] == {"sent": 1, "confirmed": 1}
    assert report(desk.store, "2027-01-01")["started"] == {}
    assert "Reminders followed by a confirmation: 1 of 1." in render(report(desk.store) | {"turns": 1})


def test_percentiles_are_values_that_were_observed():
    assert percentile([], 0.5) is None
    assert (percentile([3.0, 1.0, 2.0], 0.5), percentile([3.0, 1.0, 2.0], 0.95), percentile([5.0], 0.95)) == (2.0, 3.0, 5.0)


def test_the_report_on_the_command_line(tmp_path, clock, capsys):
    folder = shutil.copytree(CLINIC, tmp_path / "clinic", ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    config = load_config(folder)
    with Store(config.store, clock) as store:
        Frontdesk(config, ScriptedModel(lookup(), [say(ANSWER)]), store=store, knowledge=Shelf(HOURS), clock=clock).receive(
            Inbound("+1", "hours?")
        )
    assert main(["report", "--config", str(folder)]) == 0
    assert capsys.readouterr().out.startswith("In all: 1 turns in 1 conversations, with 1 people.")
    assert main(["report", "--config", str(folder), "--json", "--since", "2026-03-01"]) == 0
    assert json.loads(capsys.readouterr().out)["subjects"]["information"]["outcomes"] == {"answered": 1}


# --- tracing


def test_a_turn_is_a_span_with_a_span_per_tool_and_nothing_of_the_person(config, clock):
    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    model = ScriptedModel([call("no_such_tool"), *lookup()], [say(ANSWER)], [call("route", subject="prices")])
    with Store(":memory:", clock) as store:
        desk = Frontdesk(config, model, store=store, knowledge=Shelf(HOURS), clock=clock, tracer_provider=provider)
        desk.receive(Inbound("+15550100", "What time do you open? I'm Ada Byron.", name="Ada Byron"))
        desk.receive(Inbound("+15550100", "and an implant?"))
        desk.tick()

    done = spans.get_finished_spans()
    assert [s.name for s in done] == [
        "execute_tool route",
        "execute_tool no_such_tool",
        "execute_tool search_info",
        "frontdesk.turn",
        "execute_tool route",
        "frontdesk.turn",
        "frontdesk.tick",
    ]
    turn = done[3]
    assert dict(turn.attributes) == {
        "frontdesk.outcome": "answered",
        "frontdesk.subject": "information",
        "frontdesk.mode": "autonomous",
        "frontdesk.channel": "console",
        "gen_ai.conversation.id": "1",
        "frontdesk.model_calls": 2,
        "frontdesk.cost_usd": 0.0,
        "frontdesk.replies_held": 0,
        "frontdesk.files_kept": 0,
    }
    assert all(s.parent.span_id == turn.context.span_id for s in done[:3]), "the tools of a turn are its children"
    assert done[5].attributes["frontdesk.outcome"] == "person" and done[6].attributes["frontdesk.messages_started"] == 0
    # a call that failed is marked as an error, without what it was given or what it answered
    failed = [s for s in done if s.status.status_code is StatusCode.ERROR]
    assert [s.name for s in failed] == ["execute_tool no_such_tool"]
    assert dict(done[0].attributes) == {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": "route",
        "gen_ai.tool.call.id": done[0].attributes["gen_ai.tool.call.id"],
    }
    everything = json.dumps([[s.name, dict(s.attributes)] for s in done])
    assert "Ada" not in everything and "5550100" not in everything and "open" not in everything


def test_without_a_tracer_provider_nothing_is_recorded_and_nothing_breaks(desk_of):
    desk = desk_of(lookup(), [say(ANSWER)])
    assert desk.receive(Inbound("+1", "hours?"))[-1].text == ANSWER
