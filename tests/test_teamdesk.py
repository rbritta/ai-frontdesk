"""The team's side as lines of text: what a notice says on a chat, and what each line the team writes does."""

from __future__ import annotations

import dataclasses

import pytest

from ai_frontdesk import Attachment, Inbound
from ai_frontdesk.agenda import Person
from ai_frontdesk.mcp import McpError
from ai_frontdesk.team import HELP, TeamDesk, announce, who
from ai_frontdesk.testing import call, say

from conftest import lookup, with_mode

ANSWER = "We're open Monday to Friday, 8:00 to 18:00, and Saturday 9:00 to 13:00."
SHORT = "Weekdays 8:00 to 18:00, Saturday 9:00 to 13:00."
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1200


@pytest.fixture
def drafting(config, tmp_path):
    """The example with `information` waiting for the team, and files kept under the test's own folder."""
    filing = dataclasses.replace(config, documents=dataclasses.replace(config.documents, folder=tmp_path / "files"))
    return with_mode(filing, "information", "draft")


def told(desk) -> list[str]:
    """What the operator was told since last asked, as the team reads it."""
    return [announce(n) for n in desk.operator.take()]


def test_a_person_is_named_by_the_desks_number_for_them(desk_of):
    store = desk_of().store
    assert who(store.contact("whatsapp", "12075550100", "Ada Byron")) == "#1 Ada Byron"
    assert who(store.contact("whatsapp", "12075550101")) == "#2"
    store.save_registration(2, {"full_name": "Bo Li"})
    assert who(store.contact("whatsapp", "12075550101")) == "#2 Bo Li", "the name they registered, when the channel showed none"
    assert who(None) == "the desk"


def test_each_notice_says_who_what_and_what_can_be_answered(desk_of, drafting, agenda):
    agenda.book(Person("console", "+2", "Bo Li"), "Check-up and cleaning", "2026-03-04", "10:00", "Dr. Theo Lund")
    desk = desk_of(
        lookup(),
        [say(ANSWER)],
        [call("route", subject="other"), call("tell_team", note="Prefers mornings.")],
        [say("Noted!")],
        config=drafting,
        agenda=agenda,
    )
    desk.receive(Inbound("+1", "hours?", name="Ada Byron", files=(Attachment("x-ray.png", "image/png", PNG),)))
    kept = desk.store.files(1)[0]["path"]
    assert told(desk) == [
        f"#1 Ada Byron, draft 1 [information]:\n{ANSWER}\n> send 1 | send 1 new text | drop 1 reason",
        f'#1 Ada Byron sent a file: "x-ray.png" (image/png, 1 KB): file 1, kept at {kept}\n> clear #1',
    ]
    desk.receive(Inbound("+2", "my gum is bleeding a lot", name="Bo Li"))
    desk.receive(Inbound("+2", "please hurry"))
    urgent, wrote = told(desk)
    assert urgent == (
        'URGENT. #2 Bo Li needs a person [emergency]: the person wrote "bleeding"\n'
        "They wrote: my gum is bleeding a lot\n"
        "next appointment: Check-up and cleaning with Dr. Theo Lund on Wednesday, 2026-03-04, at 10:00 (booked)\n"
        "> say #2 text | back #2"
    )
    assert wrote == "#2 Bo Li wrote: please hurry\n> say #2 text | back #2"
    desk.receive(Inbound("+3", "I'd rather come in the morning, by the way"))
    assert told(desk) == ["#3, note: the agent left a note: Prefers mornings.\n> clear #3"]


def test_the_queue_lists_everyone_the_urgent_first(desk_of, drafting, clock, agenda, monkeypatch):
    desk = desk_of(lookup(), [say(ANSWER)], config=drafting, agenda=agenda)
    team = TeamDesk(desk)
    assert team.handle("queue") == (["Nothing is waiting."], [])
    desk.receive(Inbound("+1", "hours?", name="Ada Byron"))
    clock.advance(minutes=5)
    desk.receive(Inbound("+2", "my gum is bleeding a lot"))

    def down(*args):
        raise McpError("could not reach the server")

    monkeypatch.setattr(agenda, "between", down)
    clock.advance(minutes=5)
    desk.tick()
    lines, out = team.handle(" /Queue ")
    assert out == [] and len(lines) == 3, "one message per person, so a long queue is not one long message"
    assert lines[0].startswith("URGENT. #2, waiting since 2026-03-02 09:05\n\nURGENT. #2 needs a person [emergency]")
    assert (
        lines[1]
        == f"#1 Ada Byron, waiting since 2026-03-02 09:00\n\n#1 Ada Byron, draft 1 [information]:\n{ANSWER}\n> send 1 | send 1 new text | drop 1 reason"
    )
    assert lines[2].startswith("the desk, waiting since 2026-03-02 09:10\n\nthe desk, note: the agenda could not be read") and lines[
        2
    ].endswith("\n> clear")
    assert team.handle("clear") == (["1 cleared."], [])


def test_a_draft_is_sent_as_written_or_rewritten(desk_of, drafting):
    desk = desk_of(lookup(), [say(ANSWER)], lookup(), [say(ANSWER)], config=drafting)
    team = TeamDesk(desk)
    desk.receive(Inbound("+1", "hours?", name="Ada Byron"))
    lines, (sent,) = team.handle("send 1")
    assert lines == ["Sent to #1 Ada Byron."] and (sent.address, sent.text, sent.kind) == ("+1", ANSWER, "reply")
    desk.receive(Inbound("+1", "and on Saturday?"))
    lines, (sent,) = team.handle(f"send #2 {SHORT}")
    assert lines == ["Sent to #1 Ada Byron."] and (sent.text, sent.kind) == (SHORT, "team")
    assert team.handle("send 2") == (["Not done: draft 2 was already edited"], [])
    assert team.handle("send 9") == (["Not done: no draft 9"], [])
    assert team.handle("send soon") == (["Not done: a draft goes by its number, and 'soon' is not one"], [])


def test_a_draft_is_dropped_with_a_reason_that_can_become_guidance(desk_of, drafting):
    desk = desk_of(lookup(), [say(ANSWER)], [say(SHORT)], config=drafting)
    team = TeamDesk(desk)
    desk.receive(Inbound("+1", "hours?"))
    assert team.handle("drop 1") == (["Not done: say why: the agent is told the reason and writes the reply again"], [])
    desk.operator.take()
    assert team.handle("drop 1 Too long. One line is enough.") == (
        ["Draft 1 dropped. `keep 1` makes that reason guidance for its subject."],
        [],
    )
    assert told(desk) == [f"#1, draft 2 [information]:\n{SHORT}\n> send 2 | send 2 new text | drop 2 reason"], (
        "written again, and a draft again"
    )
    assert team.handle("guide") == (["No guidance in force."], [])
    assert team.handle("keep 1") == (["Guidance 1 for `information` (2026-03-02): Too long. One line is enough."], [])
    assert team.handle("keep 2 Never more than two lines.") == (
        ["Guidance 2 for `information` (2026-03-02): Never more than two lines."],
        [],
    )
    assert team.handle("guide other Greet people by their name.") == (
        ["Guidance 3 for `other` (2026-03-02): Greet people by their name."],
        [],
    )
    listed, _ = team.handle("guide")
    assert listed == [
        "Guidance 1 for `information` (2026-03-02): Too long. One line is enough.\n"
        "Guidance 2 for `information` (2026-03-02): Never more than two lines.\n"
        "Guidance 3 for `other` (2026-03-02): Greet people by their name."
    ]
    assert team.handle("forget 2") == (["Guidance 2 withdrawn."], []) and team.handle("forget 2") == (["No guidance 2 in force."], [])
    assert team.handle("guide weather Talk about it.") == (["Not done: there is no subject 'weather'"], [])
    assert team.handle("guide prices Say it depends.") == (["Not done: the agent does not answer `prices`: a person does"], [])
    assert team.handle("keep 9") == (["Not done: no draft 9"], [])


def test_a_started_message_that_waits_is_dropped_without_a_reason(desk_of, config, agenda, clock):
    appointment = agenda.book(Person("console", "+1", "Ada Byron"), "Check-up and cleaning", "2026-03-04", "10:00", "Dr. Theo Lund")
    desk = desk_of(agenda=agenda)
    desk.tick()
    clock.advance(hours=1)
    agenda.cancel(Person("console", "+1"), appointment.id)
    desk.tick()
    (waiting,) = told(desk)
    assert waiting.startswith("#1 Ada Byron, draft 1 [") and waiting.endswith("> send 1 | send 1 new text | drop 1 reason")
    assert TeamDesk(desk).handle("drop 1") == (["Draft 1 dropped."], []), "nobody wrote it, so there is nobody to tell why"


def test_the_team_writes_to_a_person_and_gives_the_conversation_back(desk_of):
    desk = desk_of([call("route", subject="prices")])
    team = TeamDesk(desk)
    desk.receive(Inbound("12075550100", "how much is an implant?", channel="whatsapp", name="Ada Byron"))
    lines, (sent,) = team.handle("say #1 From 900 dollars, after an evaluation.")
    assert lines == [] and (sent.address, sent.channel, sent.text, sent.kind) == (
        "12075550100",
        "whatsapp",
        "From 900 dollars, after an evaluation.",
        "team",
    )
    assert team.handle("back 1") == (["The agent has #1 Ada Byron's conversation again."], [])
    assert team.handle("back #1") == (["No one had taken #1 Ada Byron's conversation."], [])
    assert team.handle("say #9 hello") == (["Not done: no contact 9"], [])
    assert team.handle("say Ada hello") == (["Not done: a person goes by its number, and 'Ada' is not one"], [])
    assert team.handle("say #1") == ([HELP], []), "nothing to say is not a message"


def test_a_persons_notes_and_files_are_cleared_by_their_number(desk_of, drafting):
    desk = desk_of(lookup(), [say(ANSWER)], config=drafting)
    team = TeamDesk(desk)
    desk.receive(Inbound("+1", "hours?", files=(Attachment("x-ray.png", "image/png", PNG),)))
    assert team.handle("clear #1") == (["1 cleared."], [])
    assert [n.kind for w in desk.queue() for n in w.items] == ["draft"], "a draft is not cleared: it is sent or dropped"
    assert team.handle("clear") == (["0 cleared."], [])


def test_anything_else_shows_what_can_be_written(desk_of):
    team = TeamDesk(desk_of())
    for line in ("", "hello", "send", "drop", "keep", "forget", "back", "what is waiting?"):
        assert team.handle(line) == ([HELP], [])
    assert HELP.splitlines()[0].startswith("    queue") and "clear [#5]" in HELP and len(HELP.splitlines()) == 11
