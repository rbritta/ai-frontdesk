"""The report: counted from what the store recorded, and the spans a turn leaves."""

from __future__ import annotations

import contextlib
import dataclasses
import functools
import json
import shutil
import sqlite3

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from ai_frontdesk import Frontdesk, Inbound, Store, Usage, cli, load_config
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


def test_turns_that_limits_held_back_from_the_model_stand_out(desk_of, config):
    """The first sign of a number that writes on and on, or of a day that cost more than it was meant to."""
    capped = dataclasses.replace(config, limits=dataclasses.replace(config.limits, person_turns_hour=1))
    desk = desk_of(lookup(), [say(ANSWER)], config=capped)
    desk.receive(Inbound("+1", "hours?"))
    desk.receive(Inbound("+1", "hours??"))
    r = report(desk.store)
    assert r["limited"] == 1 and r["without_a_person"]["conversations"] == 0
    assert "Turns in which [limits] held the model back, and a person was called: 1." in render(r)
    plain = desk_of(lookup(), [say(ANSWER)])
    plain.receive(Inbound("+1", "hours?"))
    assert "Tokens:" in render(report(plain.store)) and "held the model back" not in render(report(plain.store)), "said when it happened"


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


def test_a_command_that_reads_the_store_does_not_make_one(tmp_path, clock, capsys):
    """In a folder where the desk never ran, `report` said "No turn on record." and left a store behind, and so
    did `corrections`, `export` and `forget`: a deployment in the wrong folder read as one nobody had written to."""
    folder = shutil.copytree(CLINIC, tmp_path / "clinic", ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    config = load_config(folder)
    for command in (["report"], ["report", "--json"], ["corrections"], ["export", "1"], ["forget", "1"], ["forget", "1", "--yes"]):
        assert main([*command, "--config", str(folder)]) == 1, command
        said = capsys.readouterr()
        assert said.out == "" and said.err == f"ai-frontdesk: there is no store at {config.store}: the desk has not run here\n"
    assert not config.store.parent.exists(), "and none was made"
    # a store nobody has written to is one: nothing is on record, and each command says so in its own way
    Store(config.store, clock).close()
    assert main(["report", "--config", str(folder)]) == 0 and capsys.readouterr().out == "No turn on record.\n"
    assert main(["corrections", "--config", str(folder)]) == 0 and capsys.readouterr().out == ""
    for command in ("export", "forget"):
        assert main([command, "1", "--config", str(folder)]) == 1 and capsys.readouterr().err == "ai-frontdesk: the store has no #1\n"


def test_a_store_in_use_or_not_there_is_not_called_another_database(tmp_path, monkeypatch):
    """Whoever opens it next says what is wrong with it; asking makes no file and waits for nobody."""
    path = tmp_path / "desk.db"
    assert cli._other(path) is None and not path.exists()
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE people (id INTEGER PRIMARY KEY)")
        assert cli._other(path) == "it is another SQLite database, with none of the desk's tables"
        monkeypatch.setattr(cli.sqlite3, "connect", functools.partial(sqlite3.connect, timeout=0))
        db.execute("PRAGMA locking_mode = EXCLUSIVE")
        db.execute("BEGIN EXCLUSIVE")
        assert cli._other(path) is None, "locked: nothing is known of it"


def test_what_is_where_the_store_goes_and_is_not_one_is_said_in_a_line(tmp_path, capsys, monkeypatch):
    """A folder where the store goes is no store, and neither is a file SQLite did not write. Opened, the first
    is "unable to open database file" and the second "file is not a database", and each was a traceback."""
    folder = shutil.copytree(CLINIC, tmp_path / "clinic", ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    config = load_config(folder)
    reads = (["report"], ["report", "--json"], ["corrections"], ["export", "1"], ["forget", "1"], ["forget", "1", "--yes"])
    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", lambda config: ScriptedModel())
    monkeypatch.setattr("builtins.input", lambda prompt="": "/quit")
    config.store.mkdir(parents=True)
    for command in reads:
        assert main([*command, "--config", str(folder)]) == 1, command
        said = capsys.readouterr()
        assert said.out == "" and said.err == f"ai-frontdesk: there is no store at {config.store}: the desk has not run here\n"
    # the desk makes its store where there is none, and makes none over a folder
    assert main(["chat", "--config", str(folder)]) == 1
    assert capsys.readouterr().err == f"ai-frontdesk: what is at {config.store} is not a store: it is a folder\n"
    config.store.rmdir()
    note = "a note someone left where the store goes\n"
    config.store.write_text(note, encoding="utf-8")
    for command in (*reads, ["chat"]):
        assert main([*command, "--config", str(folder)]) == 1, command
        said = capsys.readouterr()
        assert said.out == "" and said.err == f"ai-frontdesk: what is at {config.store} is not a store: SQLite did not write that file\n"
    assert config.store.read_text(encoding="utf-8") == note and not (folder / ".recall").exists(), "nothing was opened"
    # another program's database, or the agenda's: SQLite wrote it, and it is not the desk's to write in
    config.store.unlink()
    with contextlib.closing(sqlite3.connect(config.store)) as db:
        db.execute("CREATE TABLE people (id INTEGER PRIMARY KEY)")
    kept = config.store.read_bytes()
    for command in (*reads, ["chat"]):
        assert main([*command, "--config", str(folder)]) == 1, command
        said = capsys.readouterr()
        assert said.out == "" and said.err == (
            f"ai-frontdesk: what is at {config.store} is not a store: it is another SQLite database, with none of the desk's tables\n"
        )
    assert config.store.read_bytes() == kept
    # and one that begins as SQLite's files do, and is damaged after it
    config.store.write_bytes(kept[:100] + b"\xff" * (len(kept) - 100))
    for command in (*reads, ["chat"]):
        assert main([*command, "--config", str(folder)]) == 1, command
        said = capsys.readouterr()
        assert said.out == "" and said.err == (
            f"ai-frontdesk: what is at {config.store} is not a store: SQLite cannot read it (database disk image is malformed)\n"
        )
    # one SQLite made and nothing wrote a table in is a store nobody has written to
    config.store.unlink()
    with contextlib.closing(sqlite3.connect(config.store)) as db:
        db.execute("PRAGMA user_version = 1")
    assert config.store.stat().st_size > 0
    assert main(["report", "--config", str(folder)]) == 0 and capsys.readouterr().out == "No turn on record.\n"
    # and so is a file with nothing in it: SQLite reads it so, and so does the desk
    config.store.write_bytes(b"")
    assert main(["report", "--config", str(folder)]) == 0 and capsys.readouterr().out == "No turn on record.\n"
    assert main(["chat", "--config", str(folder)]) == 0 and capsys.readouterr().err == ""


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


def test_a_turns_span_says_the_mode_the_turn_ended_in_not_the_last_subjects(config, clock):
    """Routed to a subject in `draft` and then to one the agent answers alone, the turn drafts: the span says so."""
    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    model = ScriptedModel([call("route", subject="information"), call("route", subject="other")], [say(ANSWER)])
    drafting = with_mode(config, "information", "draft")
    with Store(":memory:", clock) as store:
        Frontdesk(drafting, model, store=store, clock=clock, tracer_provider=provider).receive(Inbound("+15550100", "hours?"))
    (turn,) = [s for s in spans.get_finished_spans() if s.name == "frontdesk.turn"]
    assert (turn.attributes["frontdesk.outcome"], turn.attributes["frontdesk.subject"]) == ("drafted", "other")
    assert turn.attributes["frontdesk.mode"] == "draft"


def test_without_a_tracer_provider_nothing_is_recorded_and_nothing_breaks(desk_of):
    desk = desk_of(lookup(), [say(ANSWER)])
    assert desk.receive(Inbound("+1", "hours?"))[-1].text == ANSWER


def test_appointments_and_new_people_are_counted(desk_of, agenda, clock):
    from ai_frontdesk.agenda import Person

    tuesday = dict(service="First visit", date="2026-03-03", time="16:00", professional="Dr. Mara Quinn")
    desk = desk_of(
        [call("route", subject="scheduling"), call("find_times", service="First visit", from_date="2026-03-03", after_time="16:00")],
        [say("I have Tuesday at 16:00 or 16:30 with Dr. Mara Quinn.")],
        [call("route", subject="scheduling"), call("book_appointment", **tuesday)],
        [say("A first visit with Dr. Mara Quinn on Tuesday, 2026-03-03, at 16:00. Shall I book it?")],
        [call("route", subject="scheduling"), call("book_appointment", **tuesday)],
        [say("Booked: Tuesday, 2026-03-03, at 16:00 with Dr. Mara Quinn.")],
        agenda=agenda,
    )
    desk.store.save_registration(
        desk.store.contact("console", "+1").id, {"full_name": "Ada Byron", "birth_date": "1990-05-17", "reason": "a check-up"}
    )
    for text in ("a first visit tomorrow, late afternoon?", "16:00 please", "yes"):
        desk.receive(Inbound("+1", text))
    bo = Person("console", "+2", "Bo Li")
    desk.store.contact(bo.channel, bo.address, bo.name)
    desk.store.log(2, "in", "can I book a follow-up?")
    desk.store.save_registration(2, {"full_name": "Bo Li"})
    theirs = agenda.book(bo, "Follow-up", "2026-03-03", "09:00", "Dr. Theo Lund")
    # someone the desk only saw in the agenda, or wrote to first, did not write
    desk.store.contact("console", "+3")
    desk.tick()
    clock.advance(hours=34)  # Tuesday, 19:00
    agenda.mark("A001", "done")
    agenda.mark(theirs.id, "missed")
    desk.tick()

    r = report(desk.store, None, desk.config)
    assert r["appointments"] == {
        "by_the_agent": {"booked": 1, "moved": 0, "cancelled": 0, "confirmed": 0},
        "attended": 1,
        "missed": 1,
        "missed_share": 0.5,
    }
    assert r["new_people"] == {"wrote": 2, "registered": 1, "booked_by_the_agent": 1, "booked_by_the_team": 1, "attended": 1}, (
        "Bo was booked by the team, and has half a record"
    )
    text = render(r)
    assert "In the agenda the agent booked 1, moved 0, cancelled 0 and confirmed 0." in text
    assert "Appointments the desk saw end: 1 attended, 1 missed (50% missed)." in text
    assert "New people: 2 wrote, 1 registered, 1 booked by the agent and 1 by the team, 1 attended." in text

    assert report(desk.store)["new_people"]["registered"] == 2, "without the configuration, anyone with something on record"
    later = report(desk.store, "2027-01-01", desk.config)
    assert later["new_people"] == {"wrote": 0, "registered": 0, "booked_by_the_agent": 0, "booked_by_the_team": 0, "attended": 0}
    assert later["appointments"]["missed_share"] is None and not any(later["appointments"]["by_the_agent"].values())


def test_since_is_a_date_where_the_business_is(tmp_path, clock, capsys):
    folder = shutil.copytree(CLINIC, tmp_path / "clinic", ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    config = load_config(folder)
    clock.advance(hours=12)  # Monday, 21:00 in New York: already Tuesday in UTC
    with Store(config.store, clock) as store:
        Frontdesk(config, ScriptedModel(lookup(), [say(ANSWER)]), store=store, knowledge=Shelf(HOURS), clock=clock).receive(
            Inbound("+1", "hours?")
        )
    assert main(["report", "--config", str(folder), "--json", "--since", "2026-03-03"]) == 0
    assert json.loads(capsys.readouterr().out)["subjects"] == {}, "Monday evening is Monday"
    assert main(["report", "--config", str(folder), "--json", "--since", "2026-03-02"]) == 0
    assert json.loads(capsys.readouterr().out)["subjects"]["information"]["outcomes"] == {"answered": 1}
    for wrong in ("yesterday", "2026-3-2x", "03/02/2026"):
        assert main(["report", "--config", str(folder), "--since", wrong]) == 2
        assert "--since is a date, YYYY-MM-DD" in capsys.readouterr().err
