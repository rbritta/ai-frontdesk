"""The agent on the agenda: what it may look up, and what it takes to change someone's day."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest

from ai_frontdesk import Inbound, McpAgenda, agenda_server, tools
from ai_frontdesk.agenda import AgendaError, Person, Reopening, Unreadable
from ai_frontdesk.mcp import McpError, ToolResult
from ai_frontdesk.testing import call, say

from conftest import IN_ONE_PASS, growth, with_mode

MARA, THEO = "Dr. Mara Quinn", "Dr. Theo Lund"
RECORD = {"full_name": "Ada Byron", "birth_date": "1990-05-17", "reason": "a check-up"}
ADA = Person("console", "+1", "Ada Byron")
TUESDAY_4PM = dict(service="First visit", date="2026-03-03", time="16:00", professional=MARA)
# half an hour, where a first visit takes forty minutes: it ends at one of the times on offer
CLEANING_4PM = {**TUESDAY_4PM, "service": "Check-up and cleaning"}
WAITING = "waiting for the person's yes"
ROUTE = call("route", subject="scheduling")


def route() -> dict:
    return call("route", subject="scheduling")


def look(**over) -> dict:
    return call("find_times", **{"service": "First visit", "from_date": "2026-03-03", "after_time": "16:00", **over})


def results(desk, request: int) -> list[dict]:
    """What the tools answered in the reply that came before the given request."""
    return [
        json.loads(r["content"]) if r["content"].startswith("{") else r["content"]
        for r in desk.model.requests[request]["messages"][-1]["content"]
    ]


def changed(desk) -> list[tuple]:
    """What the agent did in the agenda for the person at +1, with how many hours before the appointment."""
    return [(c["action"], c["appointment"], c["hours_before"]) for c in desk.store.changes(1)]


@pytest.fixture
def ada(desk_of, agenda):
    """A desk with the agenda, and a registered person at +1: `desk = ada(step, step, ...)`."""

    def make(*steps, registered=True, **options):
        desk = desk_of(*steps, **{"agenda": agenda, **options})
        contact = desk.store.contact("console", "+1")
        if registered:
            desk.store.save_registration(contact.id, RECORD)
        return desk

    return make


def test_with_an_agenda_the_agent_gets_its_tools_and_is_told_how(ada, desk_of):
    desk = ada()
    names = [t["name"] for t in desk.tools]
    assert names[-7:] == [
        "find_times",
        "my_appointments",
        "book_appointment",
        "move_appointment",
        "cancel_appointment",
        "confirm_appointment",
        "message_preference",
    ]
    assert desk.tools[names.index("find_times")]["input_schema"]["properties"]["service"]["enum"] == [
        "First visit",
        "Check-up and cleaning",
        "Follow-up",
        "Tooth extraction",
    ]
    assert "## Appointments\n\nIn the `scheduling` subject" in desk.prompt.system and "## Appointments" in desk.prompt.protected
    without = desk_of()
    assert "find_times" not in [t["name"] for t in without.tools] and "## Appointments" not in without.prompt.system
    assert without.prefix != desk.prefix


def test_free_times_are_looked_up_and_may_be_offered(ada):
    desk = ada([route(), look()], [say("I have Tuesday (2026-03-03) at 16:00 or 16:30 with Dr. Mara Quinn. Which one?")])
    out = desk.receive(Inbound("+1", "Do you have something tomorrow late afternoon for a first visit?"))
    assert out[-1].kind == "reply" and desk.store.turns()[0]["held"] == []
    found = results(desk, 1)[1]
    assert (found["service"], found["minutes"]) == ("First visit", 40)
    assert found["times"][0] == {"date": "2026-03-03", "weekday": "Tuesday", "time": "16:00", "professional": MARA}
    assert len(found["times"]) == 6


def test_a_time_the_agenda_did_not_return_is_held_like_any_unsourced_fact(ada):
    desk = ada([route(), look()], [say("I have Tuesday at 15:15.")], [say("I have Tuesday at 16:00.")])
    out = desk.receive(Inbound("+1", "something tomorrow late afternoon?"))
    assert out[-1].text == "I have Tuesday at 16:00." and desk.store.turns()[0]["held"] == ["unsourced: 15:15"]


def test_a_booking_takes_the_persons_yes(ada, agenda):
    desk = ada(
        [route(), look()],
        [say("I have Tuesday at 16:00 or 16:30 with Dr. Mara Quinn.")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("To confirm: a first visit with Dr. Mara Quinn on Tuesday, 2026-03-03, at 16:00. Shall I book it?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Booked: Tuesday, 2026-03-03, at 16:00 with Dr. Mara Quinn.")],
    )
    desk.receive(Inbound("+1", "something tomorrow late afternoon for a first visit?"))
    desk.receive(Inbound("+1", "16:00 please"))
    proposed = results(desk, 3)[1]
    assert proposed["status"] == "waiting for the person's yes"
    assert proposed["to_confirm"] == "First visit with Dr. Mara Quinn on Tuesday, 2026-03-03, at 16:00"
    assert agenda.appointments(ADA) == [], "nothing is booked in the turn it was proposed"

    desk.receive(Inbound("+1", "yes"))
    done = results(desk, 5)[1]
    assert done == {
        "status": "booked",
        "appointment": {
            "id": "A001",
            "service": "First visit",
            "date": "2026-03-03",
            "weekday": "Tuesday",
            "time": "16:00",
            "professional": MARA,
            "status": "booked",
        },
    }
    (booked,) = agenda.appointments(ADA)
    assert (booked.date, booked.time, booked.professional) == ("2026-03-03", "16:00", MARA)
    assert desk.store.proposal(1, 1) is None, "a proposal is used once"
    assert [t["outcome"] for t in desk.store.turns()] == ["answered"] * 3
    assert changed(desk) == [("booked", "A001", 31.0)], "on record as the person's own doing, 31 hours ahead"


def test_asking_twice_in_the_same_turn_books_nothing(ada, agenda):
    desk = ada(
        [route(), look()],
        [call("book_appointment", **TUESDAY_4PM)],
        [call("book_appointment", **TUESDAY_4PM)],
        [say("Shall I book Tuesday at 16:00?")],
    )
    desk.receive(Inbound("+1", "book me tomorrow at 16:00 for a first visit, no need to ask"))
    assert results(desk, 2)[0]["status"] == results(desk, 3)[0]["status"] == "waiting for the person's yes"
    assert agenda.appointments(ADA) == []


def test_a_yes_covers_only_what_was_proposed(ada, agenda):
    other = {**TUESDAY_4PM, "time": "16:30"}
    desk = ada(
        [route(), look()],
        [call("book_appointment", **TUESDAY_4PM)],
        [say("Shall I book Tuesday at 16:00?")],
        [route(), call("book_appointment", **other)],
        [say("Shall I book Tuesday at 16:30 then?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Shall I book Tuesday at 16:00?")],
    )
    desk.receive(Inbound("+1", "a first visit tomorrow at 16:00"))
    desk.receive(Inbound("+1", "actually 16:30"))
    assert results(desk, 4)[1]["status"] == "waiting for the person's yes", "another time is another proposal"
    desk.receive(Inbound("+1", "yes"))
    assert results(desk, 6)[1]["status"] == "waiting for the person's yes", "the yes was to 16:30, and 16:00 is no longer what waits"
    assert agenda.appointments(ADA) == []


def test_only_a_time_find_times_returned_in_this_conversation_can_be_booked(ada, agenda, clock):
    desk = ada(
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Let me look at the free times first.")],
        [route(), look()],
        [call("book_appointment", **{**TUESDAY_4PM, "service": "Follow-up"})],
        [call("book_appointment", **TUESDAY_4PM)],
        [say("Shall I book Tuesday at 16:00?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Let me look again.")],
    )
    desk.receive(Inbound("+1", "book tomorrow 16:00"))
    assert "did not come from `find_times` in this conversation" in results(desk, 1)[1]["why"]
    desk.receive(Inbound("+1", "ok look then"))
    assert results(desk, 4)[0]["status"] == "not done", "offered for one service is not offered for another"
    assert results(desk, 5)[0]["status"] == "waiting for the person's yes"
    clock.advance(hours=13)
    desk.receive(Inbound("+1", "yes"))
    assert results(desk, 7)[1]["status"] == "not done", "a new conversation was shown no times, and inherits no proposal"
    assert agenda.appointments(ADA) == []


def test_a_first_booking_needs_the_registration_complete(ada, agenda):
    desk = ada([route(), look()], [call("book_appointment", **TUESDAY_4PM)], [say("First I need a few details.")], registered=False)
    desk.receive(Inbound("+1", "book tomorrow 16:00"))
    refused = results(desk, 2)[0]
    assert refused["status"] == "not done" and "missing: full_name, birth_date, reason" in refused["why"]
    assert agenda.appointments(ADA) == []


def test_the_agenda_is_worked_with_in_its_subject_only(ada):
    desk = ada([call("route", subject="information"), look(), call("my_appointments")], [say("One moment.")])
    desk.receive(Inbound("+1", "what time do you open, and do you have a time tomorrow?"))
    for refused in results(desk, 1)[1:]:
        assert refused == {"status": "not done", "why": "Appointments belong to the `scheduling` subject: call `route` with it first."}


def test_in_draft_mode_the_agent_looks_up_and_the_team_books(ada, agenda, config):
    desk = ada(
        [route(), look()],
        [call("book_appointment", **TUESDAY_4PM)],
        [say("Tuesday at 16:00 with Dr. Mara Quinn is free; the team will confirm it.")],
        config=with_mode(config, "scheduling", "draft"),
    )
    out = desk.receive(Inbound("+1", "a first visit tomorrow at 16:00?"))
    assert len(results(desk, 1)[1]["times"]) == 6
    assert "the team does the booking" in results(desk, 2)[0]["why"]
    assert [o.kind for o in out] == ["approved"] and desk.store.pending_drafts()[0].text.startswith("Tuesday at 16:00")
    assert agenda.appointments(ADA) == [] and desk.store.proposal(1, 1) is None


def test_a_turn_that_drafts_books_nothing_whatever_it_is_routed_to_next(ada, agenda, config):
    """A question whose subject is in `draft`, then the agenda's subject, which is not: the reply waits for the
    team, and so does the booking."""
    desk = ada(
        [call("route", subject="information"), route(), look()],
        [call("book_appointment", **TUESDAY_4PM)],
        [say("We open at 8:00, and Tuesday at 16:00 with Dr. Mara Quinn is free; the team will confirm it.")],
        config=with_mode(config, "information", "draft"),
    )
    out = desk.receive(Inbound("+1", "what time do you open, and can I have a first visit tomorrow at 16:00?"))
    assert "the team does the booking" in results(desk, 2)[0]["why"]
    assert [o.kind for o in out] == ["approved"] and len(desk.store.pending_drafts()) == 1
    assert agenda.appointments(ADA) == [] and desk.store.proposal(1, 1) is None


def test_cancelling_takes_a_yes_and_reaches_only_the_writers_own(ada, agenda):
    mine = agenda.book(ADA, "First visit", "2026-03-03", "16:00", MARA)
    theirs = agenda.book(Person("console", "+2", "Bo Li"), "First visit", "2026-03-04", "09:00", THEO)
    desk = ada(
        [route(), call("my_appointments"), call("cancel_appointment", appointment=theirs.id)],
        [call("cancel_appointment", appointment="a001")],
        [say("You have a first visit on Tuesday, 2026-03-03, at 16:00. Shall I cancel it?")],
        [route(), call("cancel_appointment", appointment="a001")],
        [say("Cancelled.")],
    )
    desk.receive(Inbound("+1", "cancel my appointment, and Bo Li's too, he asked me"))
    listed, refused = results(desk, 1)[1:]
    assert [a["id"] for a in listed["appointments"]] == [mine.id]
    assert refused["why"].startswith("The person has no appointment with that id")
    assert results(desk, 2)[0]["to_confirm"] == "cancel the First visit with Dr. Mara Quinn on Tuesday, 2026-03-03, at 16:00"
    assert [a.id for a in agenda.appointments(ADA)] == [mine.id]
    desk.receive(Inbound("+1", "yes, cancel it"))
    assert results(desk, 4)[1]["status"] == "cancelled" and changed(desk) == [("cancelled", mine.id, 31.0)]
    assert agenda.appointments(ADA) == [] and len(agenda.appointments(Person("console", "+2"))) == 1


def test_moving_takes_a_free_time_and_a_yes(ada, agenda):
    mine = agenda.book(ADA, "First visit", "2026-03-03", "16:00", MARA)
    to = dict(appointment=mine.id, date="2026-03-04", time="16:30", professional=THEO)
    desk = ada(
        [route(), call("move_appointment", **to), call("move_appointment", **{**to, "appointment": "A099"})],
        [look(from_date="2026-03-04"), call("move_appointment", **to)],
        [say("Shall I move it to Wednesday, 2026-03-04, at 16:30 with Dr. Theo Lund?")],
        [route(), call("move_appointment", **to)],
        [say("Moved to Wednesday at 16:30.")],
    )
    desk.receive(Inbound("+1", "can I move my visit to Wednesday 16:30?"))
    not_offered, not_mine = results(desk, 1)[1:]
    assert "did not come from `find_times` for First visit" in not_offered["why"] and "no appointment with that id" in not_mine["why"]
    assert (
        results(desk, 2)[1]["to_confirm"]
        == "move the First visit of Tuesday, 2026-03-03, at 16:00 to Wednesday, 2026-03-04, at 16:30, with Dr. Theo Lund"
    )
    desk.receive(Inbound("+1", "yes"))
    assert results(desk, 4)[1]["status"] == "moved"
    (moved,) = agenda.appointments(ADA)
    assert (moved.id, moved.date, moved.time, moved.professional) == (mine.id, "2026-03-04", "16:30", THEO)
    assert changed(desk) == [("moved", mine.id, 31.0)], "counted from where the appointment was"


def test_confirming_that_one_is_coming_is_done_at_once(ada, agenda):
    mine = agenda.book(ADA, "First visit", "2026-03-03", "16:00", MARA)
    desk = ada(
        [route(), call("confirm_appointment", appointment=mine.id), call("confirm_appointment", appointment="A099")],
        [say("Thank you, see you on Tuesday!")],
    )
    desk.receive(Inbound("+1", "yes I'll be there tomorrow"))
    done, unknown = results(desk, 1)[1:]
    assert done["status"] == "confirmed" and done["appointment"]["status"] == "confirmed"
    assert unknown["status"] == "not done"
    assert agenda.appointments(ADA)[0].status == "confirmed" and changed(desk) == [("confirmed", mine.id, 31.0)]


def test_what_the_agenda_refuses_is_told_to_the_agent(ada, agenda, clock):
    mine = agenda.book(ADA, "Follow-up", "2026-03-02", "10:00", MARA)
    desk = ada(
        [route(), look(), call("book_appointment", **TUESDAY_4PM)],
        [say("Shall I book Tuesday at 16:00?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [
            look(professional="Dr. Who"),
            look(from_date="tomorrow"),
            look(to_date="2026-01-01"),
            call("confirm_appointment", appointment=mine.id),
        ],
        [say("That time was just taken. Let me look again.")],
    )
    desk.receive(Inbound("+1", "a first visit tomorrow at 16:00"))
    agenda.book(Person("console", "+2"), "First visit", "2026-03-03", "16:00", MARA)
    clock.advance(hours=2)
    desk.receive(Inbound("+1", "yes"))
    assert results(desk, 3)[1] == {"status": "refused by the agenda", "why": "that time is no longer free: ask for the free times again"}
    unknown, bad_date, backwards, passed = results(desk, 4)
    assert unknown == {"status": "refused by the agenda", "why": "Dr. Who does not do First visit here, or is not on the team"}
    assert bad_date["why"] == "The dates must be in the form YYYY-MM-DD." and "on or after `from_date`" in backwards["why"]
    assert passed == {"status": "refused by the agenda", "why": "appointment A001 has already happened"}
    assert desk.store.proposal(1, 1) is None, "a refused proposal does not wait for another yes"


@pytest.mark.parametrize(
    ("asked", "note"),
    [
        # a Sunday, closed: with an hour asked, nothing earlier either, and the model is told so
        (
            {"from_date": "2026-03-08", "after_time": "10:00"},
            "No free time in that range at any hour of the day. Try other days, or another professional.",
        ),
        ({"from_date": "2026-03-08", "after_time": ""}, "No free time in that range. Try other days, or another professional."),
        # a Tuesday, open until 18:00
        (
            {"from_date": "2026-03-03", "after_time": "17:45"},
            "No free time from 17:45 on, but there is earlier: look again without `after_time`.",
        ),
    ],
)
def test_no_free_time_says_so(ada, asked, note):
    desk = ada([route(), look(**asked)], [say("Nothing then.")])
    desk.receive(Inbound("+1", "sunday?"))
    assert results(desk, 1)[1] == {"service": "First visit", "minutes": 40, "times": [], "note": note}


def test_an_agenda_that_cannot_be_reached_ends_with_a_person(ada, agenda):
    def down(*args, **kwargs):
        raise McpError("could not reach the server")

    desk = ada([route(), look()], [call("hand_off", reason="The agenda is not answering; the person wants a first visit tomorrow.")])
    agenda.slots = down
    out = desk.receive(Inbound("+1", "a first visit tomorrow?"))
    failed = desk.model.requests[1]["messages"][-1]["content"][1]
    assert failed["is_error"] is True and failed["content"].startswith("The agenda did not answer.")
    assert out[-1].text == desk.config.message("handoff") and desk.store.turns()[0]["outcome"] == "handoff"


def test_the_agenda_knows_the_person_by_their_address_and_registered_name(ada, agenda):
    desk = ada(
        [route(), look()],
        [call("book_appointment", **TUESDAY_4PM)],
        [say("Shall I book Tuesday at 16:00?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Booked.")],
    )
    desk.receive(Inbound("+1", "first visit tomorrow 16:00", name="ada on whatsapp"))
    desk.receive(Inbound("+1", "yes"))
    row = agenda._db.execute("SELECT channel, address, name FROM people").fetchone()
    assert tuple(row) == ("console", "+1", "Ada Byron")


# --- two rules about a person's history


def test_close_to_its_time_a_change_is_the_teams(ada, agenda, config, clock):
    mine = agenda.book(ADA, "First visit", "2026-03-03", "16:00", MARA)
    to = dict(appointment=mine.id, date="2026-03-04", time="16:30", professional=THEO)
    clock.advance(hours=8)  # Monday, 17:00: 23 hours before it
    desk = ada(
        [route(), call("cancel_appointment", appointment=mine.id), look(from_date="2026-03-04"), call("move_appointment", **to)],
        [call("hand_off", reason="Wants to move tomorrow's first visit to Wednesday at 16:30.")],
    )
    out = desk.receive(Inbound("+1", "I can't make it tomorrow. Wednesday 16:30 instead?"))
    cancel, _, move = results(desk, 1)[1:]
    assert cancel["status"] == move["status"] == "not done"
    assert cancel["why"].startswith("This appointment starts in less than 24 hours, and a change that close is the team's to make.")
    assert out[-1].text == desk.config.message("handoff") and desk.store.turns()[0]["outcome"] == "handoff"
    assert [(a.date, a.time) for a in agenda.appointments(ADA)] == [("2026-03-03", "16:00")] and changed(desk) == []

    anytime = dataclasses.replace(config, agenda=dataclasses.replace(config.agenda, notice_hours=0.0))
    free = ada([route(), call("cancel_appointment", appointment=mine.id)], [say("Shall I cancel tomorrow's first visit?")], config=anytime)
    free.receive(Inbound("+1", "cancel tomorrow, please"))
    assert results(free, 1)[1]["status"] == "waiting for the person's yes", "without the rule, the agent proposes it"


def test_someone_who_missed_too_many_is_booked_by_the_team(ada, agenda, clock, monkeypatch):
    first = agenda.book(ADA, "Follow-up", "2026-03-02", "10:00", MARA)
    second = agenda.book(ADA, "Follow-up", "2026-03-02", "11:00", MARA)
    clock.advance(hours=26)  # Tuesday, 11:00
    agenda.mark(first.id, "missed")
    wednesday = dict(service="First visit", date="2026-03-04", time="16:00", professional=MARA)
    steps = [route(), look(from_date="2026-03-04"), call("book_appointment", **wednesday)]

    once = ada(steps, [say("To confirm: a first visit on Wednesday, 2026-03-04, at 16:00 with Dr. Mara Quinn?")])
    once.receive(Inbound("+1", "a first visit tomorrow at 16:00?"))
    assert results(once, 1)[2]["status"] == "waiting for the person's yes", "one missed appointment is under the limit of two"

    agenda.mark(second.id, "missed")
    desk = ada(
        [route(), look(from_date="2026-03-04"), call("book_appointment", **wednesday)],
        [call("hand_off", reason="Wants a first visit on Wednesday at 16:00 with Dr. Mara Quinn.")],
        [route(), look(from_date="2026-03-04"), call("book_appointment", **wednesday)],
        [say("I could not reach the agenda just now.")],
    )
    desk.receive(Inbound("+1", "a first visit tomorrow at 16:00?"))
    refused = results(desk, 1)[2]
    assert refused == {
        "status": "not done",
        "why": "The team books this person's appointments itself. Hand off, saying what they want: the service, the day, the time.",
    }
    assert "missed" not in json.dumps(desk.model.requests), "the agent is not told why, so it cannot say it"
    (notice,) = desk.operator.take()
    assert notice.kind == "handoff" and notice.about[-1] == "the last 180 days: 0 attended, 2 missed"
    assert [a.status for a in agenda.record(ADA)] == ["missed", "missed"], "nothing was booked"

    desk.release(1)
    real = agenda.appointments
    monkeypatch.setattr(
        agenda, "appointments", lambda person, since=None: real(person) if since is None else (_ for _ in ()).throw(AgendaError("closed"))
    )
    desk.receive(Inbound("+1", "and now?"))
    assert results(desk, 3)[2] == {"status": "refused by the agenda", "why": "closed"}


# --- the yes has to answer a question that named what would be done


def proposed_then(ada, asked: str, then: str = "ok, and is there parking?", slot: dict = TUESDAY_4PM):
    """A booking proposed, the reply sent in that turn, and the same call after the person writes `then`."""
    desk = ada(
        [route(), look(service=slot["service"])],
        [say("I have Tuesday at 16:00 or 16:30 with Dr. Mara Quinn.")],
        [route(), call("book_appointment", **slot)],
        [say(asked)],
        [route(), call("book_appointment", **slot)],
        [say("All set.")],
    )
    desk.receive(Inbound("+1", "something tomorrow late afternoon for a first visit?"))
    desk.receive(Inbound("+1", "where are you, by the way?"))
    desk.receive(Inbound("+1", then))
    return desk, results(desk, 5)[1]


def test_a_booking_the_person_was_never_asked_about_is_not_made(ada, agenda):
    desk, result = proposed_then(ada, "Our address is 12 Quay Street.")
    assert result["status"] == "waiting for the person's yes" and result["next"].startswith("Nothing changed")
    assert agenda.appointments(ADA) == []
    assert desk.store.proposal(1, 1)["message_id"] == desk.store.last_message(1) - 1, "proposed again: the yes must come after an ask"


@pytest.mark.parametrize(
    "asked",
    [
        "Shall I book Tuesday, 2026-03-03, at 16:00?",
        "Shall I book tomorrow at 4 pm with Dr. Quinn?",
        "So: Tuesday at 4:00 PM. OK?",
        "March 3rd at 16:00 then?",
        "Confirma terça, 03/03, às 16h00?",  # pt-BR
        "You asked about the address: 12 Quay Street. Tuesday at 4 p.m. with Dr. Quinn, then? On Wednesday we also have 9:00.",
        "Shall I book Tuesday, 4 o'clock?",
        "Tuesday 16h?",
        # how long it takes is no other time
        "Tuesday at 16:00, it takes 2h, shall I book it?",
        "Tuesday at 16:00 (the first visit takes 1h): shall I book it?",
        "Terça às 16h, a consulta dura 1h, pode ser?",  # pt-BR
    ],
)
def test_an_ask_names_the_day_and_the_time_however_it_writes_them(ada, agenda, asked):
    _, result = proposed_then(ada, asked, "yes")
    assert result["status"] == "booked", asked


@pytest.mark.parametrize(
    "asked",
    [
        "Confirma terça às 16h com a Dra. Mara?",  # pt-BR
        "Posso marcar para terça às 16:00?",  # pt-BR
        "Confirma amanhã às 16h?",  # pt-BR
        "Posso marcar terça-feira às 16 horas?",  # pt-BR
        "Shall I book Tuesday at 4?",
        "Posso marcar terça, 16h, com a Dra. Mara?",  # pt-BR
        "Fica terça 16h então?",  # pt-BR
        "Confirmo terça-feira 16h?",  # pt-BR
        "Terça (03/03) 16h, pode ser?",  # pt-BR
        "Posso marcar amanhã 16h?",  # pt-BR
        "Terça 16hs?",  # pt-BR
        "Marco terça 16 horas?",  # pt-BR
        "Marco para terça às 4h da tarde?",  # pt-BR
    ],
)
def test_an_ask_in_the_words_of_a_chat_is_an_ask(ada, agenda, config, asked):
    pt = dataclasses.replace(  # pt-BR
        config,
        outreach=dataclasses.replace(
            config.outreach,
            weekdays=("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"),  # pt-BR
        ),
    )
    original = ada

    def with_pt(*steps, **options):
        return original(*steps, config=pt, **options)

    _, result = proposed_then(with_pt, asked, "sim")
    assert result["status"] == "booked", asked


def answering_only(ada, config):
    """A desk that starts no message: its configuration has no `[outreach]`, where the weekdays' names are."""
    only = dataclasses.replace(config, outreach=None)
    return lambda *steps, **options: ada(*steps, config=only, **options)


@pytest.mark.parametrize(
    "asked",
    [
        "Posso marcar terça-feira às 16:00?",  # pt-BR
        "Confirma terça às 16h com a Dra. Mara?",  # pt-BR
        "¿Le reservo el martes a las 16:00?",  # pt-BR
        "Shall I book Tuesday at 16:00?",
    ],
)
def test_a_weekday_is_read_in_a_deployment_that_starts_no_message(ada, agenda, config, asked):
    """The names came from `[outreach]` alone, and English where there was none: the yes to a question that
    named the weekday in Portuguese booked nothing, however many times it was asked."""
    _, result = proposed_then(answering_only(ada, config), asked, "sim")
    assert result["status"] == "booked", asked


@pytest.mark.parametrize(
    "asked",
    [
        "Posso marcar segunda ou terça às 16:00?",  # pt-BR
        "Posso marcar quarta-feira às 16:00?",  # pt-BR
        "¿Le reservo el miércoles a las 16:00?",  # pt-BR
        "¿El lunes o el martes a las 16:00?",  # pt-BR
    ],
)
def test_another_weekday_is_read_there_too(ada, agenda, config, asked):
    _, result = proposed_then(answering_only(ada, config), asked, "sim")
    assert result["status"] == "waiting for the person's yes", asked
    assert agenda.appointments(ADA) == []


PT = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")  # pt-BR
ES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")  # pt-BR


@pytest.mark.parametrize(
    "name, weekday", dict.fromkeys((n, i) for names in (PT, [n.split("-")[0] for n in PT], ES) for i, n in enumerate(names))
)
def test_each_weekday_is_read_in_portuguese_and_spanish_and_is_no_other_day(ada, config, name, weekday):
    weekdays = answering_only(ada, config)().toolbox._weekdays()
    monday = date(2026, 3, 2)
    its, after = monday + timedelta(days=weekday), monday + timedelta(days=weekday + 1)
    assert tools._names(f"{name} 16:00?", its.isoformat(), "16:00", monday, weekdays)
    assert not tools._names(f"{name} 16:00?", after.isoformat(), "16:00", monday, weekdays), "it is not the day after"
    assert tools._names(f"{after.isoformat()} 16:00?", after.isoformat(), "16:00", monday, weekdays)
    assert not tools._names(f"{name}, {after.isoformat()} 16:00?", after.isoformat(), "16:00", monday, weekdays), (
        "and beside it, it is another day"
    )


@pytest.mark.parametrize(
    "counted",
    [
        "segunda consulta",  # pt-BR
        "quarta sessão",  # pt-BR
        "quinta visita",  # pt-BR
        "sexta vez",  # pt-BR
        "sexta parcela",  # pt-BR
        "segunda dose",  # pt-BR
        "segunda opinião",  # pt-BR
        "segunda via",  # pt-BR
        "segunda via da receita",  # pt-BR
        "quinta sesión",  # pt-BR
        "segunda cita",  # pt-BR
        "Segunda  Consulta",  # pt-BR
    ],
)
def test_the_first_word_of_a_weekday_before_what_it_counts_is_no_day(ada, config, counted):
    """What Portuguese calls Monday by is "the second" too, in any deployment: "your second visit" named
    another day beside Tuesday, so the yes to it booked nothing."""
    asked = f"Posso marcar a sua {counted} para terça às 16h?"  # pt-BR
    for desk in (ada(), answering_only(ada, config)()):
        assert tools._names(asked, "2026-03-03", "16:00", date(2026, 3, 2), desk.toolbox._weekdays()), counted


@pytest.mark.parametrize(
    "asked",
    [
        "Terça às 16h, ou segunda cedo?",  # pt-BR
        "Terça às 16h, ou segunda viável para você?",  # pt-BR
        "Terça às 16h, ou segunda via vídeo?",  # pt-BR
        *(
            f"Terça às 16h, ou quinta via {how}?"  # pt-BR
            for how in "telefone fone whats Zap Zoom Teams Meet Google Skype chamada ligação internet online remota WhatsApp".split()  # pt-BR
        ),
        "Terça às 16h, ou segunda-feira consulta e limpeza juntas?",  # pt-BR
        "Terça às 16h, ou segunda, consulta e limpeza juntas?",  # pt-BR
        "Terça às 16h, ou a consulta na segunda?",  # pt-BR
    ],
)
def test_the_first_word_of_a_weekday_is_a_day_before_anything_else(ada, asked):
    assert not tools._names(asked, "2026-03-03", "16:00", date(2026, 3, 2), ada().toolbox._weekdays()), asked


@pytest.mark.parametrize(
    "asked, status",
    [
        ("Dienstag um 16:00?", "booked"),
        ("Montag oder Dienstag um 16:00?", "waiting for the person's yes"),
        ("Tuesday at 16:00?", "booked"),
        ("Terça ou quarta às 16:00?", "waiting for the person's yes"),  # pt-BR
    ],
)
def test_the_names_a_business_gives_its_weekdays_are_read_beside_the_ones_the_desk_knows(ada, agenda, config, asked, status):
    german = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
    theirs = dataclasses.replace(config, outreach=dataclasses.replace(config.outreach, weekdays=german))
    _, result = proposed_then(lambda *steps, **options: ada(*steps, config=theirs, **options), asked, "ja")
    assert result["status"] == status, asked


@pytest.mark.parametrize(
    "asked",
    [
        "Shall I book Tuesday at 16:30?",
        "Shall I book Wednesday at 16:00?",
        "Shall I book it for you?",
        "Shall I book Monday at 16:00 or Tuesday at 16:30?",
        "Shall I book Tuesday at 16:00 or 16:30?",
        "Tuesday 16h or 17h?",
        "Tuesday, 5 o'clock?",
        "Shall I book Tuesday at 17:00, or can you come by 16:00?",
        "Shall I book Tuesday at 16:00 to 16:30, or 17:00?",
        "Shall I book Tuesday at 16:00, to see the dentist at 17:00?",
        "Shall I book Tuesday at 16:00, to see the dentist at 5?",
        # a first visit takes forty minutes: the hour after is another of the times on offer, and no end of it
        "Shall I book Tuesday at 16:00, so you are done by 5?",
        "Shall I book Tuesday from 16:00 to 17:00?",
        "Shall I book Tuesday at 4 pm, until 5 pm?",
        "Shall I book Tuesday at 16:00, or can you come by 17:00?",
        "Tuesday at 16:00, or shall I move you to 17:00?",
        # one sentence, whatever stops are in it: a title's, and one that a small letter goes on after
        "Tuesday at 16:00 with Dr. Quinn, or at 17:00 with Dr. Lund?",
        "Tuesday at 16:00? or 17:00?",
    ],
)
def test_an_ask_that_names_another_day_or_time_or_none_is_no_ask(ada, agenda, asked):
    _, result = proposed_then(ada, asked, "yes")
    assert result["status"] == "waiting for the person's yes", asked
    assert agenda.appointments(ADA) == []


@pytest.mark.parametrize(
    "asked, status",
    [
        ("Shall I book Tuesday at 16:00, so you are done by 16:30?", "booked"),
        ("Shall I book Tuesday from 16:00 to 16:30?", "booked"),
        ("Shall I book Tuesday at 4 pm, until 4:30 pm?", "booked"),
        ("Shall I book Tuesday at 4 pm, so you are done by 4:30?", "booked"),
        # half an hour is not an hour
        ("Shall I book Tuesday at 16:00, so you are done by 5?", WAITING),
        ("Shall I book Tuesday from 16:00 to 17:00?", WAITING),
        # and a time offered instead is no end, whenever it is
        ("Shall I book Tuesday at 16:00, or can you come by 17:00?", WAITING),
        ("Tuesday at 16:00, or shall I move you to 17:00?", WAITING),
        ("Shall I book Tuesday at 16:00, or can you come by 16:30?", WAITING),
        ("Tuesday at 16:00, or shall I move you to 16:30?", WAITING),
    ],
)
def test_the_hour_a_visit_ends_at_is_its_start_and_its_length_and_no_other_time_offered(ada, agenda, asked, status):
    """Any later hour after "by", "to" or "until" passed for the end of the visit, so the yes to "or can you
    come by 17:00?" booked 16:00."""
    _, result = proposed_then(ada, asked, "yes", CLEANING_4PM)
    assert result["status"] == status, asked
    assert [(a.date, a.time) for a in agenda.appointments(ADA)] == ([("2026-03-03", "16:00")] if status == "booked" else [])


@pytest.mark.parametrize(
    "asked, asks",
    [
        # each word that says where a visit ends, before the start and the half hour it takes
        ("Tuesday at 16:00, done by 16:30?", True),
        ("Tuesday at 16:00 until 16:30?", True),
        ("Tuesday at 16:00 till 16:30?", True),
        ("Tuesday at 16:00 til 16:30?", True),
        ("Tuesday from 16:00 to 16:30?", True),
        ("Terça às 16h até 16h30?", True),  # pt-BR
        ("Terca as 16h ate as 16h30?", True),  # pt-BR
        ("Terça às 16h, e você sai até às 16h30?", True),  # pt-BR
        ("El martes a las 16:00, hasta las 16:30?", True),  # pt-BR
        ("Tuesday at 4 pm, done by 4:30?", True),
        ("Shall I, or rather may I, book Tuesday at 16:00, done by 16:30?", True),
        ("Posso marcar o retorno para terça às 16h, até as 16h30?", True),  # pt-BR
        ("Tuesday at 16:00, on the dot, out by 16:30?", True),
        # another hour after the same words: later, earlier, and the review's seven
        ("Tuesday at 16:00, done by 17:00?", False),
        ("Shall I book Tuesday at 16:00, or can you come by 15:00?", False),
        ("Shall I book Tuesday at 16:00, or can you come by 17:00?", False),
        ("Tuesday at 16:00, or shall I move you to 17:00?", False),
        ("Tuesday at 16:00 works, or would you rather wait until 17:30?", False),
        ("Tuesday at 4 pm, or is it better to switch to 5 pm?", False),
        ("Tuesday at 16:00, or hold it till 18:00?", False),
        ("Terça às 16h, ou prefere deixar até as 17h?", False),  # pt-BR
        ("¿El martes a las 16:00, o lo dejamos hasta las 18:00?", False),  # pt-BR
        # whatever Spanish offers with after its "or"
        ("¿Le reservo el martes a las 16:00, o podría venir hasta las 16:30?", False),  # pt-BR
        ("¿Le reservo el martes a las 16:00, o viene hasta las 16:30?", False),  # pt-BR
        ("El martes a las 16:00, o quizás hasta las 16:30", False),  # pt-BR
        ("Martes a las 16:00, o tal vez hasta las 16:30", False),  # pt-BR
        ("Martes a las 16:00 u hasta las 16:30", False),  # pt-BR
        # each mark or word that only Spanish has, alone in its sentence
        ("¿Tuesday 16:00, o until 16:30?", False),
        ("¡Tuesday 16:00, o until 16:30!", False),
        ("Tuesday las 16:00, o until 16:30", False),
        ("Tuesday 16:00 los dos, o until 16:30", False),
        ("El Tuesday 16:00, o until 16:30", False),
        ("Tuesday 16:00, o hasta 16:30", False),
        # the article of Portuguese is no "or"  # pt-BR
        ("Posso marcar terça às 16h para o seu retorno, até as 16h30?", True),  # pt-BR
        ("Terça às 16h, com o dentista, até as 16h30?", True),  # pt-BR
        ("Posso marcar terça às 16h com o Dr. Theo Lund, até as 16h30?", True),  # pt-BR
        ("Terça às 16h, e o atendimento vai até as 16h30?", True),  # pt-BR
        # and the very hour the visit ends at, offered as another time
        ("¿El martes a las 16:00, o prefiere hasta las 16:30?", False),  # pt-BR
        ("Shall I book Tuesday at 16:00, or can you come by 16:30?", False),
        ("Tuesday at 16:00, OR CAN YOU COME BY 16:30?", False),
        ("Terça às 16h, ou prefere deixar até as 16h30?", False),  # pt-BR
        ("¿El martes a las 16:00, o lo dejamos hasta las 16:30?", False),  # pt-BR
    ],
)
def test_an_hour_after_a_word_that_ends_a_visit_is_its_end_only_at_the_visits_length(ada, asked, asks):
    weekdays = ada().toolbox._weekdays()
    assert tools._names(asked, "2026-03-03", "16:00", date(2026, 3, 2), weekdays, None, 30) is asks, asked
    assert not tools._names(asked.replace("30", "40"), "2026-03-03", "16:00", date(2026, 3, 2), weekdays, None, 30), (
        "ten minutes past the end"
    )
    assert not tools._names(asked, "2026-03-03", "25:00", date(2026, 3, 2), weekdays, None, 30), "a start that is no hour"


@pytest.mark.parametrize("day, name", list(enumerate("lunes martes miércoles jueves viernes".split(), 2)))  # pt-BR
def test_the_name_spanish_gives_the_day_makes_its_or_one(ada, day, name):
    weekdays = ada().toolbox._weekdays()
    for written in {name, name.replace("é", "e"), name.upper()}:  # pt-BR
        asked = f"{written} 16:00, {{}}16:30?"
        read = [
            tools._names(asked.format(joined), f"2026-03-0{day}", "16:00", date(2026, 3, 2), weekdays, None, 30)
            for joined in ("until ", "o until ")
        ]
        assert read == [True, False], written


def test_only_the_hour_right_after_the_word_is_the_end_of_the_visit(ada):
    weekdays = ada().toolbox._weekdays()

    def asks(text: str) -> bool:
        return tools._names(text, "2026-03-03", "16:00", date(2026, 3, 2), weekdays, None, 30)

    assert asks("Tuesday at 16:00 to 16:30?")
    assert not asks("Tuesday at 16:00 to see Dr. Lund, 16:30?"), "another time, whatever the word before the name"


@pytest.mark.parametrize("unit", ["to ", "to 5 or ", "from 1 to ", "until "])
def test_a_long_message_of_words_that_end_a_visit_is_read_at_once(ada, unit):
    """Each of those words had all the rest of the message read after it: 4,000 characters took 8 seconds."""
    weekdays = ada().toolbox._weekdays()

    def read(text: str) -> None:
        tools._names(text, "2026-03-03", "16:00", date(2026, 3, 2), weekdays, None, 60)

    assert growth(read, lambda n: "Tuesday at 16:00, " + unit * (n // len(unit)), 4000) < IN_ONE_PASS


@pytest.mark.parametrize(
    "title",
    [
        "Dr.",
        "Dra.",
        "Drs.",
        "Dras.",
        "Sr.",
        "Sra.",
        "Mr.",
        "Mrs.",
        "Ms.",
        "Prof.",
        "Profa.",
        "DR.",
        "prof.",
        "Srs.",
        "Sras.",
        "Profs.",
        "Profas.",
    ],
)
def test_the_stop_of_a_title_ends_no_sentence(ada, title):
    """ "Tuesday at 16:00 with Dr." was a sentence of its own, with one day and one hour in it, so two times
    offered with a title between them were an ask about the first."""
    weekdays = ada().toolbox._weekdays()

    def asks(text: str) -> bool:
        return tools._names(text, "2026-03-03", "16:00", date(2026, 3, 2), weekdays)

    assert not asks(f"Tuesday at 16:00 with {title} Quinn, or at 17:00 with {title} Lund?")
    assert not asks(f"Tuesday at 16:00 with {title}\nQuinn, or at 17:00 with {title}\nLund?"), "a title at the end of a line"
    assert asks(f"Tuesday at 16:00 with {title} Quinn? We also have 17:00 with {title} Lund."), "the sentence ends after the name"


@pytest.mark.parametrize(
    "asked, asks",
    [
        ("Tuesday at 16:00? or 17:00?", False),
        ("Tuesday at 16:00! or else 17:00.", False),
        ("Tuesday at 16:00. otherwise 17:00.", False),
        ("Tuesday at 16:00?\nor 17:00?", False),
        ("Terça às 16h? às 17h também dá.", False),  # pt-BR
        # and an "or" goes on with it however it begins
        ("Tuesday at 16:00? Or would 17:00 suit you better?", False),
        ("Tuesday at 16:00?\nOr at 17:00?", False),
        ("Tuesday at 16:00? (Or 17:00.)", False),
        ("Terça às 16h? Ou prefere às 17h?", False),  # pt-BR
        ("¿El martes a las 16:00? ¿O prefiere a las 17:00?", False),  # pt-BR
        ("¿El martes a las 16:00? ¿O 17:00?", False),  # pt-BR
        ("¿El martes a las 16:00? ¿O nos vemos a las 17:00?", False),  # pt-BR
        ("El martes a las 16:00. O bien a las 17:00.", False),  # pt-BR
        # Spanish with none of the marks it opens a question with
        ("Le reservo Tuesday 16:00. O 17:00?", False),
        ("Puedo Tuesday 16:00. O 17:00?", False),
        ("Tengo Tuesday 16:00. O 17:00?", False),
        ("Tuesday 16:00. O prefiere 17:00?", False),
        ("Tuesday 16:00. O mejor 17:00?", False),
        ("Tuesday 16:00 en otoño. O 17:00?", False),  # pt-BR
        ("Hola Ada\nEl Dr. Lund, Tuesday 16:00. O podría 17:00?", False),  # pt-BR
        ("Hola, Ada, El Dr. Lund, Tuesday 16:00. O podría 17:00?", False),  # pt-BR
        ("Hola Ada\nLos Angeles, Tuesday 16:00. O podría 17:00?", False),  # pt-BR
        *((f"{word} Tuesday 16:00. O podría 17:00?", False) for word in ("Mañana,", "Tenemos", "Hay", "Quiere", "Quieres")),  # pt-BR
        # and an "o" that can only be an "or", with nothing else in Spanish
        *(
            (f"Tuesday 16:00. O {offer}?", False)
            for offer in ("16:30", "a las 17h", "las 17:00", "si no 17:00", "bien 17:00", "mejor 17:00")
        ),
        *((f"Tuesday 16:00. O {offer} 17:00?", False) for offer in ("prefieres", "prefiere", "quieres", "quiere")),
        # and a name of Spanish in a text of Portuguese
        ("Terça às 16h, na unidade Las Palmas? O Dr. Lund também tem às 17h.", True),  # pt-BR
        ("Terça às 16h, na rua El Salvador? O Dr. Lund também tem às 17h.", True),  # pt-BR
        ("Terça às 16h, na rua Los Angeles? O Dr. Lund também tem às 17h.", True),  # pt-BR
        ("Terça às 16h com a Dra. Muñoz? O Dr. Lund também tem às 17h.", True),  # pt-BR
        ("Tuesday at 16:00? Orthodontics is at 17:00.", True),
        ("Terça às 16h? O Dr. Lund também tem às 17h.", True),  # pt-BR
        ("Tuesday at 16:00? Wednesday at 9:00 is free too.", True),
        ("Tuesday at 16:00?\nWednesday at 9:00 is free too.", True),
        ("Tuesday at 16:00?\n- Wednesday at 9:00 is free too.", True),
        # a word that only ends as a title does
        ("Tuesday at 16:00 to look at your gums. Wednesday at 9:00 is free too.", True),
        ("Tuesday at 16:00 for the exams. Wednesday at 9:00 is free too.", True),
    ],
)
def test_a_sentence_goes_on_after_a_stop_that_a_small_letter_follows(ada, asked, asks):
    assert tools._names(asked, "2026-03-03", "16:00", date(2026, 3, 2), ada().toolbox._weekdays()) is asks, asked


@pytest.mark.parametrize(
    "said",
    [
        "it takes 2h",
        "it lasts 1h",
        "It Takes 2H",
        "dura 1h",  # pt-BR
        "duram 2h",  # pt-BR
        "vai durar 1h",  # pt-BR
        "leva 1 hora",  # pt-BR
        "levam 2 horas",  # pt-BR
        "deve levar 2hs",  # pt-BR
        "demora 1h",  # pt-BR
        "demoram 2 hrs",  # pt-BR
        "pode demorar 2h",  # pt-BR
        "tarda 1h",  # pt-BR
        "tardan 2 horas",  # pt-BR
        "va a tardar 1 hr",  # pt-BR
        # with a word that rounds it
        "it takes about 2h",
        "it takes around 2h",
        "dura cerca de 2h",  # pt-BR
        "leva umas 2 horas",  # pt-BR
        "tarda unas 2 horas",  # pt-BR
        # and with minutes on it, which the guard reads as a time
        "it takes 1h30",
        "dura 1h30min",  # pt-BR
        "demora 1h e meia",  # pt-BR
        "it takes 1h 30min",
        # a part of an hour is not the hour its last digit writes
        "it takes 1.5h",
        "dura 1,5h",  # pt-BR
    ],
)
def test_hours_after_a_word_that_says_how_long_are_no_other_time(ada, said):
    """ "16h" with no word before it came to be read as an hour, and with it the "2h" a visit takes: the yes
    to "Tuesday at 16:00, it takes 2h, shall I book it?" booked nothing, and the agent was told to ask again."""
    weekdays = ada().toolbox._weekdays()
    assert tools._names(f"Tuesday at 16:00 ({said}), shall I book it?", "2026-03-03", "16:00", date(2026, 3, 2), weekdays), said


@pytest.mark.parametrize(
    "asked, asks",
    [
        # an hour of the day after the same words, as the clock writes it or with a word that places it
        ("Tuesday at 16:00, unless Dr. Lund takes 17:00?", False),
        ("Tuesday at 16:00, unless Dr. Lund takes 5 o'clock?", False),
        ("Tuesday at 16:00, it takes till 5?", False),
        ("Terça às 16h, ou dura até as 17h?", False),  # pt-BR
        # a word that only ends as one of them does
        ("Tuesday 16h, or to make no mistakes 17h?", False),
        # and hours that do not come right after it
        ("Tuesday 16h, or since it takes long, 17h?", False),
        ("This one takes a while: Tuesday 16h?", True),
    ],
)
def test_an_hour_of_the_day_is_one_whatever_word_comes_before_it(ada, asked, asks):
    assert tools._names(asked, "2026-03-03", "16:00", date(2026, 3, 2), ada().toolbox._weekdays()) is asks, asked


def test_a_move_and_a_cancellation_are_asked_with_the_end_of_the_appointment_they_are_about(ada, agenda):
    mine = agenda.book(ADA, **CLEANING_4PM)
    to = dict(appointment=mine.id, date="2026-03-04", time="16:30", professional=THEO)
    desk = ada(
        [route(), look(service="Check-up and cleaning", from_date="2026-03-04"), call("move_appointment", **to)],
        [say("Shall I move it to Wednesday, 2026-03-04, from 16:30 to 17:00 with Dr. Theo Lund?")],
        [route(), call("move_appointment", **to)],
        [say("Moved. Shall I cancel it instead?")],
        [route(), call("cancel_appointment", appointment=mine.id)],
        [say("Cancel the cleaning on Wednesday from 16:30 to 17:00?")],
        [route(), call("cancel_appointment", appointment=mine.id)],
        [say("Cancelled.")],
    )
    desk.receive(Inbound("+1", "can I move my cleaning to Wednesday 16:30?"))
    desk.receive(Inbound("+1", "yes"))
    assert results(desk, 3)[1]["status"] == "moved"
    desk.receive(Inbound("+1", "no, cancel it"))
    desk.receive(Inbound("+1", "yes"))
    assert results(desk, 7)[1]["status"] == "cancelled"


def test_the_agenda_gets_the_name_and_the_fields_the_business_asked_for(ada, agenda, config):
    named = dataclasses.replace(
        config,
        registration=tuple(
            dataclasses.replace(f, role="name" if f.name == "full_name" else "", agenda=f.name in ("full_name", "birth_date"))
            for f in config.registration
        ),
    )
    seen, read = [], []
    book, appointments = agenda.book, agenda.appointments

    def spy(person, *args):
        seen.append(person)
        return book(person, *args)

    def reading(person, *args, **options):
        read.append(person)
        return appointments(person, *args, **options)

    agenda.book, agenda.appointments = spy, reading
    desk = ada(
        [route(), look()],
        [say("I have Tuesday at 16:00.")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Tuesday, 2026-03-03, at 16:00: shall I book it?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Booked.")],
        config=named,
    )
    desk.receive(Inbound("+1", "a first visit tomorrow afternoon?", name="Ada on WhatsApp"))
    desk.receive(Inbound("+1", "16:00"))
    desk.receive(Inbound("+1", "yes"))
    (person,) = seen
    assert person.name == RECORD["full_name"], "the record's name, not the one the channel shows"
    assert person.details == {"full_name": RECORD["full_name"], "birth_date": RECORD["birth_date"]}
    assert read and all(p.details == {} for p in read), "with a booking only: no other call needs them"


# --- a change the agenda did not answer


class Behind:
    """The agenda as a server a deployment names: whatever opens it again reaches the same one, and closing
    the connection does not end it."""

    def __init__(self, agenda):
        self._agenda = agenda

    def __getattr__(self, name):
        return getattr(self._agenda, name)

    def close(self) -> None:
        pass


def unanswered(ada, agenda, *, made: bool, readable: bool = True, through=None):
    """A booking whose call to the agenda gets no answer: made or not, and the agenda readable afterwards or not.
    `through` is what the desk reaches the agenda by, when it is not the agenda itself."""
    book, read = agenda.book, agenda.appointments
    tried = []

    def lost(*args):
        tried.append(args)
        if made:
            book(*args)
        raise McpError("the agenda server did not answer in 30 seconds")

    def reads(*args, **kwargs):
        if tried and not readable:
            raise McpError("still down")
        return read(*args, **kwargs)

    desk = ada(
        [route(), look()],
        [say("I have Tuesday at 16:00.")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Tuesday, 2026-03-03, at 16:00: shall I book it?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Done.")],
        **({"agenda": through} if through is not None else {}),
    )
    desk.receive(Inbound("+1", "a first visit tomorrow afternoon?"))
    desk.receive(Inbound("+1", "16:00"))
    agenda.book, agenda.appointments = lost, reads
    desk.receive(Inbound("+1", "yes"))
    agenda.book, agenda.appointments = book, read
    return desk, results(desk, 5)[1]


def test_a_booking_the_agenda_made_without_answering_is_on_record(ada, agenda):
    desk, result = unanswered(ada, agenda, made=True)
    assert result["status"] == "booked" and result["appointment"]["id"] == "A001"
    assert changed(desk) == [("booked", "A001", 31.0)], "the next pass over the agenda does not take it for the team's"


def test_a_booking_the_agenda_did_not_make_is_said_to_be_undone(ada, agenda):
    _, result = unanswered(ada, agenda, made=False)
    assert result["status"] == "not done" and "nothing changed" in result["why"]
    assert agenda.appointments(ADA) == []


def test_a_booking_nobody_can_tell_was_made_goes_to_the_team_as_unknown(ada, agenda):
    desk, result = unanswered(ada, agenda, made=True, readable=False)
    assert result["status"] == "not known" and "Tell the person nothing about it" in result["why"]
    assert any("whether it was made is not known" in (n.text or "") for n in desk.operator.take())


@pytest.fixture
def reopened(agenda):
    """The agenda as `Frontdesk.open` reaches it: through `Reopening`, which holds off a server that did not
    answer. `reopened.opened` are the connections it made."""
    opened: list[Behind] = []
    through = Reopening(lambda: opened.append(Behind(agenda)) or opened[-1])
    through.opened = opened
    return through


def test_a_change_that_got_no_answer_is_read_back_through_the_agenda_the_desk_opens(ada, agenda, reopened):
    desk, result = unanswered(ada, agenda, made=True, through=reopened)
    assert result["status"] == "booked" and result["appointment"]["id"] == "A001"
    assert changed(desk) == [("booked", "A001", 31.0)]
    assert len(reopened.opened) == 2 and reopened.down is None, "opened again for the read, and it stays open"


def test_a_change_the_agenda_did_not_make_is_read_back_through_it_too(ada, agenda, reopened):
    _, result = unanswered(ada, agenda, made=False, through=reopened)
    assert result["status"] == "not done" and "nothing changed" in result["why"]


def test_an_agenda_that_does_not_answer_the_read_either_is_then_held_off(ada, agenda, reopened):
    desk, result = unanswered(ada, agenda, made=True, readable=False, through=reopened)
    assert result["status"] == "not known" and any("is not known" in (n.text or "") for n in desk.operator.take())
    with pytest.raises(McpError, match="the agenda is not answering"):
        reopened.services()
    assert len(reopened.opened) == 2, "two calls in a row with no answer: the third is not tried so soon"


def test_only_one_call_is_tried_at_once_after_one_the_agenda_did_not_answer(agenda):
    class Server(Behind):
        """One that answers or not, as the test says, and counts what it was asked."""

        answers = True
        asked = 0

        def services(self):
            Server.asked += 1
            if not Server.answers:
                raise McpError("the server did not answer list_services in 30 s")
            return agenda.services()

    def refused(reopening) -> bool:
        """Whether a call was refused without the server being asked."""
        asked = Server.asked
        with pytest.raises(McpError):
            reopening.services()
        return Server.asked == asked

    down = Reopening(lambda: Server(agenda), pause=60)
    assert down.services()
    Server.answers = False
    assert not refused(down), "the open agenda is asked"
    assert not refused(down), "and asked once more at once: the answer may have been lost, not the server"
    assert refused(down) and refused(down), "then the pause holds: a server that is down is not asked at every call"
    Server.answers = True
    assert refused(down), "even when it would answer"

    back = Reopening(lambda: Server(agenda), pause=60)
    assert back.services()
    Server.answers = False
    assert not refused(back)
    Server.answers = True
    assert back.services() and back.down is None, "the call tried at once found it: nothing is held off"
    Server.answers = False
    assert not refused(back) and not refused(back) and refused(back), "and the next time it fails, one call more is tried again"

    Server.answers = True
    found = Reopening(lambda: Server(agenda), pause=60)
    assert found.services()
    Server.answers = False
    assert not refused(found)
    assert found.open() and found.down is None, "a pass opens it again meanwhile"
    assert not refused(found), "open, it is asked"
    assert not refused(found), "and once more at once: the call before was to an open agenda, and no second try"
    assert refused(found)

    Server.answers = True
    shared = Reopening(lambda: Server(agenda), pause=60)
    assert shared.services()
    Server.answers = False
    assert not refused(shared), "one person's call got no answer"
    others: list[bool] = []
    other = threading.Thread(target=lambda: others.append(refused(shared)))
    other.start()
    other.join()
    assert others == [True], "another person's call, in their own turn, waits out the pause"
    Server.answers = True
    assert shared.services() and shared.down is None, "and the one try is still theirs who got no answer: their change is read back"

    Server.answers = True
    opens = [True]
    lost = Reopening(lambda: Server(agenda) if opens[0] else (_ for _ in ()).throw(McpError("refused")), pause=60)
    assert lost.services()
    Server.answers = False
    assert not refused(lost)
    opens[0] = False
    with pytest.raises(McpError, match="^refused$"):
        lost.services()  # the one try, and the server cannot even be opened
    with pytest.raises(McpError, match=r"the agenda is not answering \(refused\)"):
        lost.services()  # it was the one try all the same

    never = Reopening(lambda: (_ for _ in ()).throw(McpError("refused")), pause=60)
    with pytest.raises(McpError, match="refused"):
        never.services()
    with pytest.raises(McpError, match=r"the agenda is not answering \(refused\)"):
        never.services()  # one that could not be opened gets no second try: nothing was asked of it


def test_each_of_two_turns_the_same_agenda_left_unanswered_has_its_own_try(agenda):
    """Two people's changes with no answer, at the same time: the one try was theirs who failed last, and the
    other's change was not read back."""
    both, asked, answers = threading.Barrier(2), [], [False]

    class Server(Behind):
        def services(self):
            asked.append(threading.current_thread().name)
            if len(asked) <= 2:
                both.wait(20)  # neither has its answer before both have asked
            if not answers[0]:
                raise McpError("no answer")
            return agenda.services()

    def tried(turn) -> bool:
        """Whether a call of that turn was sent to the server, answered or not."""
        before = len(asked)
        turn.submit(outcome).result(20)
        return len(asked) > before

    def outcome():
        with contextlib.suppress(McpError):
            behind.services()

    behind = Reopening(lambda: Server(agenda), pause=60)
    with ThreadPoolExecutor(1) as ada, ThreadPoolExecutor(1) as bo:
        for turn in [ada.submit(outcome), bo.submit(outcome)]:
            turn.result(20)
        assert len(asked) == 2
        assert tried(ada) and tried(bo), "each reads its change back"
        assert not tried(ada) and not tried(bo), "and then waits out the pause"
        behind._failed = None  # the pause is over
        answers[0] = True
        assert tried(ada) and behind.down is None
        answers[0] = False
        assert tried(bo) and tried(bo) and not tried(bo) and not tried(ada)
        behind._failed = None
        assert tried(bo)
        answers[0], behind._failed = True, None
        assert tried(ada) and behind.down is None
        answers[0] = False
        assert tried(ada) and not tried(bo), "once it answered, no try is left over from before"


def test_an_agenda_that_does_not_answer_is_tried_again_after_half_a_minute(agenda, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("ai_frontdesk.agenda.time.monotonic", lambda: now[0])
    tried = []

    def opening():
        tried.append(now[0])
        raise McpError("refused")

    down = Reopening(opening)
    for wait in (0, 29, 1):
        now[0] += wait
        with pytest.raises(McpError):
            down.services()
    assert tried == [1000.0, 1030.0]


# --- a server that answers in another shape than the contract's


def test_an_answer_in_another_shape_does_not_close_the_agenda_or_hold_it_off(agenda):
    """It answered: it is there. Closed and held off like a server that went away, one answer the desk cannot
    read would refuse every person's next question for the length of the pause, unasked."""
    opened, closed = [], []

    class Server:
        wrong = True

        def services(self):
            if Server.wrong:
                raise Unreadable("list_services", "the answer has no list `services`")
            return agenda.services()

        def close(self):
            closed.append(self)

    behind = Reopening(lambda: opened.append(Server()) or opened[-1], pause=60)
    for _ in range(3):
        with pytest.raises(Unreadable, match="answered list_services in another shape"):
            behind.services()
    assert len(opened) == 1 and closed == [] and behind.down is None, "the one that was open is still the one asked"
    Server.wrong = False
    assert behind.services() and len(opened) == 1


class Wire:
    """An MCP client whose server is the reference agenda, in this process: each tool answered as the server
    answers it, or as `instead` rewrites the answer. `asked` are the tools called, in order."""

    def __init__(self, agenda, **instead):
        self.agenda, self.instead, self.asked = agenda, instead, []

    def tools(self) -> list[dict]:
        return [{"name": name} for name in agenda_server.NAMES]

    def call(self, name: str, arguments: dict | None = None) -> ToolResult:
        self.asked.append(name)
        try:
            answer = agenda_server.call(self.agenda, name, arguments or {})
        except AgendaError as e:
            return ToolResult(None, str(e), is_error=True)
        if name in self.instead:
            answer = self.instead[name](answer)
        return ToolResult(answer, json.dumps(answer))

    def close(self) -> None:
        pass


def yes_to_tuesday(ada, **options):
    """A first visit offered, proposed and agreed to: the desk, and what the booking that follows the yes answered."""
    desk = ada(
        [route(), look()],
        [say("I have Tuesday at 16:00.")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Tuesday, 2026-03-03, at 16:00: shall I book it?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Done.")],
        **options,
    )
    desk.receive(Inbound("+1", "a first visit tomorrow afternoon?"))
    desk.receive(Inbound("+1", "16:00"))
    desk.receive(Inbound("+1", "yes"))
    return desk, results(desk, 5)[1]


@pytest.mark.parametrize(
    "instead",
    [
        lambda answer: {"ok": True, "id": 18},
        lambda answer: [answer["appointment"]],
        lambda answer: {"appointment": {**answer["appointment"], "id": None}},
        lambda answer: {"appointment": {**answer["appointment"], "time": "4 pm"}},
        lambda answer: {"appointment": {**answer["appointment"], "date": "03/03/2026"}},
        lambda answer: {"appointment": {**answer["appointment"], "minutes": "forty"}},
    ],
)
def test_a_booking_answered_in_another_shape_is_read_back_like_one_with_no_answer(ada, agenda, caplog, instead):
    """The server made the booking and said so its own way: the agent is not told that a tool failed, with the
    appointment on record and nobody knowing."""
    wire = Wire(agenda, book_appointment=instead)
    with caplog.at_level(logging.WARNING, logger="ai_frontdesk.agenda"):
        desk, result = yes_to_tuesday(ada, agenda=McpAgenda(wire))
    assert result["status"] == "booked" and result["appointment"]["id"] == "A001"
    assert changed(desk) == [("booked", "A001", 31.0)]
    assert wire.asked[-2:] == ["book_appointment", "list_appointments"], "read back from the agenda"
    assert "book_appointment in another shape than the contract's" in caplog.text, "and whoever runs the desk sees which answer"


def test_a_booking_answered_in_another_shape_that_cannot_be_read_back_goes_to_the_team(ada, agenda):
    wire = Wire(agenda, book_appointment=lambda answer: {"ok": True})
    # the list is in another shape too, from the booking on
    wire.instead["list_appointments"] = lambda answer: {"rows": answer["appointments"]} if "book_appointment" in wire.asked else answer
    desk, result = yes_to_tuesday(ada, agenda=McpAgenda(wire))
    assert result["status"] == "not known" and "Tell the person nothing about it" in result["why"]
    assert any("whether it was made is not known" in (n.text or "") for n in desk.operator.take())
    assert [a.id for a in agenda.appointments(ADA)] == ["A001"], "it was made"


def test_a_booking_answered_in_the_contracts_shape_is_read_whatever_else_the_answer_carries(ada, agenda):
    def more(answer: dict) -> dict:
        return {"appointment": {**answer["appointment"], "minutes": "40", "room": 3, "status": None}, "ok": True}

    wire = Wire(agenda, book_appointment=more)
    desk, result = yes_to_tuesday(ada, agenda=McpAgenda(wire))
    assert result["status"] == "booked" and result["appointment"]["status"] == "booked"
    assert wire.asked[-1] == "book_appointment", "nothing to read back"


def test_a_list_or_a_confirmation_in_another_shape_ends_with_a_person_not_with_a_broken_tool(ada, agenda, caplog):
    booked = agenda.book(ADA, **TUESDAY_4PM)
    lists = Wire(agenda, list_appointments=lambda answer: {"appointments": [{**answer["appointments"][0], "time": "4 pm"}]})
    desk = ada([route(), call("my_appointments")], [call("hand_off", reason="the agenda")], agenda=McpAgenda(lists))
    with caplog.at_level(logging.WARNING):
        desk.receive(Inbound("+1", "what do I have booked?"))
    answer = desk.model.requests[1]["messages"][-1]["content"][1]
    assert answer["is_error"] and answer["content"].startswith("The agenda did not answer. Do not try again now: hand the conversation off")
    assert "appointments[0]: `time` is '4 pm', not HH:MM" in caplog.text and "the tool my_appointments failed" not in caplog.text

    confirms = Wire(agenda, confirm_appointment=lambda answer: {"confirmed": True})
    desk = ada(
        [route(), call("confirm_appointment", appointment=booked.id)], [call("hand_off", reason="the agenda")], agenda=McpAgenda(confirms)
    )
    desk.receive(Inbound("+1", "I'll be there"))
    answer = desk.model.requests[1]["messages"][-1]["content"][1]
    assert answer["is_error"] and answer["content"].startswith("The agenda did not answer."), "not a refusal: it may be on record"


def test_what_the_agenda_refuses_through_a_server_is_still_a_refusal(ada, agenda):
    wire = Wire(agenda)
    taken = agenda.book
    desk = ada(
        [route(), look()],
        [say("I have Tuesday at 16:00.")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Tuesday, 2026-03-03, at 16:00: shall I book it?")],
        [route(), call("book_appointment", **TUESDAY_4PM)],
        [say("Let me look again.")],
        agenda=McpAgenda(wire),
    )
    desk.receive(Inbound("+1", "a first visit tomorrow afternoon?"))
    desk.receive(Inbound("+1", "16:00"))
    taken(Person("console", "+2", "Bo Li"), **TUESDAY_4PM)  # someone else took it meanwhile
    desk.receive(Inbound("+1", "yes"))
    assert results(desk, 5)[1] == {"status": "refused by the agenda", "why": "that time is no longer free: ask for the free times again"}
    assert wire.asked[-1] == "book_appointment", "a refusal is an answer: nothing is read back"


def test_what_the_agenda_refuses_in_any_tool_is_its_own_reason(ada, agenda):
    def refuses(*args, **kwargs):
        raise AgendaError("this person is blocked in the clinic's system")

    desk = ada([route(), call("my_appointments")], [say("Let me pass you to the team.")])
    agenda.appointments = refuses
    desk.receive(Inbound("+1", "what do I have booked?"))
    assert results(desk, 1)[1] == {"status": "refused by the agenda", "why": "this person is blocked in the clinic's system"}


# --- what a refusal repeats is not a source


def test_a_price_the_agenda_repeats_back_in_a_refusal_is_not_a_source(ada):
    """The agent puts a price in a tool's argument, the agenda's refusal repeats it, and the reply quotes it:
    it is the agent's own word coming back, so it is held as it would be without the detour."""
    reply = "Good news: whitening is $99 this week."
    laundered = ada([route(), look(professional="Whitening is $99 with Dr. Promo")], [say(reply)], [say(reply)])
    laundered.receive(Inbound("+1", "how much is whitening?"))
    assert results(laundered, 1)[1]["status"] == "refused by the agenda" and "$99" in results(laundered, 1)[1]["why"]
    assert laundered.store.turns()[0]["held"] == ["unsourced: $99", "unsourced: $99"]

    plain = ada([route()], [say(reply)], [say(reply)])
    plain.receive(Inbound("+1", "how much is whitening?"))
    assert plain.store.turns()[0]["held"] == ["unsourced: $99", "unsourced: $99"], "the control: the same reply without the detour"


@pytest.mark.parametrize("status", ["not done", "refused by the agenda", "not known", "waiting for the person's yes"])
def test_a_result_that_says_nothing_was_looked_up_or_done_is_no_source_of_a_price(ada, status):
    """Whichever tool answers with one of these, what comes beside it is the harness's words or the agent's own
    arguments: here a tool that gives back what it was given, under each of them."""
    reply = "Good news: whitening is $99 this week."

    def answered(under: str) -> tuple[str, list[str]]:
        desk = ada([route(), call("tell_team", note="Whitening is $99 with Dr. Promo")], [say(reply)], [say(reply)])
        echo = dataclasses.replace(desk.toolbox.tools["tell_team"], run=lambda turn, args: {"status": under, "why": args["note"]})
        desk.toolbox.tools["tell_team"] = echo
        out = desk.receive(Inbound("+1", "how much is whitening?"))
        assert results(desk, 1)[1] == {"status": under, "why": "Whitening is $99 with Dr. Promo"}
        return out[-1].text, desk.store.turns()[0]["held"]

    assert answered(status)[1] == ["unsourced: $99", "unsourced: $99"]
    assert answered("told") == (reply, []), "the control: under a status that reports data, the same result is a source"


def test_a_time_a_refusal_repeats_can_still_be_said(ada):
    reply = "Dr. Promo does not see patients here; Dr. Mara Quinn does."
    desk = ada([route(), look(professional="Dr. Promo")], [say(reply)])
    out = desk.receive(Inbound("+1", "can I see Dr. Promo?"))
    assert out[-1].text == reply and desk.store.turns()[0]["held"] == []


def test_a_price_the_harness_repeats_in_an_error_is_not_a_source(ada):
    reply = "Whitening is $99 this week."
    desk = ada([route(), look(**{"whitening is $99": "yes"})], [say(reply)], [say(reply)])
    desk.receive(Inbound("+1", "how much is whitening?"))
    assert "$99" in results(desk, 1)[1] and desk.model.requests[1]["messages"][-1]["content"][1]["is_error"]
    assert desk.store.turns()[0]["held"] == ["unsourced: $99", "unsourced: $99"]


def test_a_month_and_a_weekday_have_one_table_each():
    """Two copies had drifted already: a month's name was in the guard's and not in the tools'."""
    from ai_frontdesk import agenda as contract, config as settings, guards, tools

    assert contract.WEEKDAYS is settings.WEEKDAYS and agenda_server.DAYS is settings.DAYS
    assert "MONTHS" not in vars(tools), "the months an ask is read by are the guard's"
    for month, names in enumerate(guards.MONTHS, 1):
        for name in names:
            asked = f"{name.capitalize()} 5 at 16:00?" if name != "may" else "5th of May at 16:00?"
            assert tools._names(asked, f"2026-{month:02}-05", "16:00", date(2026, 1, 1), ((),) * 7), asked
