"""The team's side as lines of text: what a notice says on a chat, and what each line the team writes does."""

from __future__ import annotations

import dataclasses

import pytest

from ai_frontdesk import Attachment, Inbound, parse_config
from ai_frontdesk.agenda import Person
from ai_frontdesk.mcp import McpError
from ai_frontdesk.team import HELP, TeamDesk, announce, card, who
from ai_frontdesk.testing import call, say

from conftest import lookup, with_mode
from test_config import parsed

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


def test_a_person_is_named_by_the_field_whose_role_is_the_name(desk_of, tmp_path):
    named = parse_config(parsed(registration=[{"name": "nome", "label": "Nome", "role": "name"}]), tmp_path)
    store = desk_of(config=named).store
    store.save_registration(store.contact("whatsapp", "12075550100").id, {"nome": "Maria Silva", "full_name": "M. S."})
    assert who(store.contact("whatsapp", "12075550100"), named.team) == "#1 Maria Silva"
    assert named.name_of({"nome": "Maria Silva"}) == "Maria Silva"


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
        "next appointment: Check-up and cleaning with Dr. Theo Lund on Wednesday, March 4, at 10:00 (booked)\n"
        "> say #2 text | back #2"
    )
    assert wrote == "#2 Bo Li wrote: please hurry\n> say #2 text | back #2"
    desk.receive(Inbound("+3", "I'd rather come in the morning, by the way"))
    assert told(desk) == ["#3, note: the agent left a note: Prefers mornings.\n> clear #3"]


def test_an_emergency_written_while_the_team_has_the_conversation_reads_as_an_urgent_call(desk_of, config):
    """What the team reads, not what the notice holds: URGENT and the phrase are in the text."""
    billing = dataclasses.replace(config.subjects["billing"], signals=("receipt",))
    desk = desk_of([call("route", subject="prices")], config=dataclasses.replace(config, subjects={**config.subjects, "billing": billing}))
    desk.receive(Inbound("+1", "how much is an implant?", name="Ada Byron"))
    desk.operator.take()
    desk.receive(Inbound("+1", "my gum is bleeding a lot"))
    (notice,) = desk.operator.take()
    urgent = announce(notice)
    assert urgent == (
        'URGENT. #1 Ada Byron needs a person [emergency]: the person wrote "bleeding" while the team had the conversation\n'
        "They wrote: my gum is bleeding a lot\n"
        "> say #1 text | back #1"
    )
    words = dataclasses.replace(config.team, messages={"urgent": "URGENTE. ", "they_wrote": "Escreveu: {text}"})  # pt-BR
    assert announce(notice, words).startswith("URGENTE. #1 Ada Byron needs a person [emergency]: the person wrote")  # pt-BR
    assert "\nEscreveu: my gum is bleeding a lot\n" in announce(notice, words), "in the words the team gave for a call"  # pt-BR
    (listed,), _ = TeamDesk(desk).handle("queue")
    assert listed.startswith("URGENT. #1 Ada Byron, waiting since ") and listed.endswith(urgent), "and the queue shows it so"
    desk.receive(Inbound("+1", "please hurry"))
    desk.receive(Inbound("+1", "and I still need my receipt"))
    assert told(desk) == [
        "#1 Ada Byron wrote: please hurry\n> say #1 text | back #1",
        "#1 Ada Byron wrote: and I still need my receipt\n> say #1 text | back #1",
    ], "what is no emergency is a line as before: in a conversation urgent by now, and with a phrase of a subject that is not"


def test_an_emergency_outside_the_teams_hours_is_told_so_whoever_has_the_conversation(desk_of, config, clock):
    desk = desk_of([call("route", subject="prices")])
    desk.receive(Inbound("+1", "how much is an implant?"))
    in_hours = desk.receive(Inbound("+1", "my gum is bleeding a lot"))
    assert [o.text for o in in_hours] == [config.message("emergency")], "Monday, 09:00: the team is there"
    clock.advance(hours=13)
    at_night = desk.receive(Inbound("+1", "the bleeding is worse"))
    assert [(o.text, o.kind) for o in at_night] == [(config.message("emergency"), "approved"), (config.message("away"), "approved")]
    called = desk.receive(Inbound("+2", "my gum is bleeding a lot"))
    assert [o.text for o in called][1:] == [o.text for o in at_night], "what someone the desk calls a person for is told then"
    assert desk.receive(Inbound("+1", "hello?")) == [], "and what is no emergency is still the team's, quietly"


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
    assert team.handle("withdraw 2") == (["Guidance 2 withdrawn."], []) and team.handle("withdraw 2") == (["No guidance 2 in force."], [])
    # `forget` is the shell's word for deleting a person: on the team's chat it is no command, and does nothing
    assert team.handle("forget 1") == ([HELP], []) and [g["id"] for g in desk.guidance()] == [1, 3] and desk.person(1)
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
    assert team.handle("say #9 hello") == (["Not done: the desk has no #9"], [])
    assert team.handle("say Ada hello") == (["Not done: a person goes by its number, and 'Ada' is not one"], [])
    assert team.handle("say #1") == ([HELP], []), "nothing to say is not a message"


def test_a_command_goes_on_past_a_line_break_as_past_a_space(desk_of, drafting):
    """On a phone, what follows the number is often written on the line below it."""
    desk = desk_of(lookup(), [say(ANSWER)], lookup(), [say(ANSWER)], lookup(), [say(ANSWER)], [say(SHORT)], config=drafting)
    team = TeamDesk(desk)
    desk.receive(Inbound("+1", "hours?", name="Ada Byron"))
    lines, (sent,) = team.handle(f"send 1\n{SHORT}")
    assert lines == ["Sent to #1 Ada Byron."] and (sent.text, sent.kind) == (SHORT, "team")
    desk.receive(Inbound("+1", "and on Saturday?"))
    _, (sent,) = team.handle("send\t#2\r\n\r\nSaturday, 9:00 to 13:00.\nSunday, closed.\n")
    assert sent.text == "Saturday, 9:00 to 13:00.\nSunday, closed.", (
        "a tab or an empty line parts as well, and a break inside the text is the text's"
    )
    desk.receive(Inbound("+1", "and on holidays?"))
    assert team.handle("drop\n3\nToo long.")[0] == ["Draft 3 dropped. `keep 3` makes that reason guidance for its subject."]
    assert team.handle("keep 3\n")[0] == ["Guidance 1 for `information` (2026-03-02): Too long."]
    assert team.handle("guide other\nGreet people by their name.")[0] == [
        "Guidance 2 for `other` (2026-03-02): Greet people by their name."
    ]
    _, (sent,) = team.handle("say #1\nClosed on holidays.")
    assert (sent.address, sent.text, sent.kind) == ("+1", "Closed on holidays.", "team")
    assert team.handle("who\nada\n") == (["#1 Ada Byron"], []), "and a break at the end is no part of what was written"
    assert team.handle("send soon\nplease") == (["Not done: a draft goes by its number, and 'soon' is not one"], []), (
        "the slip said back is the word that is no number, without the lines after it"
    )
    assert team.handle("say #1\n \n") == ([HELP], []) and team.handle("send\n") == ([HELP], []), "nothing after the break is nothing"


def test_a_persons_notes_and_files_are_cleared_by_their_number(desk_of, drafting):
    desk = desk_of(lookup(), [say(ANSWER)], config=drafting)
    team = TeamDesk(desk)
    desk.receive(Inbound("+1", "hours?", files=(Attachment("x-ray.png", "image/png", PNG),)))
    assert team.handle("clear #1") == (["1 cleared."], [])
    assert [n.kind for w in desk.queue() for n in w.items] == ["draft"], "a draft is not cleared: it is sent or dropped"
    assert team.handle("clear") == (["0 cleared."], [])


def test_anything_else_shows_what_can_be_written(desk_of):
    team = TeamDesk(desk_of())
    for line in ("", "hello", "send", "drop", "keep", "withdraw", "back", "who", "what is waiting?"):
        assert team.handle(line) == ([HELP], [])
    assert HELP.splitlines()[0].startswith("    queue") and "clear [#5]" in HELP and len(HELP.splitlines()) == 13


def test_what_is_written_for_a_number_and_is_none_is_the_teams_slip_in_the_desks_words(desk_of):
    """`str.isdigit` takes "²" for a digit and `int` does not, `int` gives up on thousands of digits, and the
    store keeps no number of twenty: the team was answered in Python's words, or the line was never answered."""
    desk = desk_of()
    team = TeamDesk(desk)
    desk.store.contact("whatsapp", "12075550100", "Ada Byron")
    late = "Not done: that number is past any the desk has given"
    for written in ("\u00b2", "9" * 19, "9" * 5000):
        slip = written == "\u00b2"
        assert team.handle(f"send {written}") == (
            [f"Not done: a draft goes by its number, and {written!r} is not one" if slip else late],
            [],
        )
        assert team.handle(f"back #{written}") == (
            [f"Not done: a person goes by its number, and {'#' + written!r} is not one" if slip else late],
            [],
        )
        assert team.handle(f"withdraw {written}") == (
            [f"Not done: a piece of guidance goes by its number, and {written!r} is not one" if slip else late],
            [],
        )
        assert team.handle(f"who {written}") == ([f"Nobody on record matches {written!r}."], []), (
            "a bare number that is nobody's is looked for"
        )
    assert team.handle("send " + "9" * 18) == (["Not done: no draft 999999999999999999"], []), "the largest there is, is a number"
    assert team.handle("back #001") == (["No one had taken #1 Ada Byron's conversation."], [])
    assert team.handle("who 1")[0][0].startswith("#1 Ada Byron (whatsapp 12075550100)")


def test_a_number_past_any_the_desk_counts_to_is_answered_in_a_sentence(desk_of, drafting):
    """A slip of the finger on a number ended in SQLite's OverflowError: a traceback in the console, and on a chat
    a line from the team that got no answer."""
    desk = desk_of(lookup(), [say(ANSWER)], config=drafting)
    desk.receive(Inbound("+1", "hours?", name="Ada Byron"))
    team, huge = TeamDesk(desk), "9" * 20
    late = "Not done: that number is past any the desk has given"
    for line in (
        f"send {huge}",
        f"drop #{huge} why",
        f"keep {huge}",
        f"withdraw {huge}",
        f"say #{huge} hi",
        f"back {huge}",
        f"clear {huge}",
    ):
        assert team.handle(line) == ([late], []), line
    assert team.handle(f"who #{huge}") == ([late], [])
    assert team.handle(f"who {huge}") == ([f"Nobody on record matches '{huge}'."], []), "a bare number may be a piece of a phone number"
    with pytest.raises(LookupError, match=f"the desk has no #{huge}"):
        desk.person(int(huge))
    assert team.handle(f"send {'9' * 5000}") == ([late], []), "nor is one longer than Python reads a number"
    # one digit less is a number like any other, that no draft has
    assert team.handle(f"send {'9' * 18}") == ([f"Not done: no draft {'9' * 18}"], [])
    said, sent = team.handle("send 1")
    assert said == ["Sent to #1 Ada Byron."] and [m.text for m in sent] == [ANSWER], "and a draft's own number still sends it"


def test_the_list_of_commands_names_them_as_the_team_writes_them(desk_of, config):
    named = dataclasses.replace(config.team, commands={"dispatch": "send", "lookup": "who", "l": "who"})
    team = TeamDesk(desk_of(config=dataclasses.replace(config, team=named)))
    (listed,), _ = team.handle("hello")
    lines = listed.splitlines()
    assert lines[2] == "    dispatch 12 new text   or rewritten", "the first name given to it, in the columns"
    assert lines[0].startswith("    queue ") and lines[-1].startswith("    lookup name   "), "a command with no other name keeps its own"
    assert len({line.index(line.split("   ")[-1].strip()) for line in lines}) == 1, "what each does starts at one column"


def test_the_teams_texts_in_portuguese_on_the_whatsapp_page_are_all_of_them(desk_of, config, tmp_path):
    """The set a Brazilian team copies: no text left in English, no command without its name, and each parses."""
    import tomllib
    from pathlib import Path

    from ai_frontdesk.config import COMMANDS, TEAM_TEXTS
    from ai_frontdesk.team import help_text

    page = (Path(__file__).resolve().parent.parent / "docs" / "WHATSAPP.md").read_text(encoding="utf-8")
    block = page.split("### In the team's language", 1)[1].split("```toml pt-BR\n", 1)[1].split("```", 1)[0]
    words = parse_config(parsed(team=tomllib.loads(block)["team"]), tmp_path).team
    assert set(words.messages) == set(TEAM_TEXTS)
    assert sorted(words.commands.values()) == sorted(COMMANDS) and all(words.name_of(c) != c for c in COMMANDS)
    listed = help_text(words).splitlines()
    assert listed[0].startswith("    fila   ") and listed[1].startswith("    enviar 12   ")  # pt-BR
    assert not any(line.split()[0] in COMMANDS for line in listed), "no command in the list goes by its English name"
    desk = desk_of(lookup(), [say(ANSWER)], config=with_mode(dataclasses.replace(config, team=words), "information", "draft"))
    desk.receive(Inbound("+1", "What time do you open?", name="Ada"))
    (notice,) = desk.operator.take()
    assert announce(notice, words).endswith("\n> enviar 1 | enviar 1 texto novo | descartar 1 motivo")  # pt-BR


# --- who a person is


def test_who_a_person_is_for_the_team(desk_of, agenda, clock):
    ada = Person("console", "+1", "Ada Byron")
    missed = agenda.book(ada, "Follow-up", "2026-03-02", "10:00", "Dr. Mara Quinn")
    clock.advance(hours=26)  # Tuesday, 11:00
    agenda.mark(missed.id, "missed")
    coming = agenda.book(ada, "Follow-up", "2026-03-09", "10:00", "Dr. Mara Quinn")
    desk = desk_of(
        [call("route", subject="scheduling"), call("confirm_appointment", appointment=coming.id)],
        [say("See you on Monday!")],
        [call("route", subject="prices")],
        agenda=agenda,
    )
    desk.store.save_registration(
        desk.store.contact("console", "+1", "Ada Byron").id, {"full_name": "Ada Byron", "birth_date": "1990-05-17"}
    )
    desk.receive(Inbound("+1", "yes, I'll be there on Monday"))
    desk.receive(Inbound("+1", "how much is an implant?"))
    team = TeamDesk(desk)
    assert team.handle("who #1") == (
        [
            "#1 Ada Byron (console +1)\n"
            "wrote first on 2026-03-03, last on 2026-03-03; 1 conversation, the last about prices (person)\n"
            "on record: Full name: Ada Byron; Date of birth: 1990-05-17\n"
            "missing from the record: What brings them in\n"
            "next appointment: Follow-up with Dr. Mara Quinn on Monday, March 9, at 10:00 (confirmed)\n"
            "last appointment: Follow-up with Dr. Mara Quinn on Monday, March 2, at 10:00 (missed)\n"
            "the last 180 days: 0 attended, 1 missed\n"
            "through the desk: booked 0, moved 0, cancelled 0, confirmed 1\n"
            "a person was needed in 1 of 2 turns\n"
            "now: a person has the conversation since 2026-03-03 11:00 [prices]"
        ],
        [],
    )
    # what the desk recorded of the agenda: a change the person made close to the time, and one the team made
    desk.store.record_change(1, coming.id, "moved", 5.0)
    desk.store.record_outreach(1, coming.id, "moved", "2026-03-10 10:00", "sent")
    lines = card(desk, desk.store.contact("console", "+1"))
    assert "through the desk: booked 0, moved 1, cancelled 0, confirmed 1; 1 of the changes less than a day before the appointment" in lines
    assert "changed by the team: moved 1, cancelled 0" in lines
    assert "attended" not in str(desk.model.requests), "the team reads it; the model is not shown it"


def test_who_someone_with_little_on_record_is(desk_of, drafting):
    desk = desk_of(lookup(), [say(ANSWER)], config=drafting)
    desk.receive(Inbound("+2", "hours?", files=(Attachment("card.png", "image/png", PNG),)))
    desk.store.request_document(1, "insurance_card")
    desk.store.set_opted_out(1, True)
    assert card(desk, desk.store.contact("console", "+2")) == [
        "#1 (console +2)",
        "wrote first on 2026-03-02, last on 2026-03-02; 1 conversation, the last about information (drafted)",
        "missing from the record: Full name, Date of birth, What brings them in",
        "documents: waiting for Insurance card; 1 file kept",
        "a person was needed in 0 of 1 turn",
        "asked for no messages the desk starts",
        "now: draft 1 waits to be read",
    ]
    assert card(desk, desk.store.contact("console", "+3")) == [
        "#2 (console +3)",
        "missing from the record: Full name, Date of birth, What brings them in",
    ], "someone who never wrote"


def test_finding_a_person_by_what_is_on_record(desk_of):
    desk = desk_of()
    store, team = desk.store, TeamDesk(desk)
    store.contact("whatsapp", "12075550100", "Ada Byron")
    store.save_registration(store.contact("whatsapp", "12075550101").id, {"full_name": "Bo Li", "email": "bo@example.com"})
    store.contact("whatsapp", "12075550102", "100% Ada_")
    assert team.handle("who ada") == (["#1 Ada Byron\n#3 100% Ada_"], [])
    assert team.handle("who bo@example") == (["#2 Bo Li"], []), "by a detail of the record"
    assert team.handle("who 5550101") == (["#2 Bo Li"], []), "by a piece of the number"
    assert team.handle("who Lovelace") == (["Nobody on record matches 'Lovelace'."], [])
    for written in ("full", "email", "name", '":', "{"):
        assert team.handle(f"who {written}") == ([f"Nobody on record matches {written!r}."], []), "how the record is kept is not in it"
    assert team.handle("who %") == (["#3 100% Ada_"], []) and team.handle("who a_") == (["#3 100% Ada_"], []), "a % or a _ is itself"
    assert team.handle("who #9") == (["Not done: the desk has no #9"], [])
    assert team.handle("who 2")[0][0].startswith("#2 Bo Li (whatsapp 12075550101)"), "a bare number that is someone's is theirs"


# --- in the team's own words


PORTUGUESE = {
    "messages": {
        "draft": "{person}, rascunho {draft} [{about}]:\n{text}",
        "answer_draft": "> {send} {draft} | {send} {draft} texto novo | {drop} {draft} motivo",
        "sent": "Enviado para {person}.",
        "dropped_keep": "Rascunho {draft} descartado. `{keep} {draft}` torna o motivo uma orientação do assunto.",  # pt-BR
        "nothing_waiting": "Nada esperando.",
        "card_wrote": "escreveu primeiro em {first}, por último em {last}",  # pt-BR
        "help": "    fila        o que espera\n    enviar 12   envia o rascunho 12",  # pt-BR
    },
    "commands": {"fila": "queue", "enviar": "send", "descartar": "drop", "guardar": "keep", "quem": "who"},  # pt-BR
    "language": "Brazilian Portuguese",
}


def test_the_team_reads_and_writes_in_its_own_words(desk_of, drafting):
    team_config = dataclasses.replace(drafting.team, **PORTUGUESE)
    desk = desk_of(
        lookup(),
        [say(ANSWER)],
        lookup(),
        [say(SHORT)],
        [say("Saturday, 9:00 to 13:00.")],
        config=dataclasses.replace(drafting, team=team_config),
    )
    team = TeamDesk(desk)
    assert team.handle("fila") == (["Nada esperando."], [])
    desk.receive(Inbound("+1", "What time do you open?", name="Ada"))
    (notice,) = desk.operator.take()
    assert (
        announce(notice, team_config)
        == f"#1 Ada, rascunho 1 [information]:\n{ANSWER}\n> enviar 1 | enviar 1 texto novo | descartar 1 motivo"
    )
    assert team.handle("enviar 1")[0] == ["Enviado para #1 Ada."], "an alias does what its command does"
    desk.receive(Inbound("+1", "And on Saturday?"))
    assert team.handle("drop 2 too long")[0] == ["Rascunho 2 descartado. `guardar 2` torna o motivo uma orientação do assunto."], (  # pt-BR
        "the command's own name still works, and the hint names the alias"
    )
    listed = team.handle("fila")[0][0]
    assert listed.startswith("#1 Ada, waiting since ") and "rascunho 3 [information]" in listed, "a text not given stays as it was"
    assert team.handle("quem #1")[0][0].splitlines()[1].startswith("escreveu primeiro em ")  # pt-BR
    assert team.handle("hello") == ([PORTUGUESE["messages"]["help"]], [])
    assert "The team reads Brazilian Portuguese. Write what is for them in Brazilian Portuguese" in str(desk.model.requests[0]["system"])
