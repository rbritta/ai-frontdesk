from __future__ import annotations

import dataclasses
import json
from datetime import date

import pytest

from ai_frontdesk import Store
from ai_frontdesk.config import Field
from ai_frontdesk.testing import call
from ai_frontdesk.tools import ToolBox, Turn, clean, missing, obj, problem

from conftest import HOURS, Shelf, with_mode

TODAY = date(2026, 3, 2)


@pytest.fixture
def box(config, clock):
    with Store(":memory:", clock) as store:
        yield ToolBox(config, store, Shelf(HOURS))


def turn_of(box: ToolBox, address: str = "+1") -> Turn:
    return Turn(contact=box.store.contact("console", address), today=TODAY)


def body(result: dict) -> dict:
    return json.loads(result["content"])


def test_the_input_check_that_does_not_depend_on_strict_tool_use():
    schema = obj({"subject": {"type": "string", "enum": ["a", "b"]}, "note": {"type": "string"}}, ["subject"])
    assert problem(schema, {"subject": "a"}) is None
    assert problem(schema, {"subject": "a", "note": "x"}) is None
    assert problem(schema, "a") == "the input must be an object"
    assert problem(schema, {"subject": "a", "who": "x"}) == "unknown field 'who'"
    assert problem(schema, {"note": "x"}) == "the field 'subject' is missing"
    assert problem(schema, {"subject": 3}) == "the field 'subject' must be text"
    assert problem(schema, {"subject": "c"}) == "'subject' must be one of: a, b"


def test_the_tools_a_deployment_gets(box, config):
    names = [t["name"] for t in box.definitions()]
    assert names == ["route", "search_info", "hand_off", "tell_team", "save_registration", "request_document", "file_document"]
    assert box.definitions()[0]["input_schema"]["properties"]["subject"]["enum"] == list(config.subjects)
    assert set(box.definitions()[4]["input_schema"]["properties"]) == {f.name for f in config.registration}
    assert box.definitions()[4]["input_schema"]["required"] == []


def test_without_registration_fields_there_is_no_registration_tool(config, clock):
    with Store(":memory:", clock) as store:
        assert "save_registration" not in ToolBox(dataclasses.replace(config, registration=()), store).tools


def test_every_call_gets_a_result_in_the_order_asked(box):
    turn = turn_of(box)
    calls = [call("search_info", query="hours"), call("nope"), call("route", subject="information"), call("route", subject="wrong")]
    results = box.run(turn, calls)
    assert [r["tool_use_id"] for r in results] == [c["id"] for c in calls]
    assert body(results[0])["passages"][0]["ref"] == HOURS.ref, "route ran first, so the search was allowed"
    assert results[1]["is_error"] and "no tool named 'nope'" in results[1]["content"]
    assert body(results[2]) == {"subject": "information", "answered_by": "you"}
    assert results[3]["is_error"] and "must be one of" in results[3]["content"]
    assert turn.tools == ["route", "search_info"] and turn.subject.name == "information"


def test_route_says_who_answers(box, config, clock):
    assert body(box.run(turn_of(box), [call("route", subject="prices")])[0])["answered_by"] == "a person"
    with Store(":memory:", clock) as store:
        drafting = ToolBox(with_mode(config, "information", "draft"), store)
        assert (
            body(drafting.run(turn_of(drafting), [call("route", subject="information")])[0])["answered_by"]
            == "you, after the team reads it"
        )


def test_a_search_that_finds_nothing_says_not_to_answer_from_memory(config, clock):
    with Store(":memory:", clock) as store:
        for knowledge in (None, Shelf()):
            box = ToolBox(config, store, knowledge)
            turn = turn_of(box)
            result = body(box.run(turn, [call("route", subject="information"), call("search_info", query="parking")])[1])
            assert result["passages"] == [] and "Do not answer from memory" in result["note"]


def test_the_first_search_that_finds_nothing_asks_for_other_words_and_the_next_for_the_team(config, clock):
    """Told to give up at once, a model that asked for the "clinic address" handed the question to a person,
    with the address in a document that says "where we are"."""
    with Store(":memory:", clock) as store:

        def notes(knowledge, *steps):
            """What each search is told, by the step of the turn that asked for it."""
            box = ToolBox(config, store, knowledge)
            turn = turn_of(box)
            box.run(turn, [call("route", subject="information")])
            return [[body(r).get("note", "") for r in box.run(turn, [call("search_info", query=q) for q in step])] for step in steps]

        [first], [second], [third] = notes(Shelf(), ["clinic address"], ["where are you"], ["directions"])
        assert "search once more" in first and "in the language it is written in" in first and "the team" not in first
        assert "search" not in second.lower() and "offer to pass the question to the team" in second
        assert third == second
        assert notes(Shelf(), ["address", "wheelchair"], ["where we are"]) == [[first, first], [second]], (
            "asked together, neither was told yet"
        )
        assert notes(None, ["clinic address"]) == [[second]], "with no documents, there is nothing to look for in other words"


def test_the_search_asks_for_as_many_passages_as_configured(config, clock):
    with Store(":memory:", clock) as store:
        box = ToolBox(dataclasses.replace(config, passages=1), store, Shelf(HOURS, HOURS, HOURS))
        result = body(box.run(turn_of(box), [call("route", subject="information"), call("search_info", query="x")])[1])
        assert len(result["passages"]) == 1


def test_hand_off_ends_the_turn_once(box):
    turn = turn_of(box)
    results = box.run(turn, [call("route", subject="other"), call("hand_off", reason="  Wants a job.  "), call("hand_off", reason="again")])
    assert (turn.ended, turn.reason) == ("handoff", "Wants a job.")
    assert results[2]["content"] == "Not run: a person has taken this conversation."


def test_registration_goes_to_whoever_wrote(box):
    ada, bo = turn_of(box, "+1"), turn_of(box, "+2")
    box.run(ada, [call("route", subject="registration"), call("save_registration", full_name="Ada Byron", reason="a cleaning")])
    result = body(
        box.run(
            bo, [call("route", subject="registration"), call("save_registration", full_name="Bo Li", birth_date="2030-01-01", email="bo@")]
        )[1]
    )
    assert result == {
        "saved": {"full_name": "Bo Li"},
        "rejected": {"birth_date": "a date in the future, or before 1900", "email": "not an email address"},
        "still_missing": ["birth_date", "reason"],
    }
    assert box.store.contact("console", "+1").registration == {"full_name": "Ada Byron", "reason": "a cleaning"}
    assert box.store.contact("console", "+2").registration == {"full_name": "Bo Li"}


def test_a_registration_call_with_nothing_in_it_says_what_is_missing(box):
    result = body(box.run(turn_of(box), [call("route", subject="registration"), call("save_registration")])[1])
    assert result["saved"] == {} and result["still_missing"] == ["full_name", "birth_date", "reason"]


@pytest.mark.parametrize(
    "kind, raw, kept, why",
    [
        ("text", "  Ada   Byron ", "Ada Byron", None),
        ("text", "   ", "", "empty"),
        ("text", "x" * 201, "", "too long"),
        ("date", "1990-05-17", "1990-05-17", None),
        ("date", "17/05/1990", "", "not a date"),
        ("date", "1890-01-01", "", "before 1900"),
        ("date", "2026-03-03", "", "in the future"),
        ("date", "2026-03-02", "2026-03-02", None),
        ("phone", "+1 (207) 555-0142", "+12075550142", None),
        ("phone", "207 555 0142", "2075550142", None),
        ("phone", "555", "", "not a phone number"),
        ("email", "Ada@Example.ORG", "ada@example.org", None),
        ("email", "ada at example", "", "not an email address"),
    ],
)
def test_a_registration_value_is_kept_clean_or_refused_with_the_reason(kind, raw, kept, why):
    value, problem_found = clean(Field("f", "F", kind), raw, TODAY)
    assert value == kept
    assert problem_found is None if why is None else why in problem_found


def test_what_is_still_missing_counts_only_required_fields():
    fields = (Field("a", "A"), Field("b", "B", required=False), Field("c", "C"))
    assert missing(fields, {"a": "x"}) == ["c"] and missing(fields, {"a": "x", "c": "y"}) == []
