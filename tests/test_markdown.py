"""A reply reaches the person without the marks of Markdown WhatsApp shows as they were typed (markdown.py)."""

from __future__ import annotations

import pytest

from ai_frontdesk import Inbound
from ai_frontdesk.knowledge import Passage
from ai_frontdesk.markdown import without_markdown
from ai_frontdesk.testing import say

from conftest import Shelf, lookup, with_mode

MARKED = "## Opening hours\n\nWe're open **Monday to Friday, 8:00 to 18:00**, and __Saturday 9:00 to 13:00__."
READ = "Opening hours\n\nWe're open Monday to Friday, 8:00 to 18:00, and Saturday 9:00 to 13:00."


@pytest.mark.parametrize(
    "written, read",
    [
        (MARKED, READ),
        ("**10:00** or **11:30**?", "10:00 or 11:30?"),
        ("***Closed*** on Sundays", "Closed on Sundays"),
        ("### **Tuesday, March 3**", "Tuesday, March 3"),
        ("See [our page](https://example.com/visit).", "See our page (https://example.com/visit)."),
        ("[https://example.com](https://example.com)", "https://example.com"),
        ("**[Call us](tel:+12075550142)**", "Call us (+12075550142)"),
        ("[ana@example.com](mailto:ana@example.com)", "ana@example.com"),
    ],
)
def test_the_marks_go_and_the_words_stay(written, read):
    assert without_markdown(written) == read


@pytest.mark.parametrize(
    "text",
    [
        "*Tuesday* at _10:00_",  # WhatsApp's own bold and italic
        "- 8:00 with Dr. Mara Quinn\n- 9:30 with Dr. Theo Lund",
        "* 8:00\n* 9:30",
        "Send it as exam__march__2026.pdf",
        "The price has a note**",
        "2 ** 3 ** 4",
        "You are #1 in line\n#2 is after you",
        "Bring [a photo ID] (or a passport)",
        "Type `stop` to end the messages",
        "",
    ],
)
def test_what_whatsapp_reads_and_what_is_no_mark_are_left_alone(text):
    assert without_markdown(text) == text


def test_the_person_gets_the_reply_without_the_marks_and_the_transcript_keeps_what_the_model_wrote(desk_of):
    desk = desk_of(lookup(), [say(MARKED)])
    out = desk.receive(Inbound("+1", "What time do you open?"))
    assert out[-1].text == READ
    assert desk.store.messages(1)[-1]["text"] == READ, "what is on file is what the person read"
    assert desk.store.transcript(1)[-1]["content"][-1]["text"] == MARKED, "the next request repeats the reply as it came"


def test_the_team_reads_the_draft_as_the_person_will(desk_of, config):
    desk = desk_of(lookup(), [say(MARKED)], config=with_mode(config, "information", "draft"))
    desk.receive(Inbound("+1", "What time do you open?"))
    (notice,) = desk.operator.take()
    assert notice.text == READ
    assert desk.approve(notice.draft_id).kind == "reply", "sent as it stands: nobody rewrote it"


def test_a_mark_hides_no_number_from_the_check(desk_of):
    desk = desk_of(lookup(), [say("A cleaning is $**9**5.")], [say("I can't say what a cleaning costs.")])
    desk.receive(Inbound("+1", "price of a cleaning?"))
    assert desk.store.turns()[0]["held"] == ["unsourced: $95"]


def test_an_address_a_document_states_is_sourced_however_the_link_was_written(desk_of):
    page = Passage("clinic:visiting.md#L9", "Visiting Harbor Dental > The way", "The map is at https://harbor.example/map")
    desk = desk_of(lookup(query="address"), [say("Here is [the map](https://harbor.example/map).")], knowledge=Shelf(page))
    assert desk.receive(Inbound("+1", "how do I get there?"))[-1].text == "Here is the map (https://harbor.example/map)."
    assert desk.store.turns()[0]["held"] == []
