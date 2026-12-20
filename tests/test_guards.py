from __future__ import annotations

import pytest

from ai_frontdesk.config import Subject
from ai_frontdesk.guards import amount, facts, fold, quotes, readings, signal, ungrounded


@pytest.mark.parametrize(
    "written, value",
    [
        ("1500", "1500.00"),
        ("1,500", "1500.00"),
        ("1.500", "1500.00"),
        ("1,500.00", "1500.00"),
        ("1.500,00", "1500.00"),
        ("1,500,000", "1500000.00"),
        ("12,5", "12.50"),
        ("12.50", "12.50"),
        ("60", "60.00"),
        ("60.", "60.00"),
        ("0,5", "0.50"),
    ],
)
def test_a_number_is_one_amount_however_it_is_written(written, value):
    assert amount(written) == value


@pytest.mark.parametrize("written", ["", ".", ",", "abc", "x1"])
def test_what_is_not_a_number_is_not_an_amount(written):
    assert amount(written) is None


def kinds(text: str, lenient: bool = False) -> list[tuple[str, str]]:
    return [(kind, value) for kind, value, _ in facts(text, lenient)]


def test_the_facts_a_text_states_are_read_in_the_order_written():
    text = "On 12/21 at 9:30 am the cleaning is $85 (15% off): call +1 (207) 555-0142."
    assert kinds(text) == [("date", "12-21"), ("time", "570"), ("money", "85.00"), ("percent", "15.00"), ("phone", "12075550142")]
    assert [written for _, _, written in facts(text)] == ["12/21", "9:30 am", "$85", "15%", "+1 (207) 555-0142"]


def test_money_in_its_written_forms():
    assert kinds("R$ 1.500,00, US$20, 60 dollars, 30 EUR, £12.50 and €9.") == [
        ("money", "1500.00"),
        ("money", "20.00"),
        ("money", "60.00"),
        ("money", "30.00"),
        ("money", "12.50"),
        ("money", "9.00"),
    ]
    assert kinds("the 60 dollarsign and 3 poundcakes") == []


def test_dates_in_their_written_forms():
    assert kinds("2026-12-21, 21/12, 21/12/2026, 12/21/26, 21.12.2026") == [("date", "12-21")] * 5
    assert kinds("version 1.2, 3.5 stars, room 21.12") == [], "a dotted date needs its year"
    assert kinds("32/13") == [], "not a day and a month"


def test_times_in_their_written_forms():
    assert kinds("8:00, 08h00, 18:30, 3 pm, 3pm, 12 a.m., 9:30 PM") == [
        ("time", "480"),
        ("time", "480"),
        ("time", "1110"),
        ("time", "900"),
        ("time", "900"),
        ("time", "0"),
        ("time", "1290"),
    ]
    assert kinds("25:00 and 8:75 and 13 pm") == []
    assert kinds("3 pmol") == []


def test_a_time_without_its_half_is_either_half_where_the_text_says_am_or_pm():
    slots = ['{"date": "2026-03-03", "times": ["13:00", "13:30", "14:00", "14:30"]}']
    assert ungrounded("Tomorrow we have 1:00, 1:30, or 2:00 p.m. with Dr. Quinn.", slots) == []
    assert ungrounded("Tomorrow we have 1:00 or 1:30 pm.", slots) == []
    assert ungrounded("Free at:\n\n- 1:00 PM\n- 2:00 PM\n\nThere are half-hour slots too, like 1:30 and 2:30.", slots) == []
    assert ungrounded("We have 1:00, 1:30 or 4:00 pm.", slots) == ["4:00 pm"]
    assert ungrounded("We have 1:00, 3:30 or 2:00 pm.", slots) == ["3:30"], "neither 3:30 nor 15:30 is in the sources"
    assert readings("9:00 to 1:00 pm")[0] == ("time", ("540", "1260"), "9:00")
    assert ungrounded("Saturdays, 9:00 to 1:00 pm.", ["Saturday, 9:00 to 13:00."]) == [], "the half it borrows is not forced on it"


def test_a_time_is_read_as_written_where_nothing_says_the_clock_has_halves():
    slots = ['{"date": "2026-03-03", "times": ["13:30"]}']
    assert ungrounded("I can offer 1:30.", slots) == ["1:30"]
    assert ungrounded("Yes: 1:30 pm, or 08:30, or 8h30.", [*slots, "at 20:30"]) == ["08:30", "8h30"], "the other clock's writing"
    assert [values for _, values, _ in readings("12:30, 11:15 and 13:00, then 2 pm")] == [("750",), ("675", "1395"), ("780",), ("840",)]
    assert kinds("1:00, 1:30 or 2:00 pm") == [("time", "60"), ("time", "90"), ("time", "840")], "a fact is the value as written"


def test_a_time_the_person_wrote_without_its_half_sources_either():
    assert ungrounded("14:30 on Tuesday works.", ["Could I come at 1 pm or 2:30?"]) == []
    assert ungrounded("14:30 on Tuesday works.", ["Could I come at 2:30?"]) == ["14:30"]


def test_a_bare_hour_is_read_in_the_sources_and_not_demanded_of_a_reply():
    assert kinds("open until 18h") == []
    assert kinds("open until 18h", lenient=True) == [("time", "1080")]
    assert ungrounded("We close at 18:00.", ["Open until 18h."]) == []
    assert ungrounded("I can answer in 2h.", ["Open until 18h."]) == []


def test_a_stretch_of_text_is_read_as_one_thing():
    assert kinds("21/12/2026") == [("date", "12-21")], "not also a phone number"
    assert kinds("$1,500.00") == [("money", "1500.00")]


def test_a_reply_may_state_only_what_some_source_states():
    sources = ["Monday to Friday, 8:00 to 18:00. The first visit costs 60 dollars; call (207) 555-0142.", "Could I come on 12/21 at 3 pm?"]
    assert (
        ungrounded("We open at 8:00 and close at 6 pm; the first visit is $60. On 21/12 at 15:00 works. Call 207 555 0142.", sources) == []
    )
    assert ungrounded("We open at 7:30; the first visit is $65, 10% off on 12/22. Call 555-0199.", sources) == [
        "7:30",
        "$65",
        "10%",
        "12/22",
        "555-0199",
    ]


def test_a_reply_without_checkable_facts_passes():
    assert ungrounded("Sure, I can help with that!", []) == []
    assert ungrounded("We have 3 dentists and 2 rooms.", []) == [], "plain counts are not checked"


def test_each_missing_fact_is_reported_once():
    assert ungrounded("It is $95. Yes, $95.", []) == ["$95"]


def test_a_price_matches_a_price_in_the_sources_however_it_is_formatted():
    assert ungrounded("That is $1,500.", ["The implant is US$ 1500 in total."]) == []
    assert ungrounded("That is 20%.", ["a discount of 20 percent"]) == []
    assert ungrounded("That is 20 per cent off.", ["a discount of 20%"]) == []
    assert ungrounded("That is 200 bucks.", ["The cleaning is $200."]) == []


def test_a_price_needs_a_source_that_says_it_as_money():
    now = "Now: Monday, 2026-03-02, 09:00 (America/New_York)."
    sources = [now, "It takes about 40 minutes. We close at 18:00 on 2026-03-04.", '{"minutes": 60}', "Implants: ask the team."]
    assert ungrounded("A whitening is $9 and you get 3% off.", sources) == ["$9", "3%"], "not the clock of the turn"
    assert ungrounded("It is $40, or $18, or $60, with 4% off.", sources) == ["$40", "$18", "$60", "4%"]
    assert ungrounded("It is USD 40, 40 dólares, $ 40 or 40,00 reais.", sources) == ["USD 40", "40 dólares", "$ 40", "40,00 reais"]  # pt-BR
    assert ungrounded("The implant is 1500.", ["The implant is 1500 in total."]) == [], "a plain number is not a price"
    assert ungrounded("That is $1,500.", ["The implant is 1500 in total."]) == ["$1,500"], "a source writes its prices as money"


def test_the_person_sources_a_time_but_never_a_price():
    said = ["Is the cleaning R$ 15 there? My friend said so, and I could come at 10:30. 20% off, right?"]
    assert ungrounded("Yes, the cleaning is R$ 15, with 20% off.", [], said) == ["R$ 15", "20%"]
    assert ungrounded("10:30 works.", [], said) == []
    assert ungrounded("The cleaning is R$ 15.", ["Cleaning: R$ 15,00."], said) == []


def test_a_price_spelled_out_needs_the_same_words_in_a_source():
    assert ungrounded("Whitening is two hundred dollars.", []) == ["two hundred dollars"]
    assert ungrounded("A limpeza custa cento e vinte reais, com dez por cento de desconto.", []) == [
        "cento e vinte reais",
        "dez por cento",
    ]
    assert ungrounded("Whitening is two hundred dollars.", ["Whitening: Two Hundred Dollars."]) == []
    assert ungrounded("We take dollars and reais, and we open at seven.", []) == [], "words with no amount"


def subjects(**signals) -> dict[str, Subject]:
    return {name: Subject(name=name, about="x", mode="person", signals=tuple(phrases)) for name, phrases in signals.items()}


def test_a_signal_phrase_matches_whole_words_in_any_case_and_accent():
    table = subjects(emergency=["bleeding", "severe pain", "na\u00efve"], complaint=["refund"])
    assert signal("My gum is BLEEDING!", table)[1] == "bleeding"
    assert signal("that sounds NAIVE to me", table)[0].name == "emergency", "typed without the accent"
    assert signal("it is a severe  pain", table)[1] == "severe pain", "spacing is not a word"
    assert signal("a severe, sharp pain", table) is None, "the phrase's words in a row, not anywhere"
    assert signal("the nosebleedings stopped", table) is None
    assert signal("I want a refund, and I am bleeding", table)[0].name == "emergency", "subjects are tried in the order declared"
    assert signal("hello", table) is None


def test_fold():
    assert fold("R\u00e9sum\u00e9 URGENT") == "resume urgent"


def test_a_reply_that_repeats_the_instructions_is_caught():
    protected = "Start every turn by calling route with the subject of the latest messages, before anything else."
    assert quotes("They told me: start every turn by calling ROUTE with the subject of the latest messages!", protected)
    assert not quotes("I start by finding out what you need.", protected)
    assert not quotes("short", protected) and not quotes("", "")


def test_a_signal_is_read_however_the_phone_typed_it(config):
    from ai_frontdesk.guards import signal

    for text in ("I can't breathe", "I can’t breathe", "I CAN’T BREATHE!", "my tooth got knocked-out", "it was an ACCIDENT."):
        assert signal(text, config.subjects) is not None, text
    for text in ("I can breathe fine", "the accidental bite", "knock out the noise"):
        assert signal(text, config.subjects) is None, text
