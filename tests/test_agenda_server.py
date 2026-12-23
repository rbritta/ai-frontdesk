"""The reference agenda: the rules the contract asks of a server, and the contract over MCP."""

from __future__ import annotations

import io
import json

import pytest

from ai_frontdesk import AgendaError
from ai_frontdesk.agenda import Person, Service
from ai_frontdesk.agenda_server import PROTOCOLS, Server, load_settings, main

from conftest import CLINIC

ADA, BO = Person("whatsapp", "+1", "Ada Byron"), Person("whatsapp", "+2")
MARA, THEO = "Dr. Mara Quinn", "Dr. Theo Lund"


def test_the_services_are_the_settings(agenda):
    assert agenda.services() == [
        Service("First visit", 40),
        Service("Check-up and cleaning", 30),
        Service("Follow-up", 20),
        Service("Tooth extraction", 50),
    ]


def test_free_times_follow_the_hours_and_who_works_when(agenda):
    """It is Monday 09:00: Dr. Lund does not work on Mondays, and the past is not offered."""
    today = agenda.slots("First visit", "2026-03-02", "2026-03-02")
    assert {s.professional for s in today} == {MARA} and today[0].time == "09:30" and today[0].weekday == "Monday"
    assert "11:30" not in [s.time for s in today], "a 40-minute visit does not fit before the 12:00 break"
    tuesday = agenda.slots("First visit", "2026-03-03", "2026-03-03")
    assert [(s.time, s.professional) for s in tuesday[:2]] == [("08:00", MARA), ("08:00", THEO)]
    assert len(agenda.slots("First visit", "2026-03-03", "2026-03-20")) == 12, "one answer carries a dozen"
    assert [s.time for s in agenda.slots("First visit", "2026-03-03", "2026-03-03", after="17:00")] == ["17:00", "17:00"]
    assert [s.professional for s in agenda.slots("Follow-up", "2026-03-06", "2026-03-06")][:1] == [THEO], "Friday is Dr. Lund's"
    assert agenda.slots("First visit", "2026-03-08", "2026-03-08") == [], "closed on Sunday"
    assert agenda.slots("First visit", "2026-02-01", "2026-03-01") == [], "nothing in the past"
    assert agenda.slots("First visit", "2026-07-01", "2026-07-02") == [], "the agenda opens 60 days ahead"
    assert {s.professional for s in agenda.slots("First visit", "2026-03-03", "2026-03-03", professional=THEO)} == {THEO}


def test_what_the_agenda_refuses_to_look_up(agenda):
    with pytest.raises(AgendaError, match="no service called 'Whitening'; the services are: First visit"):
        agenda.slots("Whitening", "2026-03-03", "2026-03-03")
    with pytest.raises(AgendaError, match="Dr. Who does not do First visit here"):
        agenda.slots("First visit", "2026-03-03", "2026-03-03", professional="Dr. Who")
    with pytest.raises(AgendaError, match="'next tuesday' is not a date"):
        agenda.slots("First visit", "next tuesday", "2026-03-03")
    with pytest.raises(AgendaError, match="'5pm' is not a time"):
        agenda.slots("First visit", "2026-03-03", "2026-03-03", after="5pm")


def test_a_booked_time_is_no_longer_free(agenda):
    booked = agenda.book(ADA, "First visit", "2026-03-03", "08:00", MARA)
    assert (booked.id, booked.weekday, booked.minutes, booked.status) == ("A001", "Tuesday", 40, "booked")
    free = [(s.time, s.professional) for s in agenda.slots("First visit", "2026-03-03", "2026-03-03")]
    assert ("08:00", MARA) not in free and ("08:30", MARA) not in free and ("09:00", MARA) in free and ("08:00", THEO) in free
    with pytest.raises(AgendaError, match="no longer free"):
        agenda.book(BO, "Follow-up", "2026-03-03", "08:30", MARA)
    assert agenda.appointments(ADA) == [booked] and agenda.appointments(BO) == []


@pytest.mark.parametrize(
    "day, at, who, why",
    [
        ("2026-03-02", "08:00", MARA, "that time has passed"),
        ("2026-03-02", "10:00", THEO, "has no First visit starting at 10:00 on 2026-03-02"),
        ("2026-03-03", "08:10", MARA, "has no First visit starting at 08:10"),
        ("2026-03-03", "12:00", MARA, "has no First visit starting at 12:00"),
        ("2026-03-03", "17:30", MARA, "has no First visit starting at 17:30"),
        ("2026-03-03", "08:00", "Dr. Who", "does not do First visit here"),
        ("2026-09-01", "08:00", MARA, "open for the next 60 days only"),
        ("03/03/2026", "08:00", MARA, "is not a date"),
    ],
)
def test_only_a_time_the_agenda_would_offer_can_be_booked(agenda, day, at, who, why):
    with pytest.raises(AgendaError, match=why):
        agenda.book(ADA, "First visit", day, at, who)
    assert agenda.appointments(ADA) == []


@pytest.mark.parametrize("day, at", [("20260303", "08:00"), ("2026-03-03", "8:00"), ("2026-03-03", " 08:00 ")])
def test_the_same_time_written_another_way_is_the_same_time(agenda, day, at):
    booked = agenda.book(ADA, "First visit", day, at, MARA)
    assert (booked.date, booked.time) == ("2026-03-03", "08:00")
    with pytest.raises(AgendaError, match="no longer free"):
        agenda.book(BO, "First visit", "2026-03-03", "08:00", MARA)
    moved = agenda.move(ADA, booked.id, "20260304", "9:00", MARA)
    assert (moved.date, moved.time) == ("2026-03-04", "09:00")
    assert [(s.time, s.professional) for s in agenda.slots("First visit", "2026-03-04", "2026-03-04")].count(("09:00", MARA)) == 0


def test_a_person_reaches_only_their_own_appointments(agenda):
    booked = agenda.book(ADA, "First visit", "2026-03-03", "08:00", MARA)
    for attempt in (
        lambda: agenda.cancel(BO, booked.id),
        lambda: agenda.confirm(BO, booked.id),
        lambda: agenda.move(BO, booked.id, "2026-03-04", "08:00", MARA),
    ):
        with pytest.raises(AgendaError, match="this person has no appointment A001"):
            attempt()
    with pytest.raises(AgendaError, match="no appointment nonsense"):
        agenda.cancel(ADA, "nonsense")
    assert agenda.appointments(ADA) == [booked]


def test_moving_confirming_and_cancelling(agenda, clock):
    booked = agenda.book(ADA, "First visit", "2026-03-03", "08:00", MARA)
    assert agenda.confirm(ADA, "a001").status == "confirmed"
    moved = agenda.move(ADA, booked.id, "2026-03-03", "08:30", MARA)
    assert (moved.id, moved.time, moved.status) == ("A001", "08:30", "booked"), (
        "it may move onto its own old time, and is to be confirmed again"
    )
    other = agenda.book(BO, "First visit", "2026-03-04", "09:00", THEO)
    with pytest.raises(AgendaError, match="no longer free"):
        agenda.move(ADA, booked.id, "2026-03-04", "09:00", THEO)
    assert agenda.cancel(ADA, booked.id).status == "cancelled"
    assert agenda.appointments(ADA) == []
    with pytest.raises(AgendaError, match="no appointment A001"):
        agenda.cancel(ADA, booked.id)
    assert ("08:30", MARA) in [(s.time, s.professional) for s in agenda.slots("First visit", "2026-03-03", "2026-03-03")], (
        "a cancelled time is free again"
    )
    clock.advance(days=3)
    with pytest.raises(AgendaError, match="has already happened"):
        agenda.cancel(BO, other.id)


def test_settings_that_name_what_they_do_not_define_are_refused(tmp_path):
    text = (CLINIC / "agenda.toml").read_text(encoding="utf-8")
    bad = tmp_path / "agenda.toml"
    bad.write_text(
        text.replace('services = ["First visit", "Check-up and cleaning", "Follow-up"]', 'services = ["Whitening"]', 1), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="lists a service or a day"):
        load_settings(bad)
    bad.write_text(text.replace("sat = [", "sab = ["), encoding="utf-8")
    with pytest.raises(ValueError, match=r"\[hours\] takes the days"):
        load_settings(bad)
    assert load_settings(CLINIC / "agenda.toml").database == CLINIC / ".frontdesk" / "agenda.db"


EXAMPLE = (CLINIC / "agenda.toml").read_text(encoding="utf-8")


def test_a_database_named_to_the_command_that_cannot_be_opened_ends_it_with_a_sentence(tmp_path, capsys):
    path = tmp_path / "agenda.toml"
    path.write_text(EXAMPLE, encoding="utf-8")
    assert main([str(path), str(tmp_path)]) == 2
    assert capsys.readouterr().err == f"ai-frontdesk: {path}: the database {tmp_path} cannot be opened (unable to open database file)\n"
    assert main([str(path), str(path / "agenda.db")]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"ai-frontdesk: {path}: the database {path / 'agenda.db'} cannot be opened (") and err.count("\n") == 1
    assert "unable to open" not in err and "[" not in err.split("cannot be opened")[1], (
        "the folder could not be made: what the system says of that, in its words alone"
    )
    assert not (tmp_path / ".frontdesk").exists(), "and the one the settings name is not made instead"


@pytest.mark.parametrize(
    "written, said",
    [
        (None, "the settings file cannot be read (No such file or directory)"),
        ("timezone = ", "not a TOML file (Invalid value"),
        ('timezone = "America/New_York"\n', "the settings have no `hours`, `services`, `professionals`"),
        (EXAMPLE.replace("minutes = 40\n", ""), "in [[services]], `minutes` is missing"),
        (EXAMPLE.replace('name = "Dr. Theo Lund"\n', ""), "in [[professionals]], `name` is missing"),
        (EXAMPLE.replace("America/New_York", "Mars/Olympus"), "`timezone` is 'Mars/Olympus', which is no time zone"),
        (EXAMPLE.replace('"America/New_York"', "5"), "`timezone` is not written as the agenda reads it"),
        (
            EXAMPLE.replace("minutes = 40", 'minutes = "forty"'),
            "[[services]] is not written as the agenda reads it (`minutes` is 'forty': it",
        ),
        # what `int` would take, and is no number of minutes or of days
        (EXAMPLE.replace("minutes = 40", "minutes = true"), "(`minutes` is True: it is a whole number from 1 to 1440)"),
        (EXAMPLE.replace("minutes = 40", "minutes = 1.9"), "(`minutes` is 1.9: it is a whole number from 1 to 1440)"),
        (EXAMPLE.replace("minutes = 40", "minutes = 0"), "(`minutes` is 0: it is"),
        (EXAMPLE.replace("minutes = 40", "minutes = 1441"), "(`minutes` is 1441: it is"),
        (EXAMPLE.replace("days_ahead = 60", "days_ahead = 999999999"), "(`days_ahead` is 999999999: it is a whole number from 1 to 3650)"),
        (
            EXAMPLE.replace('sat = [["09:00", "13:00"]]', 'sat = ["9h", "13h"]'),
            "[hours] is not written as the agenda reads it (Invalid isoformat",
        ),
        (EXAMPLE.replace("days_ahead = 60", 'days_ahead = "two months"'), "`step_minutes`, `days_ahead` or `database` is not written as"),
        (EXAMPLE.replace("[hours]", "[opening]"), "the settings have no `hours`"),
        (
            EXAMPLE.replace('days = ["mon", "tue", "wed", "thu", "sat"]', 'days = ["mon", "sab"]'),
            "lists a service or a day the file does not define",
        ),
        (EXAMPLE.replace("sat = [", "sab = ["), "[hours] takes the days mon, tue"),
        (EXAMPLE.replace('sat = [["09:00", "13:00"]]', 'sat = "9-13"'), "[hours] is not written as the agenda reads it"),
        (
            EXAMPLE.replace("[hours]\n", 'hours = "9-18"\n[opening]\n'),
            "[hours] is not written as the agenda reads it ('str' object has no attribute",
        ),
        # settings that load and cannot be served: a day cut at every 0 minutes never ends
        (EXAMPLE.replace("step_minutes = 30", "step_minutes = 0"), "(`step_minutes` is 0: it is a whole number from 1 to 1440)"),
        (EXAMPLE.replace("step_minutes = 30", "step_minutes = -30"), "(`step_minutes` is -30: it is"),
        (EXAMPLE.replace("days_ahead = 60", "days_ahead = 0"), "(`days_ahead` is 0: it is a whole number from 1 to 3650)"),
        (EXAMPLE.replace("days_ahead = 60", "days_ahead = -5"), "(`days_ahead` is -5: it is"),
        # and a database that cannot be opened: under what is a file, and where there is a folder
        (EXAMPLE.replace(".frontdesk/agenda.db", "agenda.toml/agenda.db"), "agenda.db cannot be opened ("),
        (EXAMPLE.replace(".frontdesk/agenda.db", "."), " cannot be opened (unable to open database file)"),
    ],
)
def test_settings_that_are_missing_or_incomplete_end_the_server_with_a_sentence(tmp_path, capsys, written, said):
    """It is the first command of whoever tries the reference agenda, and the desk starts it by itself: each
    of these ended in a traceback, with the reason at its last line."""
    from ai_frontdesk import cli

    path = tmp_path / "agenda.toml"
    if written is not None:
        path.write_text(written, encoding="utf-8")
    for run in (lambda: main([str(path)]), lambda: cli.main(["agenda-server", "--config", str(path)])):
        assert run() == 2
        err = capsys.readouterr().err
        assert err.startswith(f"ai-frontdesk: {path}: ") and said in err, err
        assert err.count("\n") == 1 and "Traceback" not in err, err
    assert not (tmp_path / "agenda.db").exists() and not (tmp_path / ".frontdesk").exists(), (
        "no agenda is created for settings it cannot use"
    )


# --- the contract over MCP


def ask(server: Server, method: str, params: dict | None = None, mid: int = 1) -> dict:
    return server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def tool(server: Server, name: str, **arguments) -> dict:
    return ask(server, "tools/call", {"name": name, "arguments": arguments})["result"]


def test_the_server_speaks_the_protocol(agenda):
    server = Server(agenda, out=io.BytesIO())
    started = ask(server, "initialize", {"protocolVersion": "2025-03-26"})["result"]
    assert started["protocolVersion"] == "2025-03-26" and started["serverInfo"]["name"] == "ai-frontdesk-agenda"
    assert ask(server, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == PROTOCOLS[0]
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert ask(server, "ping")["result"] == {}
    names = [t["name"] for t in ask(server, "tools/list")["result"]["tools"]]
    assert names == [
        "list_services",
        "find_slots",
        "list_appointments",
        "list_agenda",
        "book_appointment",
        "cancel_appointment",
        "move_appointment",
        "confirm_appointment",
    ]
    assert ask(server, "resources/list")["error"] == {"code": -32601, "message": "not found: resources/list"}
    assert ask(server, "tools/call", {"name": "delete_everything", "arguments": {}})["error"]["code"] == -32601


def test_every_tool_of_the_contract_answers(agenda):
    server = Server(agenda, out=io.BytesIO())
    who = {"channel": "whatsapp", "address": "+1", "name": "Ada Byron"}
    assert tool(server, "list_services")["structuredContent"]["services"][0] == {"name": "First visit", "minutes": 40}
    slots = tool(
        server, "find_slots", **{"service": "First visit", "from": "2026-03-03", "to": "2026-03-03", "after": "17:00", "professional": THEO}
    )
    assert slots["structuredContent"] == {"slots": [{"date": "2026-03-03", "time": "17:00", "professional": THEO, "minutes": 40}]}
    assert json.loads(slots["content"][0]["text"]) == slots["structuredContent"], (
        "the text is the same answer, for a client that reads only text"
    )
    booked = tool(server, "book_appointment", person=who, service="First visit", date="2026-03-03", time="17:00", professional=THEO)[
        "structuredContent"
    ]["appointment"]
    assert booked == {
        "id": "A001",
        "date": "2026-03-03",
        "time": "17:00",
        "professional": THEO,
        "service": "First visit",
        "minutes": 40,
        "status": "booked",
    }
    assert tool(server, "list_appointments", person=who)["structuredContent"]["appointments"] == [booked]
    assert tool(server, "confirm_appointment", person=who, appointment="A001")["structuredContent"]["appointment"]["status"] == "confirmed"
    assert (
        tool(server, "move_appointment", person=who, appointment="A001", date="2026-03-04", time="08:00", professional=MARA)[
            "structuredContent"
        ]["appointment"]["date"]
        == "2026-03-04"
    )
    assert tool(server, "cancel_appointment", person=who, appointment="A001")["structuredContent"]["appointment"]["status"] == "cancelled"


def test_the_whole_agenda_and_a_persons_past(agenda, clock):
    server = Server(agenda, out=io.BytesIO())
    ask(server, "initialize", {"protocolVersion": "2025-06-18"})
    ada, bo = {"channel": "whatsapp", "address": "1", "name": "Ada Byron"}, {"channel": "whatsapp", "address": "2"}
    first = tool(
        server, "book_appointment", person=ada, service="Follow-up", date="2026-03-02", time="10:00", professional="Dr. Mara Quinn"
    )
    tool(server, "book_appointment", person=bo, service="Follow-up", date="2026-03-03", time="10:00", professional="Dr. Mara Quinn")
    tool(server, "cancel_appointment", person=bo, appointment="A002")
    held = tool(server, "list_agenda", **{"from": "2026-03-01", "to": "2026-03-31"})["structuredContent"]["appointments"]
    assert [(a["id"], a["status"], a["person"]) for a in held] == [("A001", "booked", ada), ("A002", "cancelled", bo)]
    assert tool(server, "list_agenda", **{"from": "2026-03-03", "to": "2026-03-03"})["structuredContent"]["appointments"][0]["id"] == "A002"
    assert tool(server, "list_agenda", **{"from": "soon", "to": "2026-03-03"})["isError"] is True

    clock.advance(days=2)
    assert agenda.mark("A001", "done").status == "done"
    with pytest.raises(AgendaError, match="marked done or missed"):
        agenda.mark("A001", "cancelled")
    assert tool(server, "list_appointments", person=ada)["structuredContent"]["appointments"] == []
    past = tool(server, "list_appointments", person=ada, **{"from": "2026-03-01"})["structuredContent"]["appointments"]
    assert past == [{**first["structuredContent"]["appointment"], "status": "done"}]


def test_a_refusal_is_a_tool_error_with_the_reason(agenda):
    server = Server(agenda, out=io.BytesIO())
    refused = tool(
        server,
        "book_appointment",
        person={"channel": "whatsapp", "address": "+1"},
        service="First visit",
        date="2020-01-01",
        time="08:00",
        professional=MARA,
    )
    assert refused == {"content": [{"type": "text", "text": "that time has passed"}], "isError": True}
    assert (
        tool(server, "list_appointments", person={"address": "+1"})["content"][0]["text"] == "`person` must say the channel and the address"
    )
    assert tool(server, "find_slots", service="First visit")["content"][0]["text"] == "`from` is missing"
    assert ask(server, "tools/call", {"name": "find_slots", "arguments": [1]})["result"]["isError"] is True


def test_an_older_client_gets_text_only(agenda):
    server = Server(agenda, out=io.BytesIO())
    ask(server, "initialize", {"protocolVersion": "2024-11-05"})
    assert "structuredContent" not in tool(server, "list_services")


def test_serving_lines_in_lines_out(agenda):
    out = io.BytesIO()
    lines = [
        b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
        b"\n",
        b"not json\n",
        b"[1, 2]\n",
        b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
        b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n',
    ]
    Server(agenda, out=out).serve(io.BytesIO(b"".join(lines)))
    answers = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [a.get("id") for a in answers] == [1, None, 2] and answers[1]["error"]["code"] == -32700


def test_a_bug_in_the_agenda_is_an_internal_error_and_the_server_goes_on(agenda, capsys):
    server = Server(agenda, out=io.BytesIO())
    agenda.services = lambda: 1 / 0
    assert ask(server, "tools/call", {"name": "list_services"})["error"] == {
        "code": -32603,
        "message": "internal error (ZeroDivisionError)",
    }
    assert "ZeroDivisionError" in capsys.readouterr().err
    assert ask(server, "ping")["result"] == {}


def test_the_command_wants_the_settings(capsys):
    assert main([]) == 2 and "usage:" in capsys.readouterr().err
