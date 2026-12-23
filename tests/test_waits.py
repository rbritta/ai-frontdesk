"""The team's own rules: someone the agent reads as upset, the team's hours, and how long a person may wait."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from ai_frontdesk import Inbound, waits
from ai_frontdesk.config import TeamConfig
from ai_frontdesk.metrics import render, report
from ai_frontdesk.team import announce
from ai_frontdesk.testing import call, say

from conftest import lookup, with_mode

ANSWER = "We're open Monday to Friday, 8:00 to 18:00, and Saturday 9:00 to 13:00."
ANGRY = "This is the third time you cancel on me. I want a time today."
ZONE = ZoneInfo("America/New_York")


def with_team(config, **changes):
    return dataclasses.replace(config, team=dataclasses.replace(config.team, **changes))


def texts(out) -> list[str]:
    return [o.text for o in out]


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """A moment of March 2026 at the example clinic. The 2nd is a Monday."""
    return datetime(2026, 3, day, hour, minute, tzinfo=ZONE)


def kinds(desk) -> list[str]:
    return [n.kind for w in desk.queue() for n in w.items]


# --- someone the agent reads as upset


def test_someone_the_agent_reads_as_upset_gets_a_person(desk_of):
    desk = desk_of([call("route", subject="information", mood="upset"), call("search_info", query="cancellations")])
    out = desk.receive(Inbound("+1", ANGRY))
    assert texts(out)[-1] == desk.config.message("handoff") and out[-1].kind == "approved"
    assert len(desk.model.requests) == 1, "the model is not asked again once a person has the turn"
    (notice,) = desk.operator.take()
    assert (notice.kind, notice.subject, notice.reason, notice.text) == ("handoff", "information", "the person seems upset", ANGRY)
    (turn,) = desk.store.turns()
    assert turn["outcome"] == "upset" and turn["tools"] == ["route"], "the search asked for in the same reply did not run"
    assert report(desk.store)["without_a_person"] == {"conversations": 0, "share": 0.0}


def test_a_calm_person_is_answered_as_before(desk_of):
    desk = desk_of([call("route", subject="information", mood="calm"), call("search_info", query="opening hours")], [say(ANSWER)])
    assert texts(desk.receive(Inbound("+1", "What time do you open?")))[-1] == ANSWER
    assert desk.operator.take() == []


def test_in_a_persons_subject_the_team_is_told_the_person_is_upset_too(desk_of):
    desk = desk_of([call("route", subject="prices", mood="upset")])
    out = desk.receive(Inbound("+1", "Nobody tells me what this costs. Ridiculous."))
    assert texts(out)[-1] == desk.config.message("prices"), "the subject's own message, not the generic one"
    (notice,) = desk.operator.take()
    assert notice.reason == "subject: prices; the person seems upset" and desk.store.turns()[0]["outcome"] == "person"


def test_the_team_may_only_want_to_be_told(desk_of, config):
    first = [call("route", subject="information", mood="upset"), call("search_info", query="opening hours")]
    desk = desk_of(first, [say(ANSWER)], config=with_team(config, upset="note"))
    out = desk.receive(Inbound("+1", "Why does nobody answer the phone?! When are you open?"))
    assert texts(out)[-1] == ANSWER, "the agent carries on"
    (notice,) = desk.operator.take()
    assert (notice.kind, notice.text, notice.reason) == ("alert", "The person seems upset.", "the agent left a note")
    routed = desk.store.transcript(1)[3]["content"][0]["content"]
    assert '"answered_by": "you"' in routed and "The team was told that the person seems upset." in routed


def test_in_a_subject_the_team_reads_first_both_things_are_said(desk_of, config):
    drafting = with_team(with_mode(config, "information", "draft"), upset="note")
    desk = desk_of([call("route", subject="information", mood="upset")], [say(ANSWER)], config=drafting)
    assert desk.receive(Inbound("+1", ANGRY))[1:] == []
    routed = desk.store.transcript(1)[3]["content"][0]["content"]
    assert "Write the reply as it should be sent. The team was told that the person seems upset." in routed
    assert [n.kind for n in desk.operator.take()] == ["draft", "alert"]


def test_route_asks_for_the_mood_unless_the_team_turned_it_off(desk_of, config):
    route = desk_of().tools[0]
    assert route["input_schema"]["properties"]["mood"]["enum"] == ["calm", "upset"] and route["input_schema"]["required"] == ["subject"]
    assert "`mood`" in route["description"]

    off = desk_of([call("route", subject="information", mood="upset")], lookup(), [say(ANSWER)], config=with_team(config, upset="off"))
    assert list(off.tools[0]["input_schema"]["properties"]) == ["subject"] and "mood" not in off.tools[0]["description"]
    assert texts(off.receive(Inbound("+1", ANGRY)))[-1] == ANSWER
    refused = off.store.transcript(1)[3]["content"][0]
    assert refused["is_error"] and "unknown field 'mood'" in refused["content"]
    assert off.prefix != desk_of().prefix, "what the model is sent changed, so a conversation does not carry over"


# --- the team's hours


def test_a_wait_is_counted_in_the_teams_hours(config):
    team = config.team
    assert waits.minutes(team, ZONE, at(2, 9), at(2, 9, 45)) == 45
    assert waits.minutes(team, ZONE, at(6, 17, 50), at(9, 8, 10)) == 10 + 240 + 10, "Friday evening, Saturday morning, Monday"
    assert waits.minutes(team, ZONE, at(2, 22), at(3, 7, 59)) == 0, "a night"
    assert waits.minutes(team, ZONE, at(2, 9), at(2, 9)) == 0 and waits.minutes(team, ZONE, at(2, 10), at(2, 9)) == 0
    assert waits.minutes(team, ZONE, at(2, 9).astimezone(timezone.utc), at(2, 9, 30)) == 30, "an instant is an instant"
    always = TeamConfig()
    # Friday 17:50 to Monday 08:10, over the night the clocks go forward
    assert waits.minutes(always, ZONE, at(6, 17, 50), at(9, 8, 10)) == 3 * 24 * 60 - 580 - 60, "no hours given: every minute counts"


def test_whether_the_team_is_there(config):
    assert waits.there(config.team, at(2, 8)) and waits.there(config.team, at(2, 17, 59)) and waits.there(config.team, at(7, 12))
    assert not waits.there(config.team, at(2, 18)) and not waits.there(config.team, at(2, 7, 59))
    assert not waits.there(config.team, at(7, 13)) and not waits.there(config.team, at(8, 10)), "Saturday afternoon, Sunday"
    assert waits.there(TeamConfig(), at(8, 3))


def test_someone_handed_over_outside_the_hours_is_told_the_team_is_away(desk_of, clock):
    desk = desk_of([call("route", subject="prices")], [call("route", subject="prices")])
    inside = desk.receive(Inbound("+1", "How much is an implant?"))
    assert texts(inside) == [desk.config.message("disclosure"), desk.config.message("prices")]

    clock.advance(hours=12)  # Monday, 21:00
    late = desk.receive(Inbound("+2", "How much is a crown?"))
    assert texts(late) == [desk.config.message("disclosure"), desk.config.message("prices"), desk.config.message("away")]
    assert [o.kind for o in late] == ["approved"] * 3
    said = desk.store.transcript(2)[-1]
    assert said["role"] == "assistant" and said["content"][0]["text"] == desk.config.message("prices") + "\n\n" + desk.config.message(
        "away"
    )


# --- how long a person may wait


def test_the_team_is_told_once_when_a_person_has_waited_too_long(desk_of, clock):
    desk = desk_of([call("route", subject="prices")])
    desk.receive(Inbound("+1", "How much is an implant?"))
    desk.operator.take()
    clock.advance(minutes=59)
    assert desk.tick() == [] and desk.operator.take() == []
    clock.advance(minutes=2)
    desk.tick()
    (notice,) = desk.operator.take()
    assert (notice.kind, notice.urgent, notice.subject) == ("late", False, "prices")
    assert notice.reason == "61 minutes waiting for a person; the limit is 60"
    assert announce(notice) == "LATE. #1: 61 minutes waiting for a person; the limit is 60\n> say #1 text | back #1"
    clock.advance(minutes=30)
    desk.tick()
    assert desk.operator.take() == [], "once per wait"
    assert kinds(desk) == ["handoff", "late"]


def test_a_wait_ends_when_the_team_writes_and_starts_again_when_the_person_does(desk_of, clock):
    desk = desk_of([call("route", subject="prices")])
    desk.receive(Inbound("+1", "How much is an implant?"))
    clock.advance(minutes=61)
    desk.tick()
    desk.say(1, "Hi! It depends on an evaluation. Can you come in this week?")
    assert kinds(desk) == ["handoff"], "the team answered: nobody is late"
    clock.advance(hours=3)
    desk.tick()
    assert kinds(desk) == ["handoff"], "the team wrote last, so nobody is waiting"

    desk.receive(Inbound("+1", "Thursday works."))
    desk.operator.take()
    clock.advance(minutes=60)
    desk.tick()
    (again,) = desk.operator.take()
    assert again.kind == "late" and again.reason.startswith("60 minutes waiting for a person")
    assert desk.release(1) and kinds(desk) == []


def test_an_urgent_call_has_its_own_limit(desk_of, clock):
    desk = desk_of()
    desk.receive(Inbound("+1", "My face is swollen and it hurts a lot"))
    clock.advance(minutes=10)
    desk.tick()
    late = desk.operator.take()[-1]
    assert (late.kind, late.urgent, late.subject) == ("late", True, "emergency")
    assert announce(late).startswith("URGENT. LATE. #1: 10 minutes waiting for a person; the limit is 10")


def test_a_wait_is_told_late_whatever_the_pass_over_the_agenda_met(desk_of, agenda, clock, monkeypatch):
    """The messages the desk starts come from someone else's system, and what waits on the team does not: a pass
    that breaks on the first still counts the second."""
    desk = desk_of(agenda=agenda)
    desk.receive(Inbound("+1", "My face is swollen and it hurts a lot"))
    desk.operator.take()
    clock.advance(minutes=10)

    def broken(*args):
        raise RuntimeError("something in the agenda nobody foresaw")

    monkeypatch.setattr(agenda, "between", broken)
    with pytest.raises(RuntimeError, match="nobody foresaw"):
        desk.tick()
    (late,) = desk.operator.take()
    assert (late.kind, late.urgent, late.subject) == ("late", True, "emergency")


def test_the_night_is_not_counted(desk_of, clock):
    desk = desk_of([call("route", subject="prices")])
    clock.advance(hours=8, minutes=50)  # Monday, 17:50
    desk.receive(Inbound("+1", "How much is an implant?"))
    desk.operator.take()
    clock.advance(hours=14, minutes=50)  # Tuesday, 08:40
    desk.tick()
    assert desk.operator.take() == [], "ten minutes on Monday and forty on Tuesday"
    clock.advance(minutes=10)
    desk.tick()
    assert desk.operator.take()[0].reason == "60 minutes waiting for a person; the limit is 60"


def test_a_reply_nobody_read_is_late_too(desk_of, config, clock):
    desk = desk_of(lookup(), [say(ANSWER)], config=with_mode(config, "information", "draft"))
    desk.receive(Inbound("+1", "What time do you open?"))
    desk.operator.take()
    clock.advance(minutes=31)
    desk.tick()
    (notice,) = desk.operator.take()
    assert (notice.kind, notice.draft_id) == ("late", 1) and notice.reason == "31 minutes waiting for draft 1 to be read; the limit is 30"
    assert announce(notice).endswith("> send 1 | send 1 new text | drop 1 reason")
    desk.approve(1)
    assert kinds(desk) == [], "sending the draft takes both out of the queue"


def test_without_limits_nobody_is_late(desk_of, config, clock):
    desk = desk_of([call("route", subject="prices")], config=dataclasses.replace(config, team=TeamConfig()))
    desk.receive(Inbound("+1", "How much is an implant?"))
    desk.operator.take()
    clock.advance(days=3)
    desk.tick()
    assert desk.operator.take() == []


# --- in the report


def test_the_report_says_how_long_the_team_took(desk_of, config, clock):
    desk = desk_of(
        [call("route", subject="prices")],
        lookup(),
        [say(ANSWER)],
        [call("route", subject="prices")],
        config=with_mode(config, "information", "draft"),
    )
    desk.receive(Inbound("+1", "How much is an implant?"))
    desk.receive(Inbound("+2", "What time do you open?"))
    clock.advance(minutes=20)
    desk.say(1, "It depends on an evaluation.")
    clock.advance(minutes=25)
    desk.approve(1)
    desk.receive(Inbound("+3", "How much is a crown?"))

    team = report(desk.store, None, desk.config)["team"]
    assert team["person"] == {
        "answered": 1,
        "waiting": 1,
        "p50_minutes": 20.0,
        "p95_minutes": 20.0,
        "limit_minutes": 60.0,
        "within_limit": {"answered": 1, "share": 1.0},
    }
    assert team["draft"]["answered"] == 1 and team["draft"]["p50_minutes"] == 45.0
    assert team["draft"]["within_limit"] == {"answered": 0, "share": 0.0}
    assert team["urgent"] == {
        "answered": 0,
        "waiting": 0,
        "p50_minutes": None,
        "p95_minutes": None,
        "limit_minutes": 10.0,
        "within_limit": {"answered": 0, "share": None},
    }

    text = render(report(desk.store, None, desk.config))
    rows = {line.split("  ")[0]: line.split()[-10:] for line in text.splitlines() if line.startswith(("a call", "a draft", "an urgent"))}
    assert rows["a call for a person"] == ["1", "1", "20", "min", "20", "min", "1", "of", "1", "(100%)"]
    assert rows["a draft to read"] == ["1", "0", "45", "min", "45", "min", "0", "of", "1", "(0%)"]
    assert "an urgent call" not in rows, "a kind of wait with nothing in it is left out"

    plain = report(desk.store)["team"]["person"]
    assert plain["limit_minutes"] is None and plain["within_limit"] is None, "without the configuration there is no limit to count against"
    assert "no limit" in render(report(desk.store))


def test_a_conversation_given_back_without_a_word_counts_as_answered(desk_of, clock):
    desk = desk_of([call("route", subject="prices")])
    desk.receive(Inbound("+1", "How much is an implant?"))
    clock.advance(minutes=15)
    desk.release(1)
    person = report(desk.store, None, desk.config)["team"]["person"]
    assert (person["answered"], person["waiting"], person["p50_minutes"]) == (1, 0, 15.0)
