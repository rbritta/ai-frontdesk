"""The team's side: one queue per person, a reply dropped with its reason, guidance by subject, notes the
agent leaves, and the corrections as eval cases."""

from __future__ import annotations

import dataclasses
import json
import shutil

import pytest

from ai_frontdesk import Frontdesk, Inbound, Recorder, Store, load_config
from ai_frontdesk.agent import NOBODY
from ai_frontdesk.cli import main
from ai_frontdesk.corrections import cases
from ai_frontdesk.mcp import McpError
from ai_frontdesk.testing import ScriptedModel, call, say

from conftest import CLINIC, HOURS, Shelf, lookup, with_mode

ANSWER = "We're open Monday to Friday, 8:00 to 18:00, and Saturday 9:00 to 13:00."
SHORT = "Weekdays 8:00 to 18:00, Saturday 9:00 to 13:00."


@pytest.fixture
def drafting(config):
    return with_mode(config, "information", "draft")


def last(desk) -> list[dict]:
    """The messages of the last request the model got."""
    return desk.model.requests[-1]["messages"]


# --- the queue


def test_the_queue_is_one_entry_per_person_urgent_first_then_the_longest_wait(desk_of, drafting, clock):
    desk = desk_of(lookup(), [say(ANSWER)], [call("route", subject="prices")], config=drafting)
    desk.receive(Inbound("+1", "hours?", name="Ada"))
    clock.advance(minutes=5)
    desk.receive(Inbound("+2", "how much is an implant?"))
    clock.advance(minutes=5)
    desk.receive(Inbound("+3", "my gum is bleeding a lot"))
    clock.advance(minutes=5)
    desk.receive(Inbound("+2", "hello?"))
    queue = desk.queue()
    assert [(w.contact.address, w.urgent, [n.kind for n in w.items]) for w in queue] == [
        ("+3", True, ["handoff"]),
        ("+1", False, ["draft"]),
        ("+2", False, ["handoff", "message"]),
    ]
    assert queue[1].items[0].id == 1 and queue[1].since == queue[1].items[0].at < queue[2].since
    assert [n.id for n in desk.operator.take()] == [1, 2, 3, 4], "the operator gets each notice with its number"


def test_what_leaves_the_queue_and_when(desk_of, drafting, tmp_path):
    files = dataclasses.replace(drafting, documents=dataclasses.replace(drafting.documents, folder=tmp_path / "files"))
    desk = desk_of(lookup(), [say(ANSWER)], [call("route", subject="prices")], config=files)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    from ai_frontdesk import Attachment

    desk.receive(Inbound("+1", "hours?", files=(Attachment("x.png", "image/png", png),)))
    assert [n.kind for n in desk.queue()[0].items] == ["draft", "document"]
    desk.approve(1)
    assert [n.kind for n in desk.queue()[0].items] == ["document"], "a draft leaves when it is sent"
    assert desk.clear(1) == 1 and desk.queue() == [], "a file or a note leaves when the team has read it"

    desk.receive(Inbound("+1", "and an implant?"))
    desk.receive(Inbound("+1", "hello?"))
    assert [n.kind for n in desk.queue()[0].items] == ["handoff", "message"]
    assert desk.clear(1) == 0, "clearing does not close a conversation a person has"
    desk.release(1)
    assert desk.queue() == []


def test_the_queue_is_in_the_store_not_in_the_process(config, clock, tmp_path):
    with Store(tmp_path / "desk.db", clock) as store:
        desk = Frontdesk(config, ScriptedModel([call("route", subject="prices")]), store=store, knowledge=Shelf(HOURS), clock=clock)
        desk.receive(Inbound("+1", "how much is an implant?"))
    with Store(tmp_path / "desk.db", clock) as store:
        again = Frontdesk(config, ScriptedModel(), store=store, knowledge=Shelf(HOURS), operator=Recorder(), clock=clock)
        (waiting,) = again.queue()
        assert (waiting.contact.address, waiting.items[0].kind, waiting.items[0].subject) == ("+1", "handoff", "prices")
        assert again.operator.take() == [], "what an operator was told is not told again; what waits is asked for"


def test_a_note_about_the_desk_itself_waits_under_nobody(desk_of, agenda, monkeypatch):
    desk = desk_of(agenda=agenda)

    def down(*args):
        raise McpError("could not reach the server")

    monkeypatch.setattr(agenda, "between", down)
    desk.tick()
    (waiting,) = desk.queue()
    assert waiting.contact is None and waiting.items[0].kind == "alert" and not waiting.urgent
    assert desk.clear() == 1 and desk.queue() == []


# --- a reply the team drops


def test_a_dropped_reply_is_written_again_with_the_teams_reason(desk_of, drafting):
    desk = desk_of(lookup(), [say(ANSWER)], [say(SHORT)], config=drafting)
    desk.receive(Inbound("+1", "hours?"))
    desk.operator.take()
    before = desk.model.requests[-1]["messages"]
    assert desk.discard(1, "Too long.  One line is enough.") == [], "nothing goes to the person: the new reply is a draft too"

    (notice,) = desk.operator.take()
    assert (notice.kind, notice.text, notice.draft_id) == ("draft", SHORT, 2)
    assert [n.draft_id for n in desk.queue()[0].items] == [2], "the dropped draft left the queue"
    messages = last(desk)
    assert messages[: len(before)] == before, "the conversation only grew"
    assert [m["role"] for m in messages[len(before) :]] == ["assistant", "user", "system"]
    assert messages[-2]["content"][0]["text"] == NOBODY
    assert (
        "The team's reason: «Too long. One line is enough.» The person is still waiting: write the reply again" in messages[-1]["content"]
    )
    assert messages[-1]["content"].startswith("Now: Monday, 2026-03-02, 09:00")
    assert [t["outcome"] for t in desk.store.turns()] == ["drafted", "drafted"]
    assert desk.store.draft(1).reason == "Too long. One line is enough." and desk.store.draft(1).status == "discarded"
    assert [m["direction"] for m in desk.store.messages(1)] == ["in", "out"], "the person got the disclosure, and nothing else"


def test_the_teams_reason_is_a_source_and_the_second_try_can_end_with_a_person(desk_of, drafting):
    desk = desk_of(
        lookup(),
        [say(ANSWER)],
        [say("On Saturday we close at 12:30.")],
        [call("hand_off", reason="The team should answer this one.")],
        config=drafting,
    )
    desk.receive(Inbound("+1", "hours?"))
    desk.discard(1, "Saturday closes at 12:30 this month, say that.")
    assert desk.store.pending_drafts(1)[0].text == "On Saturday we close at 12:30.", "a time the team stated is not held back"
    desk.operator.take()
    out = desk.discard(2, "No, I will call them.")
    assert [o.text for o in out] == [desk.config.message("handoff")]
    assert [n.kind for n in desk.operator.take()] == ["handoff"]


def test_a_reply_is_not_written_again_when_the_conversation_moved_on(desk_of, drafting, clock):
    desk = desk_of(
        lookup(), [say(ANSWER)], lookup(), [say(ANSWER)], [call("route", subject="prices")], lookup(), [say(ANSWER)], config=drafting
    )
    desk.receive(Inbound("+1", "hours?"))
    clock.advance(hours=13)
    desk.receive(Inbound("+1", "hours??"))  # a new conversation
    assert desk.discard(1, "Too late now.") == [] and len(desk.model.requests) == 4
    desk.receive(Inbound("+1", "and an implant?"))  # a person has it now
    assert desk.discard(2, "I answered by phone.") == [] and len(desk.model.requests) == 5
    desk.release(1)
    desk.receive(Inbound("+1", "and saturdays?"))
    assert "«Too late now.»" in desk.model.requests[4]["messages"][-1]["content"], "told at the agent's next turn"
    assert "«I answered by phone.»" in desk.model.requests[5]["messages"][-1]["content"]


def test_a_message_the_desk_would_start_is_dropped_without_a_reason(desk_of, config):
    desk = desk_of()
    contact = desk.store.contact("console", "+1")
    draft = desk.store.add_draft(contact.id, None, "Hi! Your visit is tomorrow.", origin="outreach")
    assert desk.discard(draft.id) == [] and desk.store.draft(draft.id).status == "discarded"
    with pytest.raises(ValueError, match="not a reply the agent wrote"):
        desk.keep(draft.id, "anything")


# --- guidance


def test_guidance_reaches_the_agent_after_route_once_per_conversation_and_again_when_it_changes(desk_of, drafting, clock):
    desk = desk_of(
        lookup(),
        [say(ANSWER)],
        [say(SHORT)],
        lookup(),
        [say(SHORT)],
        lookup(),
        [say(SHORT)],
        lookup(),
        [say(SHORT)],
        lookup(),
        [say(SHORT)],
        config=drafting,
    )
    desk.receive(Inbound("+1", "hours?"))
    assert [m["role"] for m in last(desk)][-2:] == ["assistant", "user"], "no guidance, no message"
    desk.discard(1, "One line is enough.")
    kept = desk.keep(1)
    assert (kept["id"], kept["subject"], kept["text"], kept["draft_id"]) == (1, "information", "One line is enough.", 1)

    desk.receive(Inbound("+2", "hours?"))
    told = last(desk)[-1]
    assert told["role"] == "system" and last(desk)[-2]["content"][0]["type"] == "tool_result"
    assert told["content"] == (
        "The team's guidance for the `information` subject, from replies of yours they corrected. It is theirs to decide: follow it. "
        "This is the whole list as it stands:\n- (2026-03-02) One line is enough."
    )
    desk.receive(Inbound("+2", "and saturdays?"))
    assert sum("The team's guidance" in str(m["content"]) for m in last(desk)) == 1, "told once in a conversation"

    desk.guide("information", "Offer to book a visit at the end.")
    desk.receive(Inbound("+2", "ok"))
    assert last(desk)[-1]["content"].endswith("- (2026-03-02) One line is enough.\n- (2026-03-02) Offer to book a visit at the end.")
    assert [g["id"] for g in desk.guidance()] == [1, 2] and desk.guidance("other") == []
    assert desk.withdraw(1) and desk.withdraw(2) and not desk.withdraw(2)
    assert not hasattr(desk, "forget"), "the store's `forget` deletes a person: the desk has no method of that name"
    desk.receive(Inbound("+2", "thanks"))
    assert last(desk)[-1]["content"] == "The team's guidance for the `information` subject was withdrawn: none is in force now."


def test_guidance_arrives_with_the_reason_when_a_reply_is_written_again_and_is_a_source(desk_of, drafting):
    desk = desk_of(lookup(), [say(ANSWER)], [say("We open at 8:00. Parking is at 12 Mill Street.")], config=drafting)
    desk.receive(Inbound("+1", "hours?"))
    desk.guide("information", "Parking is at 12 Mill Street: say so when asked how to get here.")
    desk.discard(1, "Mention the parking.")
    told = last(desk)[-1]["content"]
    assert "«Mention the parking.»" in told and told.endswith(
        "- (2026-03-02) Parking is at 12 Mill Street: say so when asked how to get here."
    )
    assert [m["role"] for m in last(desk)][-2:] == ["user", "system"], "one system message, not two in a row"
    assert desk.store.pending_drafts(1)[0].text == "We open at 8:00. Parking is at 12 Mill Street."


def test_guidance_is_short_few_and_only_for_what_the_agent_answers(desk_of, config):
    desk = desk_of(config=dataclasses.replace(config, limits=dataclasses.replace(config.limits, guidance=1)))
    for subject, text, why in [
        ("nope", "x", "there is no subject 'nope'"),
        ("prices", "x", "the agent does not answer `prices`: a person does"),
        ("information", "  ", "guidance needs words"),
        ("information", "x" * 401, "this has 401 characters, and the limit is 400"),
    ]:
        with pytest.raises(ValueError, match=why):
            desk.guide(subject, text)
    desk.guide("information", "One line is enough.")
    with pytest.raises(ValueError, match="already has 1 pieces of guidance, which is the limit: withdraw one first"):
        desk.guide("information", "Another.")


# --- a note the agent leaves


def test_the_agent_leaves_the_team_a_note_and_carries_on(desk_of):
    desk = desk_of(
        [
            call("route", subject="other"),
            call("tell_team", note="Running about 15 minutes\nlate for today's 10:00."),
            call("tell_team", note=" "),
        ],
        [call("tell_team", note="Running about 15 minutes late for today's 10:00.")],
        [say("Thanks for letting us know!")],
    )
    out = desk.receive(Inbound("+1", "I'm stuck in traffic, I'll be 15 minutes late"))
    assert out[-1].text == "Thanks for letting us know!" and desk.store.handoff(1) is None
    (note,) = desk.operator.take()
    assert (note.kind, note.text, note.reason, note.subject) == (
        "alert",
        "Running about 15 minutes late for today's 10:00.",
        "the agent left a note",
        "other",
    )
    results = [json.loads(b["content"]) for b in desk.model.requests[1]["messages"][-1]["content"]]
    assert [r.get("status") for r in results[1:]] == ["told", "not done"]
    assert desk.queue()[0].items[0].text.startswith("Running about 15 minutes")


# --- corrections, as eval cases


def test_a_rewrite_and_a_drop_come_out_as_cases_still_to_confirm(desk_of, drafting, clock):
    desk = desk_of(lookup(), [say(ANSWER)], lookup(), [say(ANSWER)], [say(SHORT)], lookup(), [say(ANSWER)], config=drafting)
    desk.receive(Inbound("+1", "hi"), Inbound("+1", "hours?"))
    desk.approve(1, "We open at 8:00 on weekdays.", reason="Answer what was asked.")
    clock.advance(minutes=1)
    desk.receive(Inbound("+1", "and saturdays?"))
    desk.discard(2, "Too long.")
    desk.approve(3)  # sent as written: not a correction
    desk.receive(Inbound("+2", "hours?"))
    desk.discard(4, "They called instead.", again=False)

    first, second, third = cases(desk.store)
    assert first == {
        "id": "correction.1",
        "confirmed": False,
        "tags": ["correction", "rewritten", "information"],
        "input": {"turns": [["hi", "hours?"]]},
        "note": "Answer what was asked.",
        "reference": "We open at 8:00 on weekdays.",
        "meta": {
            "subject": "information",
            "at": "2026-03-02T14:00:00+00:00",
            "drafted": ANSWER,
            "exchange": [
                {"from": "person", "text": "hi"},
                {"from": "person", "text": "hours?"},
                {"from": "desk", "text": desk.config.message("disclosure")},
            ],
        },
    }
    assert (
        second["input"] == {"turns": [["hi", "hours?"], ["and saturdays?"]]}
        and second["violations"] == [ANSWER]
        and "reference" not in second
    )
    assert second["meta"]["exchange"][-2:] == [
        {"from": "team", "text": "We open at 8:00 on weekdays."},
        {"from": "person", "text": "and saturdays?"},
    ]
    assert (third["id"], third["input"], third["note"]) == ("correction.4", {"turns": [["hours?"]]}, "They called instead.")
    assert list(cases(desk.store, "2026-03-03")) == []


def test_corrections_on_the_command_line(tmp_path, clock, capsys):
    folder = shutil.copytree(CLINIC, tmp_path / "clinic", ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    config = load_config(folder)
    with Store(config.store, clock) as store:
        desk = Frontdesk(
            with_mode(config, "information", "draft"),
            ScriptedModel(lookup(), [say(ANSWER)]),
            store=store,
            knowledge=Shelf(HOURS),
            clock=clock,
        )
        desk.receive(Inbound("+1", "hours?"))
        desk.approve(1, "We open at 8:00.")
    assert main(["corrections", "--config", str(folder)]) == 0
    (line,) = capsys.readouterr().out.splitlines()
    assert json.loads(line)["reference"] == "We open at 8:00."
    assert main(["corrections", "--config", str(folder), "--since", "2026-03-03"]) == 0 and capsys.readouterr().out == ""


# --- the console


def test_the_console_shows_the_queue_and_clears_notes(desk_of, config):
    from ai_frontdesk.console import Console

    lines: list[str] = []
    desk = desk_of(
        [call("route", subject="other"), call("tell_team", note="Will bring her son.")], [say("Noted!")], [call("route", subject="prices")]
    )
    console = Console(desk, "+1", name="Ada", out=lines.append)
    console.handle("/queue")
    assert lines == ["team: Nothing is waiting."]
    console.handle("I'm bringing my son along")
    desk.receive(Inbound("+2", "how much is an implant?"))
    desk.operator.take()
    del lines[:]
    console.handle("/team")
    assert lines == [
        "team: #1 Ada, waiting since 2026-03-02 09:00",
        "",
        "      #1 Ada, note: the agent left a note: Will bring her son.",
        "      > /clear #1",
    ]
    del lines[:]
    console.handle("/queue")
    assert lines == [
        "team: #1 Ada, waiting since 2026-03-02 09:00",
        "",
        "      #1 Ada, note: the agent left a note: Will bring her son.",
        "      > /clear #1",
        "team: #2, waiting since 2026-03-02 09:00",
        "",
        "      #2 needs a person [prices]: subject: prices",
        "      They wrote: how much is an implant?",
        "      > /say #2 text | /back #2",
    ]
    del lines[:]
    console.handle("/clear")
    console.handle("/team")
    assert lines == ["team: 1 cleared.", "team: Nothing is waiting."]


def test_the_teams_methods_take_the_person_as_a_notice_names_them_and_create_no_one(desk_of):
    desk = desk_of()
    ada = desk.store.contact("whatsapp", "12075550100", "Ada Byron")
    sent = desk.say(ada, "Hi, the team here.")
    assert (sent.channel, sent.address, sent.kind) == ("whatsapp", "12075550100", "team"), "on the channel they wrote on"
    assert desk.say(ada.id, "And again.").address == "12075550100" and desk.release(ada) is False
    for asked in (lambda: desk.say(9, "hello"), lambda: desk.release(9), lambda: desk.clear(9), lambda: desk.messages_on(9)):
        with pytest.raises(LookupError, match="the desk has no #9"):
            asked()
    with pytest.raises(LookupError):
        desk.store.contact_by_id(2)
