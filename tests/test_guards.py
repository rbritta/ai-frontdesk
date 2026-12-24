from __future__ import annotations

import dataclasses
from datetime import date

import pytest

from ai_frontdesk import Inbound, guards
from ai_frontdesk.config import Subject
from ai_frontdesk.guards import amount, facts, fold, number_in, quotes, readings, signal, ungrounded
from ai_frontdesk.testing import call, say

from conftest import IN_ONE_PASS, growth, lookup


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
        ("3k", "3000.00"),
        ("1,2 mil", "1200.00"),  # pt-BR
        ("3 thousand", "3000.00"),
        ("3 Grand", "3000.00"),
        ("2.5thousand", "2500.00"),
    ],
)
def test_a_number_is_one_amount_however_it_is_written(written, value):
    assert amount(written) == value


@pytest.mark.parametrize("written", ["", ".", ",", "abc", "x1", "k", "3 km", "3 grands", "3 mill", "thousand", "3 mil reais"])  # pt-BR
def test_what_is_not_a_number_is_not_an_amount(written):
    assert amount(written) is None


def kinds(text: str, lenient: bool = False, numbers: bool = False) -> list[tuple[str, str]]:
    """The facts a text states, without its plain numbers unless asked: the tests of a form read that form."""
    return [(kind, value) for kind, value, _ in facts(text, lenient) if numbers or kind not in ("number", "count")]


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


def test_a_bare_hour_is_read_in_the_sources_and_in_a_reply_only_where_it_is_the_clock():
    assert kinds("back in 2h") == []
    assert kinds("back in 2h", lenient=True) == [("time", "120")]
    assert ungrounded("We close at 18:00.", ["Open 18h."]) == []
    assert ungrounded("I can answer in 2h.", ["Open 18h."]) == []
    assert kinds("open until 18h") == [("time", "1080")], "after the word that places it, it is an hour in a reply too"
    assert kinds("open 18h") == [("time", "1080")], "and after one that opens or closes"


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
    assert ungrounded("We take dollars and reais.", []) == [], "words with no amount"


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


def test_a_signal_is_read_however_the_refusal_in_it_is_typed():
    table = subjects(emergency=["can't breathe", "does not stop bleeding"])
    for text in (
        "I cant breathe",
        "I cannot breathe",
        "i can not breathe",
        "I can t breathe",
        "can`t breathe",
        "I CANNOT BREATHE!!",
        "it doesn't stop bleeding",
        "it doesnt stop bleeding",
    ):
        assert signal(text, table) is not None, text
    for text in ("I do not feel my jaw", "I dont feel my jaw", "I don’t feel my jaw"):
        assert signal(text, subjects(emergency=["don't feel my jaw"])) is not None, text
    for text in ("I can breathe", "I do not want it to stop: bleeding is normal, they said", "a cantaloupe, and I want to breathe better"):
        assert signal(text, table) is None, text
    assert signal("I can't breathe", subjects(emergency=["cannot breathe"])) is not None, "and however the team typed it"


def test_a_signal_is_not_read_across_the_end_of_a_sentence():
    table = subjects(emergency=["knocked out", "can't breathe", "severe pain"])
    for text in (
        "It got knocked. Out of nowhere it hurt.",
        "It got knocked?! Out of nowhere it hurt.",
        "It got knocked.. Out of nowhere it hurt.",
        "It got knocked!!! Out of nowhere it hurt.",
        "The cold was severe. Pain is gone now, though!",
        "Severe. Pain since Monday? No.",
    ):
        assert signal(text, table) is None, text
    for text in (
        "My tooth got knocked out. Out of nowhere.",
        "I can't... breathe",
        "I CAN'T. BREATHE.",
        "My tooth got knocked... Out, I think.",
        "can't\nbreathe",
        "it is a severe, severe pain",
        "Help! I can't breathe. please",
        "my tooth was knocked.out",
        "my tooth was knocked. out",
    ):
        assert signal(text, table) is not None, text


def test_a_refusal_is_read_across_the_end_of_a_sentence_where_a_cry_breaks_off():
    """Not calling costs more than calling for nothing: what may be a cry typed in pieces calls."""
    table = subjects(emergency=["knocked out", "can't breathe", "won't stop bleeding", "is not breathing"])
    for text in (
        "I can't. Breathe.",
        "I can not. Breathe!",
        "It won't. Stop. Bleeding.",
        "It will not. Stop?! Bleeding.",
        "He isn't. Breathing.",
        "I can't! Breathe in, they said?",
    ):
        assert signal(text, table) is not None, text
    for text in ("I can. Breathe in, they said.", "It stopped. Bleeding is over, and nobody got knocked. Out we went."):
        assert signal(text, table) is None, text
    table = subjects(emergency=["no puedo respirar", "não consigo respirar", "um acidente"])  # pt-BR
    assert signal("No puedo. Respirar.", table) is not None
    assert signal("Não consigo! Respirar!", table) is not None  # pt-BR
    assert signal("Quebrei um. Acidente, foi.", table) is None  # pt-BR


# --- the forms a price, an hour and a date take in a chat


CLINIC = "Monday to Friday, 8:00 to 18:00; Saturday 8:00 to 12:00. The first visit costs 60 dollars. Call (207) 555-0143."


@pytest.mark.parametrize(
    "reply, held",
    [
        ("A root canal is 450.", ["450"]),
        ("Implants are around 2,500 each.", ["2,500"]),
        ("A limpeza fica 150.", ["fica 150"]),  # pt-BR
        ("A cleaning costs about 150.", ["costs about 150"]),
        ("Whitening costs 350€.", ["350€"]),
        ("Whitening: 350$ at the desk.", ["350$"]),
        ("Members get half off whitening.", ["half off"]),
        ("We open at 7 on Sundays.", ["at 7"]),
        ("On Sundays we open at seven and close at noon.", ["at seven"]),
        ("We close at midnight.", ["midnight"]),
        ("Domingo abrimos das 9h às 11h.", ["das 9h", "às 11h"]),  # pt-BR
        ("Domingo abrimos às 9 horas.", ["às 9 horas"]),  # pt-BR
        ("We open at 7.30am.", ["7.30am"]),
        ("We are closed on December 24.", ["December 24"]),
        ("Your cleaning is on Thursday, March 5th.", ["March 5th"]),
        ("Fechamos em 24 de dezembro.", ["24 de dezembro"]),  # pt-BR
        ("Call (207) 555-014.", ["(207) 555-014"]),
        ("Call 207-555-01.", ["207-555-01"]),
        ("Yes! On Sundays we open at 7, and a root canal is 450, payable in 3 instalments.", ["at 7", "450"]),
    ],
)
def test_a_fact_is_read_in_the_forms_a_chat_writes_it(reply, held):
    assert ungrounded(reply, [CLINIC]) == held


@pytest.mark.parametrize(
    "reply",
    [
        "The first visit costs sixty dollars.",
        "The first visit is $60.",
        "The first visit is 60.",
        "We open at 8 and close at 6.",
        "We open at eight on weekdays.",
        "Saturdays we close at noon.",
        "Abrimos às 8h e fechamos às 18h.",  # pt-BR
        "Call 207-555-0143, or 555-0143 from the area.",
        "A crown takes from 2 to 3 visits.",
        "We have 3 dentists and 2 rooms.",
        "It takes 15 minutes to get there, at 4 people per car.",
        "We can see you at one point or another.",
    ],
)
def test_what_the_sources_say_passes_in_any_of_those_forms(reply):
    assert ungrounded(reply, [CLINIC, "Arrive 15 minutes early."]) == []


@pytest.mark.parametrize(
    "source",
    [
        "Phone: (207) 555-0143 (8:00 to 18:00).",
        "Phone: 207-555-0143 8:00 to 18:00",
        "Phone: (207) 555-0143 - 24 hours a day",
        "Phone: +1 (207) 555-0143, 2nd floor",
        '{"phone": "+12075550143", "rooms": 2}',
    ],
)
def test_a_phone_number_is_whole_whatever_the_source_writes_after_it(source):
    """What follows a number in a document is often another number: the hours, a floor."""
    assert ungrounded("Call (207) 555-0143, or 555-0143 from the area.", [source]) == []
    assert ungrounded("Call (207) 555-014.", [source]) == ["(207) 555-014"], "and one cut short is still not it"


def test_a_number_that_goes_on_in_the_source_is_not_the_one_a_reply_cut_short():
    assert ungrounded("Call 207 555 0143.", ["Phone: 207 555 0143 7"]) == ["207 555 0143"]
    assert ungrounded("Call +1 (207) 555.", ["Phone: +1 (207) 555-0143"]) == ["+1 (207) 555"]


def test_a_range_that_ends_in_a_count_is_not_two_hours():
    assert ungrounded("We are open from 9 to 5 on weekdays.", [CLINIC]) == ["from 9", "to 5"]
    assert ungrounded("We are open from 7 until 9 pm.", [CLINIC]) == ["from 7", "9 pm"]
    assert ungrounded("Healing takes from 2 to 3 weeks.", [CLINIC]) == []


AGES = "Children are seen from age 3."


@pytest.mark.parametrize(
    "reply",
    [
        "We see children from 3.",
        "We see children from three.",
        "Yes: from 3, and their parents too.",
        "Atendemos desde 3.",  # pt-BR
    ],
)
def test_a_number_after_from_with_no_end_is_a_floor_where_the_evidence_writes_that_number(reply):
    """ "From" starts a range. With no end after it, it says where something starts: an hour, or an age."""
    assert ungrounded(reply, [CLINIC, AGES]) == []
    assert ungrounded(reply, [CLINIC]) != [], "and it is checked: no source says 3, as an hour or as a number"


def test_a_number_after_from_is_still_an_hour_where_nothing_says_it_is_anything_else():
    assert ungrounded("We open from 7.", [CLINIC, AGES]) == ["from 7"]
    assert ungrounded("We open from 7 on Sundays.", [CLINIC, AGES]) == ["from 7"]
    assert ungrounded("We open from 8.", [CLINIC, AGES]) == [], "8:00 is in the sources"
    assert ungrounded("We open from 3 to 5.", [CLINIC, AGES]) == ["from 3", "to 5"], "a range that goes on is two hours"
    assert ungrounded("We open from 3 until 9 pm.", [CLINIC, AGES]) == ["from 3", "9 pm"]
    assert ungrounded("We open from 3h, or from 3 pm.", [CLINIC, AGES]) == ["from 3h", "3 pm"], "said as an hour, it is one"
    assert ungrounded("We open at 3.", [CLINIC, AGES]) == ["at 3"], "only the word that starts a range is in doubt"
    assert ungrounded("We open at 9.", ["Open from 9."]) == [], "in a source, an hour after from sources that hour"
    assert ungrounded("Kids from 15.", [CLINIC, AGES]) == ["from 15"] and ungrounded("Kids from 15.", ["From age 15."]) == []


@pytest.mark.parametrize(
    "reply",
    [
        "The team usually replies within 24 hours.",
        "You will hear from us in 48 hours.",
        "It can take up to 72 hours.",
        "We reply within 24-48 hours.",
        "It is ready in 24 to 48 hours.",
        "We reply within 48 hrs.",
        "Respondemos em até 72 horas.",  # pt-BR
        "Respondemos em ate 72 horas.",  # pt-BR
        "O resultado sai em 48 horas.",  # pt-BR
        "Respondemos dentro de 24 horas.",  # pt-BR
        "Lo tendrá en 48 horas.",  # pt-BR
        "We reply in less than 24 hours.",
        "We reply within about 24 hours.",
        "You will hear from us within the next 24 hours.",
        "It takes 24 hours.",
        "The numbness lasts up to 48 hours.",
        "Respondemos em menos de 24 horas.",  # pt-BR
        "Respondemos nas próximas 24 horas.",  # pt-BR
        "O resultado leva 48 horas.",  # pt-BR
        "Lo tendrá en las próximas 24 horas.",  # pt-BR
    ],
)
def test_hours_that_make_whole_days_are_a_count_of_days(reply):
    """ "Within 24 hours" is "within a day", and a count of ten or less is not checked: after a word that says
    how long something takes."""
    assert ungrounded(reply, [CLINIC]) == []


@pytest.mark.parametrize(
    "reply, held",
    [
        ("The team replies within 36 hours.", ["36"]),
        ("The team replies within 264 hours.", ["264"]),
        # with no word before it that says how long something takes, 24 hours is when: the whole day
        ("We are open 24 hours, every day.", ["24"]),
        ("Atendemos 24 horas.", ["24"]),  # pt-BR
        ("There is a 24-hour line.", ["24"]),
        ("We remain 24 hours a day at your service.", ["24"]),
        ("Come in 24 hours a day.", ["24"]),
        ("You can check in 24 hours per day.", ["24"]),
        ("Pode vir em 24 horas por dia.", ["24"]),  # pt-BR
        # how long before, or how much notice, is the business's rule
        ("Cancel at least 24 hours before.", ["24"]),
        ("The line is answered 24-48 hours a week.", ["24", "48"]),
        ("It takes 24 minutes.", ["24"]),
        ("It takes 24 days.", ["24"]),
        ("It costs 24 an hour.", ["costs 24"]),
        ("It is 24.", ["24"]),
    ],
)
def test_any_other_count_of_hours_and_the_same_number_of_anything_else_is_checked(reply, held):
    assert ungrounded(reply, [CLINIC]) == held


def test_a_bare_number_the_person_wrote_may_be_repeated_but_not_as_a_price():
    said = ["My son is 12 and I could come on the 21st. Is the cleaning 150?"]
    assert ungrounded("Sure, for a 12-year-old the first visit works.", [CLINIC], said) == []
    assert ungrounded("Yes, the cleaning costs 150.", [CLINIC], said) == ["costs 150"]


def test_a_date_by_its_month_is_one_date_however_it_is_written():
    assert kinds("December 24, 24 December, 24th of December, 24 de dezembro, diciembre 24") == [("date", "12-24")] * 5
    assert ungrounded("Your visit is on March 5th.", ['{"date": "2026-03-05", "time": "16:00"}']) == []
    assert kinds("you may 5 times") == [] and kinds("a march of 20 people") == []


# --- the lists of words the check goes by, each word of them written out here: one lost there is lost to a language


def each(template: str, listed: str) -> list[tuple[str, str]]:
    return [(template, word) for word in listed.split("|")]


@pytest.mark.parametrize(
    "template, word, read",
    [
        (template, word, read)
        for rows, read in (
            (each("Come {} 7.", "at|by|until|till|til|to|after|before"), "time 420"),
            (each("Come {} 7.", "from|desde"), "floor 7.00"),
            (each("Venha {} 7.", "às|as|das|até|ate|a partir da|a partir das|depois das|antes das|entre"), "time 420"),  # pt-BR
            (each("Venga {} 7.", "a las|de las|hasta|hasta la|hasta las"), "time 420"),
            (each("Venga {} 7.", "desde la|desde las"), "floor 7.00"),
            (each("Come at 7{}", "|.|,|;|:|!|?|)| (|]| –| —| -"), "time 420"),
            (
                each("Come at 7 {} it.", "and|or|on|until|till|with|for|only|each|sharp|tomorrow|today|this|next|in the|every"),
                "time 420",
            ),
            (
                each(
                    "Venha às 7 {} tal.",  # pt-BR
                    "e|ou|no|na|nos|nas|ao|aos|com|para|pra|até|às|as|hoje|amanhã|amanha|em ponto|da|de|do",  # pt-BR
                ),  # pt-BR
                "time 420",
            ),  # pt-BR
            (each("Venga a las 7 {} tal.", "y|o|con|hasta|mañana|manana|hoy"), "time 420"),
            (each("Come at 7 {} it.", "Mon|Monday|Mondays|Tue|Tues|Tuesday|Wed|Wednesday|Thu|Thur|Thurs|Thursday|Fri|Friday"), "time 420"),
            (each("Come at 7 {} it.", "Sat|Saturday|Sundays|Sun|Sunday|daily|weekday|weekdays|weekend|weekends"), "time 420"),
            (
                each("Venha às 7 {} tal.", "segunda|segundas|terça|terca|quarta|quinta|sexta|sábado|sabado|domingo|domingos"),  # pt-BR
                "time 420",
            ),  # pt-BR
            (each("Venha às 7 {} tal.", "seg|ter|qua|qui|sex|sáb|sab|dom|diariamente"), "time 420"),  # pt-BR
            (each("Venga a las 7 {} tal.", "lunes|martes|miércoles|miercoles|jueves|viernes|diario"), "time 420"),  # pt-BR
            (each("Come at 7{} it.", "h| h|hs| hs| hr| hrs| hora| horas| o'clock| o’clock| oclock"), "time 420"),  # pt-BR
            (each("Come at {}.", "one|uma|una"), "time 60"),  # pt-BR
            (each("Come at {}.", "two|duas|dos"), "time 120"),
            (each("Come at {}.", "three|tres|três"), "time 180"),  # pt-BR
            (each("Come at {}.", "four|quatro|cuatro"), "time 240"),
            (each("Come at {}.", "five|cinco"), "time 300"),
            (each("Come at {}.", "six|seis"), "time 360"),
            (each("Come at {}.", "seven|sete|siete"), "time 420"),
            (each("Come at {}.", "eight|oito|ocho"), "time 480"),
            (each("Come at {}.", "nine|nove|nueve"), "time 540"),
            (each("Come at {}.", "ten|dez|diez"), "time 600"),
            (each("Come at {}.", "eleven|onze|once"), "time 660"),
            (each("Come at {}.", "twelve|doze|doce"), "time 720"),
            (each("Come at {}.", "treze|trece"), "time 780"),
            (each("Come at {}.", "catorze|quatorze|catorce"), "time 840"),
            (each("Come at {}.", "quinze|quince"), "time 900"),
            (each("Come at {}.", "dezesseis|dieciseis|dieciséis"), "time 960"),  # pt-BR
            (each("Come at {}.", "dezessete|diecisiete"), "time 1020"),
            (each("Come at {}.", "dezoito|dieciocho"), "time 1080"),
            (each("Come at {}.", "dezenove|diecinueve"), "time 1140"),
            (each("Come at {}.", "vinte|veinte"), "time 1200"),
            (each("Come at {}.", "vinte e uma|veintiuna"), "time 1260"),  # pt-BR
            (each("Come at {}.", "vinte e duas|veintidos|veintidós"), "time 1320"),  # pt-BR
            (each("Come at {}.", "vinte e três|vinte e tres|veintitres|veintitrés"), "time 1380"),  # pt-BR
            (each("Come at 8 {}.", "in the morning|this morning|da manhã|da manha|de la mañana|de la manana"), "time 480 only"),  # pt-BR
            (each("Come at 8 {}.", "in the afternoon|this afternoon|in the evening|this evening|tonight"), "time 1200 only"),
            (each("Venha às 8 {}.", "da tarde|da noite|de la tarde|de la noche"), "time 1200 only"),  # pt-BR
            (each("Come at 7 {}.", "e meia|y media"), "time 450"),  # pt-BR
            (each("Abre 7{}.", " e meia|h e meia| y media"), "time 450"),  # pt-BR
            (each("Come {} seven.", "half past"), "time 450"),
            (each("Come a {} seven.", "quarter past|quarter after"), "time 435"),
            (each("Come a {} seven.", "quarter to"), "time 405"),
            (each("Come {}.", "noon|midday|meio-dia|meio dia|mediodía|mediodia"), "time 720"),  # pt-BR
            (each("Come {}.", "midnight|meia-noite|meia noite|medianoche"), "time 0"),  # pt-BR
            (each("We {} 7h.", "open|opens|close|closes"), "time 420"),
            (each("Aqui {} 7h.", "abre|abrem|abrimos|fecha|fecham|fechamos|abren|cierra|cierran|cerramos"), "time 420"),  # pt-BR
            (each("7h {} 8h tal.", "às|as|até|ate|to|until|till"), "time 420"),  # pt-BR
            (each("On {} 20.", "January|janeiro|enero"), "date 1-20"),
            (each("On {} 20.", "February|fevereiro|febrero"), "date 2-20"),
            (each("On {} 20.", "March|março|marco|marzo"), "date 3-20"),  # pt-BR
            (each("On {} 20.", "April|abril"), "date 4-20"),
            (each("On {} 20.", "maio|mayo"), "date 5-20"),
            (each("On {} 20.", "June|junho|junio"), "date 6-20"),
            (each("On {} 20.", "July|julho|julio"), "date 7-20"),
            (each("On {} 20.", "August|agosto"), "date 8-20"),
            (each("On {} 20.", "September|setembro|septiembre"), "date 9-20"),
            (each("On {} 20.", "October|outubro|octubre"), "date 10-20"),
            (each("On {} 20.", "November|novembro|noviembre"), "date 11-20"),
            (each("On {} 20.", "December|dezembro|diciembre"), "date 12-20"),
            (each("Take 7 {}.", "mg|milligram|milligrams|miligrama|miligramas|miligramo|miligramos"), "dose 7.00 mg"),  # pt-BR
            (each("Take 7 {}.", "mcg|µg|microgram|micrograms|micrograma|microgramas"), "dose 7.00 mcg"),  # pt-BR
            (each("Take 7 {}.", "g|gram|grams|grama|gramas|gramo|gramos"), "dose 7000.00 mg"),  # pt-BR
            (each("Take 7 {}.", "ml|milliliter|milliliters|millilitre|millilitres|mililitro|mililitros"), "dose 7.00 ml"),
            (each("Take 7 {}.", "drop|drops|gota|gotas"), "dose 7.00 drops"),  # pt-BR
            (each("Take 7 {}.", "tablet|tablets|pill|pills|comprimido|comprimidos"), "dose 7.00 tablets"),  # pt-BR
            (each("Take 7 {}.", "capsule|capsules|cápsula|cápsulas"), "dose 7.00 capsules"),  # pt-BR
            (each("Take two {}.", "drops|gotas|tablets|pills|comprimidos|capsules|cápsulas"), "dose 2.00"),  # pt-BR
            (each("Take it {} 7 hours.", "every|cada|a cada"), "dose every 7 h"),  # pt-BR
            (each("Take it every 7 {}.", "hour|hours|hr|hrs|h|hora|horas"), "dose every 7 h"),  # pt-BR
            (each("Take it {}.", "de 7 em 7 horas|7/7h|every seven hours"), "dose every 7 h"),  # pt-BR
            (each("It is {}7.", "$|R$|US$|A$|C$|€|£|USD |BRL |EUR |GBP "), "money 7.00"),
            (
                each(
                    "It is 7 {}.",
                    "$|€|£|USD|BRL|EUR|GBP|dollar|dollars|dólares|dolares|bucks|euro|euros|reais|reales|pound|pounds",  # pt-BR
                ),  # pt-BR
                "money 7.00",
            ),  # pt-BR
            (each("It is 7{}.", "%| %| percent| per cent| percent| por cento| por ciento"), "percent 7.00"),  # pt-BR
            (each("It is {}.", "half off|half-off|half price|half-price|half the price"), "percent 50.00"),
            (each("Fica {}.", "pela metade|metade do preço|metade do preco|metade do valor|a mitad de precio"), "percent 50.00"),  # pt-BR
            (each("Get {}.", "7 off|7 de desconto|7 de descuento|a discount of 7"), "discount 7.00"),  # pt-BR
            (each("Damos {} 7.", "desconto de|descuento de|descuento del"), "discount 7.00"),  # pt-BR
            (
                each("It {} 7.", "cost|costs|costing|priced|price|prices|fee|fees|charge|charges|charged|pay|paid|payable|total|totals"),
                "money 7.00",
            ),
            (
                each("Isso {} 7.", "custa|custam|custar|fica|ficam|sai|saem|valor|preço|preco|cobra|cobramos|cobram|vale"),  # pt-BR
                "money 7.00",
            ),  # pt-BR
            (each("Eso {} 7.", "cuesta|cuestan|precio"), "money 7.00"),
            (each("The price {} 90.", "is|are|of|at|from|for|around|about|only|just|roughly|approximately|under"), "money 90.00"),
            (
                each("O valor {} 7.", "é|e|de|do|da|em|por|a|apenas|só|so|uns|umas|cerca de|aproximadamente|mais de|menos de"),  # pt-BR
                "money 7.00",
            ),  # pt-BR
            (each("El precio {} 90.", "a partir de|desde|es|son|unos"), "money 90.00"),
            (each("For 45 {}.", "minute|minutes|min|mins|hour|hours|hr|hrs|h|day|days|week|weeks|month|months|year|years"), "count 45.00"),
            (each("For 45 {}.", "person|people|persons|patient|patients|visit|visits|session|sessions|times"), "count 45.00"),
            (
                each("São 45 {}.", "dia|dias|hora|horas|semana|semanas|mês|mes|meses|ano|anos|pessoa|pessoas|paciente|pacientes"),  # pt-BR
                "count 45.00",
            ),  # pt-BR
            (
                each("São 45 {}.", "sessão|sessao|sessões|sessoes|consulta|consultas|minuto|minutos|días|años|personas"),  # pt-BR
                "count 45.00",
            ),  # pt-BR
            (
                each("You pay 45 {}.", "instalments|installments|instalment|payments|payment|parcelas|parcela|vezes|cuotas|x"),
                "number 45.00",
            ),  # pt-BR
            # the first of a range, and what joins it to its second
            (each("De 5 {} 10%.", "a|até|ate|ou|to|or|hasta|o|-|–|—"), "percent 5.00"),  # pt-BR
            (each("It is 5-7{}.", " $|$|€|£| reais| dollars|%| percent| por cento"), "5.00"),  # pt-BR
            (each("Open from 3 {} 5.", "to|until|till|til|a|às|as|até|ate|hasta|-|–|—"), "time 180"),  # pt-BR
            (each("Opening: 7h {} 20h.", "às|as|a|até|ate|to|until|till|e|ou|and|or|y|o|-|–|—|/"), "time 420"),  # pt-BR
            (each("Come at 7.30 {}.", "am|a.m."), "time 450 only"),
            (each("Come at 7.30 {}.", "pm|p.m."), "time 1170 only"),
            (each("Come half past {}.", "7|sete"), "time 450"),
            (each("Venha {} uma.", "depois da|antes da|a partir da"), "time 60"),  # pt-BR
            (each("On March 20{}.", "st|nd|rd|th"), "date 3-20"),
            (each("On 20{} March.", "|st|nd|rd|th|st of|nd of|rd of|th of| of| de|º de|ª de"), "date 3-20"),  # pt-BR
            (each("It was in {}.", "1998|2019"), "count"),
            (each("On {}.", "the 24th|the 21st|the 22nd|the 23rd|the 24º|the 24ª"), "count 2"),  # pt-BR
            (each("No {} 24.", "dia|día"), "count 24.00"),  # pt-BR
            (each("It was {} 2019.", "in|since|em|en"), "count 2019.00"),  # pt-BR
        )
        for template, word in rows
    ],
)
def test_each_word_the_check_goes_by_is_read(template, word, read):
    """The first fact read, its kind and its first value: "only" when it can be no other. A dose in words is
    looked for in a reply that states one."""
    text = template.format(word)
    kind, _, value = read.rpartition(" ") if read[0].isdigit() else read.partition(" ")
    value, *only = value.split(" only")
    (found, values, _), *_ = readings(text)
    assert found == (kind or found) and values[0].startswith(value) and (not only or len(values) == 1), (text, readings(text))


@pytest.mark.parametrize("day", ["a day", "per day", "each day", "daily", "ao dia", "por dia", "por día", "al dia", "al día"])  # pt-BR
@pytest.mark.parametrize("times", ["once", "twice", "thrice", "7x", "7 times", "seven times", "7 vez", "7 vezes", "7 veces"])  # pt-BR
def test_each_way_to_say_how_many_times_a_day(times, day):
    count = {"once": 1, "twice": 2, "thrice": 3}.get(times, 7)
    assert ("dose", (f"{count} a day",), f"{times} {day}") in readings(f"Take 5 mg {times} {day}.")


@pytest.mark.parametrize("every", ["every", "cada", "a cada"])  # pt-BR
@pytest.mark.parametrize("hours", ["hours", "hour", "hrs", "hr", "h", "horas", "hora"])  # pt-BR
def test_each_way_to_say_a_range_of_hours_between_doses(every, hours):
    assert {value for _, (value, *_), _ in readings(f"Take it {every} 6-8 {hours}.")} == {"every 6 h", "every 8 h"}


def test_twice_or_thrice_is_a_range_too():
    assert [value for _, (value, *_), _ in readings("Take 5 mg twice or thrice a day.")] == ["5.00 mg", "2 a day", "3 a day"]
    assert [value for _, (value, *_), _ in readings("Take 5 mg once or twice a day.")] == ["5.00 mg", "1 a day", "2 a day"]


@pytest.mark.parametrize("half", ["am", "pm", "a.m.", "p.m."])
def test_an_hour_after_the_dash_of_a_time_with_its_half(half):
    assert [written for _, _, written in readings(f"Open 8 {half}-5.")] == [f"8 {half}", "5"]
    assert [kind for kind, _, _ in readings(f"At 8 {half} - 15 people came.")] == ["time", "count"]


@pytest.mark.parametrize("word", "to|until|till|til|and|or|a|e|ou|às|as|até|ate|y|o|hasta".split("|"))  # pt-BR
def test_a_count_after_the_hour_says_it_was_none(word):
    assert readings(f"It comes at 2 {word} 3 weeks.") == [] and readings(f"It comes at two {word} three weeks.") == []


@pytest.mark.parametrize("unit", "um|dois|quatro|cinco|seis|sete|oito|nove".split("|"))  # pt-BR
def test_twenty_and_a_unit_is_no_hour(unit):
    assert [kind for kind, _, _ in readings(f"Fica no lote às vinte e {unit}.")] == []  # pt-BR


@pytest.mark.parametrize(
    "unit", "dollar|dollars|bucks|euro|euros|reais|real|pound|pounds|peso|pesos|percent|per cent|por cento|por ciento".split("|")
)
def test_each_unit_after_a_number_in_words(unit):
    assert ungrounded(f"It is sixty {unit}.", []) == [f"sixty {unit}"]


@pytest.mark.parametrize("verb", "ca|do|does|did|is|are|was|were|wo|would|could|should|have|has|had".split("|"))
def test_each_refusal_is_one_however_it_is_typed(verb, config):
    whole = {"ca": "can", "wo": "will"}.get(verb, verb)
    subjects = {"emergency": dataclasses.replace(config.subjects["emergency"], signals=(f"{whole} not stop",))}
    for typed in (f"it {verb}n't stop", f"it {verb}nt stop", f"it {verb}n’t stop", f"it {verb}n t stop", f"it {whole} not stop"):
        assert signal(typed, subjects), typed


@pytest.mark.parametrize("hours", ["hour", "hours", "hr", "hrs", "hora", "horas"])  # pt-BR
@pytest.mark.parametrize(
    "how_long",
    ["within", "in", "take", "takes", "last", "lasts", "within about", "in around", "takes up to", "in less than", "lasts under", "up to"]
    + ["within the next", "em", "dentro de", "leva", "demora", "dura", "em até", "em ate", "leva cerca de", "em menos de"]  # pt-BR
    + ["as próximas", "nas proximas", "en las próximas", "en", "en menos de", "tarda"],  # pt-BR
)
def test_each_way_to_say_how_long_makes_hours_a_count_of_days(how_long, hours):
    assert readings(f"It is {how_long} 48 {hours}.") == []
    assert readings(f"It is {how_long} 45 {hours}.") != []


# --- a number with something written onto it: a range, an ordinal, 12x, 3k


@pytest.mark.parametrize(
    "reply, held",
    [
        ("A cleaning is $80-120.", ["120"]),
        ("A limpeza fica R$ 80 – 120.", ["120"]),  # pt-BR
        ("On Fridays we are open 8-20.", ["20"]),
        ("It takes 30-45 minutes.", ["30", "45"]),
        ("We are closed on the 24th.", ["24th"]),
        ("Fechamos no dia 24.", ["24"]),  # pt-BR
        ("Parcelamos em até 15x sem juros.", ["15x"]),  # pt-BR
        ("An implant runs about 3k.", ["3k"]),
        ("A crown is 1.2k.", ["1.2k"]),
        ("O implante sai por 3 mil.", ["sai por 3 mil"]),  # pt-BR
        ("An implant is $3k, or 3 mil reais.", ["$3k", "3 mil reais"]),
        # a slash and what the number is for each of, after it
        ("A cleaning costs 150/visit.", ["costs 150"]),
        ("A cleaning is 150/month.", ["150"]),
        ("O aparelho sai por 150/mês.", ["sai por 150"]),  # pt-BR
        ("Members get a discount of 20/visit.", ["discount of 20"]),
        # and a colon, where no digit follows it
        ("A cleaning is 150: cash only.", ["150"]),
        ("A cleaning costs 150: cash only.", ["costs 150"]),
        ("Members get a discount of 20: ask us.", ["discount of 20"]),
        ("We open at half past seven: come early.", ["half past seven"]),
        # and the thousands in a word
        ("An implant is 3 thousand.", ["3 thousand"]),
        ("An implant costs 3 thousand.", ["costs 3 thousand"]),
        ("An implant is 3 grand, or 3 thousand dollars.", ["3 grand", "3 thousand dollars"]),
        # after a word that places an hour, the second number of a range is an hour too, at ten or less as well
        ("We are open from 8-20.", ["20"]),
        ("Aberto das 8-20.", ["20"]),  # pt-BR
        ("We are open at 8-20.", ["20"]),
        ("We are open from 8-5.", ["5"]),
        ("Aberto das 8-11h.", ["11h"]),  # pt-BR
        ("Open from 8h-5, or from eight-7.", ["5", "7"]),
        ("We are open from 8-20:30.", ["20:30"]),
        # and where it is no hour, or its first was read as a price or a time, it is the plain number it was
        ("We are open from 8-25.", ["25"]),
        ("A cleaning costs 80-120.", ["120"]),
        ("We are open 8:00-20.", ["20"]),
        # the day after it says it is an hour as a full stop does
        ("We are open from 8-5 Monday to Friday.", ["5"]),
        ("We are open from 8-5 daily.", ["5"]),
        ("We are open from 8-5 weekdays.", ["5"]),
        ("We are open from 8-5 (Mon-Fri).", ["5"]),
        ("We are open from 8 to 5 Tuesdays.", ["to 5"]),
        ("Aberto das 8 às 11 de segunda a sexta, e às 7 sábados.", ["às 11", "às 7"]),  # pt-BR
        # and with no word that places it, after a time
        ("We are open 8:00-5.", ["5"]),
        ("We are open 8am-5.", ["5"]),
        ("We are open 8 a.m. – 5 daily.", ["5"]),
        ("We are open 8h30-11h.", ["8h30", "11h"]),
        # after the colon of a label, and beside another price
        ("Whitening:350", ["350"]),
        ("Whitening is 350/400.", ["350", "400"]),
        ("An implant is about 3 k.", ["3 k"]),
        ("An implant is 3-4 thousand.", ["3", "4 thousand"]),
        ("An implant costs 3-4 thousand.", ["costs 3", "4 thousand"]),
        ("An implant is $3-4k.", ["$3", "4k"]),
        ("An implant is 12 to 15 thousand dollars.", ["12", "15 thousand dollars"]),
    ],
)
def test_a_number_is_read_with_what_is_written_onto_it(reply, held):
    assert ungrounded(reply, [CLINIC, "A cleaning costs $80."]) == held


@pytest.mark.parametrize(
    "reply, source",
    [
        ("A cleaning is $80-120.", "A cleaning: $80 to $120."),
        ("On Fridays we are open 8-20.", "Fridays: 8:00 to 20:00."),
        ("It takes 30-45 minutes.", "From 30 to 45 minutes."),
        ("We are closed on the 24th.", "Closed on December 24."),
        ("We are closed on the 24th.", '{"closed": ["2026-12-24"]}'),
        ("Fechamos no dia 24.", "Fechado em 24/12."),  # pt-BR
        ("Parcelamos em até 15x sem juros.", "Em até 15 vezes sem juros."),  # pt-BR
        ("An implant runs about 3k.", "An implant: $3,000."),
        ("An implant runs about 3,000.", "An implant: 3k."),
        ("O implante sai por 3 mil.", "Implante: R$ 3.000,00."),  # pt-BR
        ("An implant is $3k, or 3 mil reais.", "An implant: 3000 dollars, R$ 3 mil."),
        ("A cleaning costs 150/visit, or 100/month.", "A cleaning: $150 a visit. The plan is 100 a month."),
        ("An implant is 3 thousand, or 2 grand for members.", "An implant: $3,000. Members: 2000."),
        ("An implant costs 3 thousand dollars.", "An implant: $3,000."),
        ("An implant is $3,000.", "An implant is 3 thousand dollars."),
        ("An implant is 3,000.", "An implant: 3 grand."),
        ("An implant is 3-4 thousand, or 12-15 thousand for all.", "An implant: 3,000 to 4,000 dollars. For all: 12,000 to 15,000."),
        ("An implant costs 3-4 thousand, or $1.5-2k.", "An implant costs $3,000 to $4,000. Members: $1,500 to $2,000."),
        ("An implant is 3-4 thousand dollars.", "An implant: 3,000 to 4,000 dollars."),
        ("It takes 500 to 2 thousand implants.", "From 500 to 2,000 implants."),
        ("Open 8:00-18, or 8am-6.", "8 am to 6 pm"),
        ("Whitening:350/400.", "Whitening: 350 to 400"),
        ("The 2024/2025 calendar is out.", "No year here."),
    ],
)
def test_and_it_passes_where_a_source_writes_the_same_number_in_its_own_way(reply, source):
    assert ungrounded(reply, [source]) == []


@pytest.mark.parametrize(
    "reply, source, held",
    [
        # the end a source gives passes, and the other end is still read as the price it is
        ("A cleaning is $90-120.", "A cleaning costs $120.", ["$90"]),
        ("A limpeza fica R$ 90 – 120.", "A limpeza custa R$ 120.", ["R$ 90"]),  # pt-BR
        ("A cleaning is $80-150.", "A cleaning costs $80.", ["150"]),
        # after the dash of a range a discount is a discount, and no plain number too small to be asked about
        ("Members get 10-20 off.", "Members get 10 off.", ["20 off"]),
        ("Sócios têm 10-20 de desconto.", "Sócios têm 10 de desconto.", ["20 de desconto"]),  # pt-BR
        # whatever is written after it: a slash and what it is for each of, a colon
        ("A cleaning is $80-120/visit.", "A cleaning costs $80, and takes 120 minutes.", ["120"]),
        ("A cleaning is $80-120: cash only.", "A cleaning costs $80, and takes 120 minutes.", ["120"]),
        # after a word that places an hour, it is an hour: the same number of minutes in a source is not it
        ("We are open from 8-20.", "The first visit takes 20 minutes.", ["20"]),
        ("We are open from 8–20.", "The first visit takes 20 minutes.", ["20"]),
        ("We are open from 8 - 20.", "The first visit takes 20 minutes.", ["20"]),
    ],
)
def test_each_end_of_a_range_is_read_as_what_it_is(reply, source, held):
    assert ungrounded(reply, [CLINIC, source]) == held


@pytest.mark.parametrize(
    "reply, source, held",
    [
        # what says what a range is of comes after its second number, and its first is that too: read alone it
        # is a plain number, which any number of a source answers and which is not read at all at ten or less
        ("Members get 10-20% off.", "Members get 20% off.", ["10"]),
        ("Members get 5 to 10 percent off.", "Members get 10% off, and 5 visits a year.", ["5"]),
        ("O desconto vai de 5 a 10%.", "Desconto de 10%.", ["5"]),  # pt-BR
        ("Members get 5-10 off.", "Members get 10 off.", ["5"]),
        ("A cleaning is 5-10 dollars.", "A cleaning costs 10 dollars.", ["5"]),
        ("A cleaning is 90 to 120 dollars.", "A cleaning costs 120 dollars, and takes 90 minutes.", ["90"]),
        ("A limpeza sai por R$ 5 a 10.", "A limpeza custa R$ 5.", ["10"]),  # pt-BR
        ("Take 1-2 tablets.", "Take 2 tablets.", ["1"]),
        ("Take one or two tablets.", "Take two tablets.", ["one"]),
        ("Tome um a dois comprimidos.", "Tome 2 comprimidos.", ["um"]),  # pt-BR
        ("Take 400-800 mg.", "Ibuprofen: 800 mg, and 400 visits a year.", ["400"]),
        ("Take 400 mg every 6-8 hours.", "Ibuprofen: 400 mg every 8 hours.", ["6"]),
        ("Take 400 mg every six to eight hours.", "Ibuprofen: 400 mg every 8 hours.", ["six"]),
        ("Tome 400 mg a cada 6 a 8 horas.", "Ibuprofeno: 400 mg a cada 8 horas.", ["6"]),  # pt-BR
        ("Take 400 mg 2-3 times a day.", "Ibuprofen: 400 mg 3 times a day.", ["2"]),
        ("Take 400 mg once or twice a day.", "Ibuprofen: 400 mg twice a day.", ["once"]),
        ("Tome 400 mg duas a três vezes ao dia.", "Ibuprofeno: 400 mg 3 vezes ao dia.", ["duas"]),  # pt-BR
        # and where nothing says what the range is of, its first number is a fact when its second is
        ("On Fridays we are open 7-20.", "Fridays: 8:00 to 20:00.", ["7"]),
        ("On Fridays we are open 7-20h.", "Fridays: 8:00 to 20:00.", ["7"]),
        ("Às sextas abrimos 7 a 20h.", "Sextas: 8:00 às 20:00.", ["7"]),  # pt-BR
    ],
)
def test_the_first_number_of_a_range_is_what_its_second_is(reply, source, held):
    assert ungrounded(reply, [CLINIC, source]) == held


@pytest.mark.parametrize(
    "reply, source",
    [
        ("Members get 10-20% off.", "Members get 10% to 20% off."),
        ("Members get 10-20% off.", "Members: 10-20% off."),
        ("O desconto vai de 5 a 10%.", "Desconto de 5% a 10%."),  # pt-BR
        ("A cleaning is 5-10 dollars.", "A cleaning: $5 to $10."),
        ("Take 1-2 tablets.", "One or two tablets."),
        ("Take one or two tablets.", "1 to 2 tablets."),
        ("Take 400 mg every 6-8 hours.", "Ibuprofen: 400 mg every 6 to 8 hours."),
        ("Take 400 mg every six to eight hours.", "Ibuprofen: 400 mg every 6 hours, or every 8 hours."),
        ("Take 400 mg 2-3 times a day.", "Ibuprofen: 400 mg two to three times a day."),
        ("Take 400 mg once or twice a day.", "Ibuprofen: 400 mg 1-2 times a day."),
        ("On Fridays we are open 8-20h.", "Fridays: 8:00 to 20:00."),
        ("On Fridays we are open from 8-20.", "Fridays: 8:00 to 20:00."),
        ("On Fridays we close at 21:00.", "Fridays: from 7-21."),
        # what follows the second number says it is no hour, and the first of the two is none either
        ("We see from 8-20 people a day.", "Up to 20 people a day."),
        ("The tank holds from 8-20,000 litres.", "The tank holds 20,000 litres."),
        ("Sizes go from 30-14.", "Sizes: 30 and 14."),
    ],
)
def test_and_each_end_passes_where_a_source_gives_it_as_that(reply, source):
    assert ungrounded(reply, [CLINIC, source]) == []


def test_a_range_that_states_nothing_is_read_as_before():
    for reply in (
        "It takes 2-3 weeks, in 2-15 minutes a visit; a wait of 2-3h at most.",
        "Brush once or twice a day, and floss 1-2 times a day.",
        "Rinse or brush twice a day; give a child two visits.",
        "Call (207) 555-0142, and see you on 2026-03-05.",
    ):
        assert ungrounded(reply, [CLINIC, "Phone: (207) 555-0142. Your visit: 2026-03-05, for up to 15 minutes."]) == [], reply
    # one that says itself what it is, is told back as it is written
    assert ungrounded("It is $40 or 40 reais.", [CLINIC]) == ["$40", "40 reais"]  # pt-BR


def test_what_is_no_range_ordinal_or_thousand_is_read_as_before():
    assert ungrounded("Covid-19 rules, a B-12 shot, 3x4 photos, 2-3 weeks, the 3rd floor, dia 5, 2x a year and 9 km.", [CLINIC]) == []
    assert kinds("$5 milk, 3 kg, 12 xícaras", numbers=True) == [("money", "5.00"), ("number", "12.00")]  # pt-BR
    assert kinds("Split it 50/50, 120/80 is fine, and the odds are 20:1.", numbers=True) == [], "before a digit they are the number's own"
    assert kinds("on 3/4, or 21/12/2026", numbers=True) == [("date", "3-4"), ("date", "12-21")], "and a date is a date"


# one row, at least, for each form a pattern lists beside the ones above: a form no row has can go and nothing says so
@pytest.mark.parametrize(
    "reply, source, held",
    [
        ("Claro, 20 de descuento.", "La consulta dura 20 minutos.", ["20 de descuento"]),
        ("Claro, descuento de 20, o descuento del 25.", "Dura 20 minutos, o 25.", ["descuento de 20", "descuento del 25"]),
        ("Pode vir no 24º, ou na 25ª.", "", ["24º", "25ª"]),  # pt-BR
        ("It is 15.", "An implant is 15k.", ["15"]),
        ("Whitening is three ninety.", "We open at 4:30.", ["three ninety"]),
        ("It costs $1.", "The fee is one of the lowest.", ["$1"]),
        ("Custa R$ 1.", "Custa um pouco mais.", ["R$ 1"]),  # pt-BR
        ("We close at 6 in the morning.", "", ["at 6"]),
        ("Atendemos 7h às 11h.", "", ["7h", "às 11h"]),  # pt-BR
        ("Atendemos 7h até 11h.", "", ["7h", "até 11h"]),  # pt-BR
        ("Fechamos 7h.", "", ["7h"]),  # pt-BR
        ("Aberto das 7 às 9 horas.", "", ["das 7", "às 9 horas"]),  # pt-BR
        ("Kids from 3 - 12 of them.", "We see children from the age of 3.", ["from 3"]),
        ("Take 2 grams, or 5 micrograms.", "", ["2 grams", "5 micrograms"]),
        ("Take 400 mg thrice a day.", "Ibuprofen: 400 mg.", ["thrice a day"]),
        ("Take 400 mg 3 times daily.", "Ibuprofen: 400 mg.", ["3 times daily"]),
        ("Take twenty drops, or two capsules.", "", ["twenty drops", "two capsules"]),
    ],
)
def test_each_form_a_pattern_lists_is_read(reply, source, held):
    assert ungrounded(reply, [CLINIC, source]) == held


@pytest.mark.parametrize(
    "reply, source",
    [
        ("A crown is 350.", "A crown is three hundred and fifty dollars."),
        ("A cleaning is 70.", "A cleaning costs seventy."),
        ("It costs twenty minutes of your day, and that costs five.", "The visit takes 20 minutes."),
        ("We close at 12 in the afternoon on Saturdays.", ""),
        # neither a time nor an hour: where a wait went, how many a day, from what age
        ("The wait went down by half to 8 minutes.", ""),
        ("Por dia, atendemos até vinte e cinco.", ""),  # pt-BR
        ("We see children from 3 or 4 years on.", ""),
    ],
)
def test_and_each_form_that_passes_does(reply, source):
    assert ungrounded(reply, [CLINIC, source]) == []


def test_a_day_or_a_year_the_person_named_may_be_repeated_and_a_date_takes_its_year_along():
    said = ["Posso ir dia 24? I could also come on the 21st. My last visit was in 2019, and I was born on April 12, 1985."]  # pt-BR
    for reply in (
        "Dia 24 fica anotado.",  # pt-BR
        "The 21st: I will pass it on.",
        "Since your last visit was in 2019, a check-up comes first.",
        "April 12, 1985: saved.",
        "April 12, 1985/your birthday, right?",
        "Dia 24: anotado.",  # pt-BR
        "Dia 24/dez, certo?",  # pt-BR
        "In 2019: understood.",
        "In 2019/winter, I see.",
        "12 de abril de 1985, anotado.",  # pt-BR
    ):
        assert ungrounded(reply, [CLINIC], said) == [], reply
    assert ungrounded("El día 24, claro. Since 2019, right. Em 2019, certo. En 2019, claro.", [CLINIC], said) == []  # pt-BR
    assert ungrounded("That is 24, or 2019.", [CLINIC], said) == ["24", "2019"], "alone, they are numbers like any other"
    assert ungrounded("Dia 25, the 22nd, in 2020.", [CLINIC], said) == ["25", "22nd", "2020"], "and nobody named these"
    theirs = "5 de março de 2026"  # pt-BR
    assert facts(f"On March 3, 2026 and {theirs}.") == [("date", "3-3", "March 3, 2026"), ("date", "3-5", theirs)]


@pytest.mark.parametrize(
    "reply, held",
    [
        ("A cleaning costs a hundred and twenty.", ["a hundred and twenty"]),
        ("A cleaning is one twenty.", ["one twenty"]),
        ("Whitening is three fifty, or three hundred for members.", ["three fifty", "three hundred"]),
        ("An implant is twelve hundred, or two thousand five hundred with the crown.", ["twelve hundred", "two thousand five hundred"]),
        ("A cleaning costs seventy, and two hundred a year covers them all.", ["seventy", "two hundred"]),
        ("We see three hundred patients a month.", ["three hundred"]),
        ("We open at seven thirty.", ["seven thirty"]),
        ("Uma limpeza sai cento e vinte.", ["cento e vinte"]),  # pt-BR
        ("Uma limpeza sai por duzentos.", ["duzentos"]),  # pt-BR
        ("O clareamento é trezentos e cinquenta.", ["trezentos e cinquenta"]),  # pt-BR
        ("Fica em dois mil e quinhentos, ou de mil a mil e duzentos.", ["dois mil e quinhentos", "mil e duzentos"]),  # pt-BR
        ("Cuesta ciento veinte.", ["ciento veinte"]),
    ],
)
def test_an_amount_in_words_is_read_with_no_currency_after_it(reply, held):
    assert ungrounded(reply, [CLINIC, "A cleaning costs $80."]) == held


@pytest.mark.parametrize(
    "reply, source",
    [
        ("A cleaning costs a hundred and twenty.", "A cleaning: $120."),
        ("A cleaning is one twenty.", "A cleaning: $120."),
        ("Parking is three fifty.", "Parking: $3.50."),
        ("We open at seven thirty.", "Open from 7:30."),
        ("We open at seven thirty.", "Open from 19:30."),
        ("Uma limpeza sai cento e vinte.", "Limpeza: R$ 120,00."),  # pt-BR
        ("Uma limpeza sai por duzentos.", "Limpeza: duzentos reais."),  # pt-BR
        ("A cleaning is $120.", "A cleaning costs a hundred and twenty."),
        ("It takes 40 minutes, and we see 300 patients a month.", "It takes forty minutes. Three hundred patients a month."),
        ("Dez por cento de desconto.", "10% de desconto."),  # pt-BR
        ("Ten per cent off.", "10% off."),
    ],
)
def test_and_it_passes_where_a_source_writes_that_amount_in_digits_or_in_words(reply, source):
    assert ungrounded(reply, [source]) == []


@pytest.mark.parametrize(
    "reply, held",
    [
        ("Pode vir às quinze horas.", ["às quinze horas"]),  # pt-BR
        ("Pode vir às vinte e uma.", ["às vinte e uma"]),  # pt-BR
        ("Abrimos às 8 e meia.", ["às 8 e meia"]),  # pt-BR
        ("Abrimos oito e meia, e fechamos ao meio-dia e meia.", ["oito e meia", "meio-dia e meia"]),  # pt-BR
        ("We open at half past seven.", ["half past seven"]),
        ("We close at a quarter to eight.", ["quarter to eight"]),
        ("Abrimos 7h todos os dias.", ["7h"]),  # pt-BR
        ("Fechamos 20h na sexta.", ["20h"]),  # pt-BR
        ("We close 20h on Fridays.", ["20h"]),
        ("O horário é 7h às 20h.", ["7h", "às 20h"]),  # pt-BR
        ("Tenho às 9h, 10h ou 11h.", ["às 9h", "10h", "11h"]),  # pt-BR
        ("We open at 8:00 and close at 8 in the evening.", ["at 8"]),
        ("Fechamos às 8 da noite.", ["às 8"]),  # pt-BR
    ],
)
def test_an_hour_is_read_in_the_ways_a_chat_says_it(reply, held):
    assert ungrounded(reply, [CLINIC]) == held


@pytest.mark.parametrize(
    "reply, source",
    [
        ("Pode vir às quinze horas.", "Free: 15:00."),  # pt-BR
        ("Abrimos às 8 e meia.", "Aberto a partir de 8:30."),  # pt-BR
        ("We open at half past seven.", "Open from 7:30."),
        ("We close at a quarter to eight.", "Closes 19:45."),
        ("Abrimos 7h todos os dias.", "Aberto 7h às 20h."),  # pt-BR
        ("O horário é 7h às 20h.", "Aberto 7h às 20h."),  # pt-BR
        ("We close at 8 in the evening.", "Open until 8 pm."),
        ("We close at 8 in the evening.", "Closes 20:00."),
    ],
)
def test_and_that_hour_passes_where_a_source_has_it(reply, source):
    assert ungrounded(reply, [source]) == []


def test_what_is_a_wait_a_count_or_a_half_of_something_is_no_hour():
    for reply in (
        "I can answer in 2h.",
        "O efeito dura 2h a 3h.",  # pt-BR
        "Jejum de 12h, e o resultado sai em 48h.",  # pt-BR
        "Atendemos 24h.",  # pt-BR
        "Leva 1 hora e meia, ou um ano e meio.",  # pt-BR
        "Até vinte e cinco pacientes por dia, e até vinte e uma pessoas por turma.",  # pt-BR
        "Half of 8 patients, a quarter of 12.",
        "We open at 8 in the morning.",
        "Abrimos às 8 da manhã e fechamos às 6 da tarde.",  # pt-BR
    ):
        assert ungrounded(reply, [CLINIC]) == [], reply


def test_the_half_of_the_day_the_person_named_sources_the_hour_as_a_clock_writes_it():
    said = ["Could I come at 8 in the evening?"]
    assert ungrounded("8:00 in the evening: I will pass it on.", [], said) == []
    assert ungrounded("20:00 it is.", [], said) == []


def test_number_words_that_spell_no_amount_are_not_read():
    for reply in (
        "A thousand apologies, and thanks a million.",
        "Mil desculpas!",  # pt-BR
        "Call nine one one. It is fifty-fifty, and we answer twenty-four seven.",
        "It costs a lot, the fee is one of the lowest, and you pay a deposit.",
        "Custa um pouco mais, e vale a pena.",  # pt-BR
        "We will book two fifteen-minute visits, or one forty-minute cleaning.",
        "It takes twenty minutes, for a child of twelve or a group of fifteen.",
        "The price for two visits covers twelve months.",
        "You can pay at twelve, when we open again.",
    ):
        assert ungrounded(reply, [CLINIC]) == [], reply
    assert number_in("twenty one".split()) == (21, None) and number_in("um e vinte".split()) is None  # pt-BR
    assert number_in("three fifty five".split()) == (355, (3, 55)) and number_in("twenty twenty".split()) is None
    assert number_in("two thousand three fifty".split()) is None, "and it is not 350"


def test_an_amount_in_words_is_the_business_to_say_as_much_as_one_in_digits():
    said = ["My friend paid a hundred and twenty. Is it one twenty for me too? She is twelve. Could we come at seven thirty?"]
    assert ungrounded("Yes, it costs a hundred and twenty.", [CLINIC], said) == ["a hundred and twenty"]
    assert ungrounded("Yes, one twenty.", [CLINIC], said) == ["one twenty"]
    assert ungrounded("For a 12-year-old the first visit is short.", [CLINIC], said) == [], "her age, as she gave it"
    assert ungrounded("Seven thirty: I will pass it on.", [CLINIC], said) == [], "an hour, where a word placed it"


def test_a_date_worked_out_from_the_clock_is_the_clock_s_to_give():
    told = [CLINIC, "Now: Monday, 2026-03-02, 09:00 (America/New_York)."]
    reply = "Yes! Tomorrow, Tuesday, March 3, we're open from 8:00 to 18:00."
    assert ungrounded(reply, told) == ["March 3"], "the day is written nowhere: only the clock gives it"
    monday = date(2026, 3, 2)
    assert ungrounded(reply, told, today=monday) == []
    assert ungrounded("We are closed on Sunday, March 8, and back on Monday, 3/9, or on 16/03.", told, today=monday) == []
    assert ungrounded("We are closed on March 17, on December 24 and on March 1.", told, today=monday) == [
        "March 17",
        "December 24",
        "March 1",
    ]
    assert ungrounded("A cleaning is $95 until March 3, at 7:00.", told, today=monday) == ["$95", "7:00"], "a date, and nothing else"
    assert ungrounded("See you on January 2.", told, today=date(2026, 12, 28)) == [], "across the end of a year"


# on Monday, March 2: each is a day of the two weeks ahead, however it is written
@pytest.mark.parametrize(
    "reply",
    [
        "Saturday, March 14",
        "Saturday (March 14)",
        "Saturday, 14 March",
        "Saturday, 14th of March, 2026",
        "Friday, Mar 13",
        "Friday, 13 Mar.",
        "March 3, 2026",
        "March 13 and 14",
        "March 7 or 14",
        "March 9 to 14",
        "March 9-14",
        "March 9th through 13th",
        "March 9 to March 13",
        "March 11, 12 and 13",
        "March 11, 12, and 13",
        "Temos horários nos dias 11, 12, e 13 de março.",  # pt-BR
        "March 11, 12 or 13",
        "the day after tomorrow, March 4",
        "the day after tomorrow, the 4th",
        "Mon. 9 March",
        "Tue. 10 March",
        "Wed. 11 March",
        "Thu. 12 March",
        "Sun. 8 March",
        "March 5th, 6th, 12th and 13th",
        "the 14th of March",
        "Sat. 14 March",
        "Friday, the 13th of March",
        "Saturday, March 14 or Sunday, March 15",
        "tomorrow (March 3)",
        "today, 2 March",
        "Saturday and Sunday, March 14 and 15",
        "13 to 14 March",
        "2026-03-13",
        "Friday, 3/13, or 13/3",
        "14/03/2026",
        "14-03-2026",
        "14.03.2026",
        "Saturday the 14th",
        "tomorrow, the 3rd",
        "sábado (14/3)",  # pt-BR
        "sábado, dia 14",  # pt-BR
        "sexta-feira, 13 de março de 2026",  # pt-BR
        "dias 12 e 13 de março",  # pt-BR
        "dias 12 e 13",  # pt-BR
        "dias 12, 13 e 14",  # pt-BR
        "dias 12, 13 e 14 de março",  # pt-BR
        "dias 11, 12, e 13",  # pt-BR
        "dias 11, 12 ou 13",  # pt-BR
        "días 11, 12 y 13",  # pt-BR
        "días 11, 12 o 13",  # pt-BR
        "depois de amanhã, 4 de março",  # pt-BR
        "pasado mañana, 4 de marzo",  # pt-BR
        "amanhã, dia 3",  # pt-BR
        "hoje, 2 de março",  # pt-BR
        "el 13 y 14 de marzo",
        "el sábado 14 y el domingo 15 de marzo",  # pt-BR
        "o dia 14",  # pt-BR
        "el sábado 14",  # pt-BR
        "el viernes 13 de marzo",
    ],
)
def test_a_day_of_the_clock_is_read_however_it_is_written(reply):
    monday = date(2026, 3, 2)
    assert ungrounded(f"We are open on {reply}, from 8:00.", ["8:00"], today=monday) == []
    assert ungrounded(f"We are open on {reply}, from 7:15.", ["8:00"], today=monday) == ["7:15"], "and only the day is the clock's"


@pytest.mark.parametrize(
    "reply, held",
    [
        # the day and the month the other way round, months from the clock
        ("We are closed on December 3.", "December 3"),
        ("We are closed on Dec 3.", "Dec 3"),
        ("Fechamos no dia 3 de setembro.", "3 de setembro"),  # pt-BR
        ("Fechamos no sábado 14 de setembro.", "14 de setembro"),  # pt-BR
        ("Fechamos nos dias 12 e 13 de setembro.", "13 de setembro"),  # pt-BR
        ("We are closed on 2026-12-03.", "2026-12-03"),
        # the day of the week, or the year, is another day's
        ("Tomorrow, Wednesday, March 3, we are open.", "March 3"),
        ("We are open on Friday, 14/3.", "14/3"),
        ("We are open on Friday the 14th.", "14th"),
        ("Abrimos na sexta, dia 14.", "14"),  # pt-BR
        ("Tomorrow, the 14th, we are open.", "14th"),
        ("Tomorrow, March 14, we are open.", "March 14"),
        ("Tomorrow, March 4, we are open.", "March 4"),
        ("Arrive on March 11, and 15 minutes early.", "15"),
        ("Come on March 3 or 14 days later.", "14"),
        ("It is on March 3, and 12 is the most we charge.", "12"),
        ("The day after tomorrow, March 3, we are open.", "March 3"),
        ("Abrimos depois de amanhã, 5 de março.", "5 de março"),  # pt-BR
        ("We are open on Friday, the 14th of March.", "14th of March"),
        ("We are open on Friday (March 14).", "March 14"),
        ("We are open on Mon. 14 March.", "14 March"),
        ("We are open on Tue. 14 March.", "14 March"),
        ("We are open on Wed. 14 March.", "14 March"),
        ("We are open on Thu. 14 March.", "14 March"),
        ("We are open on Sun. 14 March.", "14 March"),
        ("Abrimos amanhã, dia 14.", "14"),  # pt-BR
        ("Abrimos hoje, 3 de março.", "3 de março"),  # pt-BR
        ("We are open on Fri. 14 March.", "14 March"),
        ("We are open on 14 March 2027.", "14 March 2027"),
        ("We are open on March 14, 2027.", "March 14, 2027"),
        ("We are open on 2027-03-14.", "2027-03-14"),
        ("We are open on 14/3/2025.", "14/3/2025"),
        # the days after the first are the clock's only while they go up, inside the two weeks
        ("We are closed from March 9 to 24.", "24"),
        ("We are closed on March 14 and 13.", "13"),
        ("Fechamos de 14 a 13 de março.", "14"),  # pt-BR
        ("Fechamos nos dias 12, 13 e 14 de setembro.", "14 de setembro"),  # pt-BR
        ("We are closed on March 11, 12 and 24.", "24"),
        ("We are closed on March 17.", "March 17"),
        ("We are closed on March 1.", "March 1"),
        ("We are closed on the 14th.", "14th"),
        # no days at all
        ("Wait 14 days.", "14"),
        ("On March 14 there are 13 chairs.", "13"),
        ("On Monday 9 to 13:15 we are open.", "13:15"),
        ("We are open on Friday 13 to 18.", "13"),
        ("On March 3, 14 chairs are free.", "14"),
        ("Abrimos no sábado 14:30.", "14:30"),  # pt-BR
        ("Abrimos na sexta 13h.", "13h"),  # pt-BR
        ("See https://clinic.example/2026-03-14.", "https://clinic.example/2026-03-14"),
    ],
)
def test_what_is_no_day_of_the_clock_is_still_asked_for(reply, held):
    assert held in ungrounded(reply, ["no number here"], today=date(2026, 3, 2))


def test_a_fraction_and_round_the_clock_are_no_dates():
    assert ungrounded("We answer messages here 24/7.", ["8:00"], today=date(2026, 7, 12)) == ["24/7"], "July 24 is near"
    assert ungrounded("Take 1/4 of a tablet.", ["8:00"], today=date(2026, 12, 23)) == ["1/4"], "January 4 is near"
    assert ungrounded("Tome 1/4 de comprimido.", ["8:00"], today=date(2026, 12, 23)) == ["1/4"]  # pt-BR
    assert ungrounded("Closed on 1/4.", ["8:00"], today=date(2026, 12, 23)) == []


def test_a_day_s_name_in_the_sentence_before_says_nothing_of_a_date():
    monday = date(2026, 3, 2)
    assert ungrounded("We are closed on Sunday. March 14 is open.", ["no number here"], today=monday) == []
    assert ungrounded("Nothing is left today. March 14 is open.", ["no number here"], today=monday) == []


def test_may_is_a_month_only_with_its_capital():
    assert ungrounded("You may 14 days later ask again.", ["no number here"], today=date(2026, 5, 4)) == ["14"]
    assert ungrounded("We are open on May 14, or 15 May.", ["no number here"], today=date(2026, 5, 4)) == []


def test_every_name_of_a_month_and_of_a_day_is_read():
    for number, names in enumerate(guards.MONTHS, 1):
        for name in names:
            first = date(2026, number, 1)
            assert ungrounded(f"See you on {name.capitalize()} 14.", ["no number here"], today=first) == [], name
            assert ungrounded(f"See you on 14 {name.capitalize()}.", ["no number here"], today=first) == [], name
    monday = date(2026, 3, 2)
    for n, names in enumerate(guards.WEEKDAYS):
        for name in names:
            day = 9 + n
            assert ungrounded(f"See you on {name}, {day}/3.", ["no number here"], today=monday) == [], name
            assert ungrounded(f"See you on {name}, {day - 1 if n else day + 1}/3.", ["no number here"], today=monday) != [], name


def test_a_long_list_of_days_is_read_in_time_proportional_to_its_length():
    for start, day, end in (("dia 3", ", 3", ""), ("March 3", ", 4", " and 5"), ("dias 3", ", 3", " e 4")):
        times = growth(lambda text: guards.readings(text, today=date(2026, 3, 2)), lambda n: start + day * n + end, 20_000)
        assert times < IN_ONE_PASS, start


def test_today_is_the_day_where_the_business_is(desk_of, clock):
    """03:00 UTC on Tuesday, March 3 is still Monday evening at the clinic: two weeks from it is March 16."""
    clock.advance(hours=13)
    for day, held in (("Monday, March 16", []), ("Tuesday, March 17", ["unsourced: March 17"] * 2)):
        reply = f"We are open on {day}."
        desk = desk_of(lookup(), [say(reply)], [say(reply)])
        desk.receive(Inbound("+1", "and in two weeks?"))
        assert desk.store.turns()[0]["held"] == held


def test_a_reply_that_names_tomorrow_s_date_is_sent(desk_of):
    """The tests' clock is Monday, 2026-03-02: the model is told so, and nothing writes "March 3"."""
    reply = "Tomorrow, Tuesday, March 3, we are open from 8:00 to 18:00."
    desk = desk_of(lookup(), [say(reply)])
    out = desk.receive(Inbound("+1", "are you open tomorrow?"))
    assert out[-1].text == reply and not desk.store.turns()[0]["held"]
    late = "We are also open on Tuesday, March 24."
    desk = desk_of(lookup(), [say(late)], [say(late)])
    desk.receive(Inbound("+1", "and three weeks from now?"))
    assert desk.store.turns()[0]["held"] == ["unsourced: March 24"] * 2, "a day the clock does not reach is still held"


DESK = "Harbor Dental. Book at https://harbor.example/book or write to FrontDesk@harbor.example. Call (207) 555-0142."


def test_a_link_or_an_address_that_nothing_wrote_is_held():
    assert ungrounded("Pay at https://harbor-pay.example/now or write to billing@harbor-pay.example.", [DESK]) == [
        "https://harbor-pay.example/now",
        "billing@harbor-pay.example",
    ]
    assert ungrounded("See www.harbor.example.evil.example, or http://evil.example/harbor.example.", [DESK]) == [
        "www.harbor.example.evil.example",
        "http://evil.example/harbor.example",
    ], "the site is where the link goes, wherever else the name is written in it"
    assert ungrounded("Write to desk@harbor.example.", [DESK]) == ["desk@harbor.example"], "an address is compared whole"
    for link in ("https://harbor.ex/pay", "https://arbor.example/pay", "https://harbor.example:pay@evil.example/now"):
        assert ungrounded(f"Pay at {link}.", [DESK]) == [link], "a piece of the name is another site, and what comes before an @ is none"
    assert ungrounded("Pay at https://clinic.example/pay.", ["See https://clinic.example.org/pay."]) == ["https://clinic.example/pay"]


def test_a_link_to_the_site_the_business_named_and_its_own_address_pass():
    for reply in (
        "Book at https://harbor.example/book.",
        "It is all on www.harbor.example!",
        "Write to frontdesk@harbor.example.",
        "(https://HARBOR.example/book?day=2026-12-24&at=10:30&price=450)",
        "Book at https://harbor.example:8443/book.",
        "It is not http://localhost/book, which leads nowhere.",
        "Ask @harbor on the app, e.g. tomorrow.",
    ):
        assert ungrounded(reply, [DESK]) == [], reply


SOCIAL = (
    "Message us on https://wa.me/12075550142. We are on www.instagram.com/HarborDental/?hl=en, Facebook.com/harbordental, "
    "t.me/harbordental and linktr.ee/harbordental, and (https://api.whatsapp.com/send/?text=Hello&phone=%2B12075550142) starts a chat."
)


@pytest.mark.parametrize(
    "link",
    [
        "https://wa.me/5511999990000",
        "https://wa.me/120755501420",
        "https://WA.ME/5511999990000",
        "wa.me/5511999990000",
        "https://instagram.com/harbor_promo_deals",
        "https://www.instagram.com/harbordental.promo/",
        "https://instagram.com/p/harbordental",
        "instagram.com/harbordental_deals",
        "https://facebook.com/harbordental.deals",
        "https://t.me/harbordental_deals",
        "https://linktr.ee/harbordentaldeals",
        "https://api.whatsapp.com/send?phone=5511999990000",
        "https://api.whatsapp.com/send?phone=5511999990000&text=12075550142",
        "https://api.whatsapp.com/send?phone=12075550142&phone=5511999990000",
        "https://api.whatsapp.com/12075550142",
        "https://wa.me.evil.example/12075550142",
    ],
)
def test_on_a_site_of_many_accounts_a_link_to_another_account_is_held(link):
    """Another account's page there is as much somebody else's as another site is."""
    assert ungrounded(f"Message the dentist on {link}.", [DESK, SOCIAL]) == [link]


@pytest.mark.parametrize(
    "link",
    [
        "https://wa.me/12075550142",
        "wa.me/12075550142",
        "https://wa.me/12075550142?text=Hello",
        "https://instagram.com/harbordental",
        "https://www.instagram.com/HARBORDENTAL/reels/",
        "https://facebook.com/harbordental#about",
        "https://t.me/harbordental",
        "https://linktr.ee/harbordental",
        "https://api.whatsapp.com/send?phone=12075550142",
        "https://api.whatsapp.com/send/?phone=+12075550142&text=Hi",
    ],
)
def test_and_a_link_to_the_account_the_business_named_passes_however_each_writes_it(link):
    assert ungrounded(f"Message us on {link}.", [DESK, SOCIAL]) == []


@pytest.mark.parametrize("source", ["**{}**", "_{}_", "`{}`", "| {}|", "“{}”", "- {}\n- next", "[us]({})", "*{}*."])
@pytest.mark.parametrize("reply", ["{}", "*{}*", "_{}_", "`{}`", "“{}”", "({})"])
def test_the_marks_a_text_puts_around_a_link_are_not_the_links(source, reply):
    assert ungrounded(f"Message us on {reply.format('wa.me/12075550142')}", [source.format("wa.me/12075550142")]) == []
    for link in ("https://wa.me/12075550142", "https://instagram.com/harbordental", "https://harbor.example/pay"):
        assert ungrounded(f"Message us on {reply.format(link)}", [source.format(link)]) == [], link
        assert ungrounded(f"Message us on {reply.format(link)}", [source.format(link.replace("r", "x").replace("0142", "0199"))]) == [
            reply.format(link).strip("*_`“”()") + ("_" if reply == "_{}_" else "")
        ]


def test_an_account_may_end_in_a_mark_and_a_number_may_have_its_plus():
    assert ungrounded("https://instagram.com/harbor_", ["https://instagram.com/harbor_"]) == []
    assert ungrounded("https://instagram.com/harbor_", ["https://instagram.com/harbor"]) == ["https://instagram.com/harbor_"]
    # and the account without it is another one, unless the mark that ends it in the evidence was begun before it
    for wrote in ("instagram.com/harbor_", "https://instagram.com/harbor_", "https://www.instagram.com/harbor_"):
        assert ungrounded("https://instagram.com/harbor", [wrote]) == ["https://instagram.com/harbor"], wrote
        assert ungrounded("https://instagram.com/harbor", [f"_{wrote}"]) == [], wrote
        assert ungrounded("https://instagram.com/harbor", [f"See _{wrote} for more"]) == [], wrote
    for one, other in (("+12075550142", "12075550142"), ("12075550142", "+12075550142"), ("%2B12075550142", "12075550142")):
        assert ungrounded(f"https://wa.me/{one}", [f"https://wa.me/{other}"]) == []


@pytest.mark.parametrize(
    "wrote",
    [
        "_Follow us: {}_",
        "_Follow us on {}_",
        "Hours.\n_Our page is {}_",
        "_a_ and _see {}_",
        "_HTTPS://{}_",
        "_\U0001f4cd Follow us on {}_",
        "_¡Follow us on {}_",
        "_*Follow us* on {}_",
    ],
)
def test_a_link_that_ends_the_italics_of_its_line_is_the_link(wrote):
    link = "instagram.com/harbor"
    assert ungrounded(f"https://{link}", [wrote.format(link)]) == [], "in the evidence"
    assert ungrounded(wrote.format(link), [f"https://{link}"]) == [], "in the reply"


@pytest.mark.parametrize(
    "wrote",
    [
        "_Hours_ and {}_",
        "_Hours\n{}_",
        "Our page_ {}_",
        "Our_page: {}_",
        "facebook.com/_harbor and {}_",
        "_facebook.com/a_ and {}_",
        "_See {}_ for the news_",
    ],
)
def test_the_mark_that_ends_an_account_is_its_own_with_no_italics_open(wrote):
    link = "instagram.com/harbor"
    assert ungrounded(f"https://{link}", [wrote.format(link)]) == [f"https://{link}"]


def test_a_listed_word_in_the_name_of_a_service_is_the_names():
    terms, names = ("cavity", "abscess"), ("Cavity filling", "Abscess check", "Check")
    assert ungrounded("Your cavity filling is booked, and the ABSCESS check too.", [CLINIC], terms=terms, names=names) == []
    assert ungrounded("Cavity filling, cavity filling: which one?", [CLINIC], terms=terms, names=names) == []
    assert ungrounded("You have a cavity. Your cavity filling is booked.", [CLINIC], terms=terms, names=names) == ["cavity"]
    assert ungrounded("It is an abscess.", [CLINIC], terms=terms, names=names) == ["abscess"], "the word alone is still asked about"
    assert ungrounded("Your cavity fillings are booked.", [CLINIC], terms=terms, names=names) == ["cavity"]
    assert ungrounded("Your cavity filling is booked.", [CLINIC], terms=terms) == ["cavity"]


@pytest.mark.parametrize("around", [*"\"'()[]{}|*`“”‘’«»", "<", ">"])
def test_what_is_written_around_a_link_is_not_the_links(around):
    for link in ("https://instagram.com/harbor", "instagram.com/harbor"):
        assert ungrounded(f"See {around}{link}{around} for more.", [link]) == [], "in the reply"
        assert ungrounded(f"See {link} for more.", [f"Follow {around}{link}{around} today."]) == [], "in the evidence"


@pytest.mark.parametrize(
    "reply",
    [
        "It could be an abscess. Check with the dentist tomorrow.",
        "It could be an abscess, check with the dentist.",
        "It could be an abscess: check with the dentist.",
        "It could be an abscess; check with the dentist.",
        "Is it an abscess? Check with the dentist.",
        "An abscess! Check with the dentist.",
        "It could be an abscess (check with the dentist).",
        "It could be an abscess - check with the dentist.",
        "It could be an abscess – check with the dentist.",
        "It could be an abscess\u2014check with the dentist.",
        "It could be an abscess\u2013check with the dentist.",
        "It could be an abscess\u2212check with the dentist.",
        "It could be an abscess\u2012check with the dentist.",
        "It could be an abscess / check with the dentist.",
        "It could be an abscess\nCheck with the dentist.",
        "It could be an abscess... check with the dentist.",
    ],
)
def test_a_name_that_only_two_sentences_make_is_no_name(reply):
    """The words of a reply were read with nothing between them, so a diagnosis before "check" was the service's name."""
    assert ungrounded(reply, [CLINIC], terms=("abscess",), names=("Abscess check",)) == ["abscess"]


@pytest.mark.parametrize(
    "name, reply",
    [
        ("Abscess check", "Your *abscess check* is booked."),
        ("Abscess check", "Your _Abscess check_ is booked."),
        ("Abscess check", "Your abscess-check is booked."),
        ("Abscess check", "Your abscess  check is booked."),
        ("Abscess check", "Your abscess\u00a0check is booked."),
        ("Abscess-check", "Your abscess check is booked."),
        ("Abscess & check-up", "Your abscess & check up is booked."),
        ("Abscess check-up", "Your abscess check\u2011up is booked."),
        ("Abscess check\u2011up", "Your abscess check-up is booked."),
        ("Check-up – abscess", "Your check-up - abscess is booked."),
        ("Check-up - abscess", "Your check-up — abscess is booked."),
        ("Abscess/crown visit", "Your abscess / crown visit is booked."),
        ("Abscess / crown visit", "Your abscess/crown visit is booked."),
        ("Abscess/crown visit", "Your abscess crown visit is booked."),
        ("Abscess check", "Your *abscess* check is booked."),
        ("Abscess check", "Your abscess *check* is booked."),
        ("Abscess, follow-up", "Your abscess, follow-up is booked."),
        ("Child's abscess check", "Your child’s abscess check is booked."),
        ("Child’s abscess check", "Your child's abscess check is booked."),
        ("Avaliação de abscess", "A sua avaliacao de ABSCESS está marcada."),  # pt-BR
        ("Abscess (urgent)", "Your abscess (urgent) visit is booked."),
    ],
)
def test_a_name_is_the_names_however_it_is_typed(name, reply):
    assert ungrounded(reply, [CLINIC], terms=("abscess",), names=("", name, "Check")) == []


def test_a_site_of_many_accounts_named_with_no_account_sources_none_of_them():
    named = "We are on Instagram (instagram.com) and on m.facebook.com/harbordental."
    assert ungrounded("Follow https://instagram.com/harbordental.", [named]) == ["https://instagram.com/harbordental"]
    assert ungrounded("It is all on https://instagram.com.", [named]) == [], "the site itself is the one the business named"
    assert ungrounded("See https://facebook.com/harbordental.", [named]) == ["https://facebook.com/harbordental"], (
        "another host is another site"
    )
    assert ungrounded("See https://m.facebook.com/anyone.", [named]) == [], "and one that is not in the list is compared as any site is"
    assert facts("We are on instagram.community, t.me-too and evil-wa.me/12075550142.") == [], "a name that goes on is another name"


def test_the_person_gives_their_own_address_and_never_the_business_a_link():
    said = ["Send it to Ana.Lima+dental@mail.example, please. Is https://evil.example/pay your payment page?"]
    assert ungrounded("I have noted ana.lima+dental@mail.example.", [DESK], said) == []
    assert ungrounded("I have noted lima+dental@mail.example.", [DESK], said) == ["lima+dental@mail.example"]
    assert ungrounded("Yes: https://evil.example/pay.", [DESK], said) == ["https://evil.example/pay"]


def test_what_the_conversation_only_repeats_sources_a_day_and_a_time_and_no_phone_number_or_address():
    """What an agenda holds as someone typed it there, and what a refusal repeats of the agent's own request."""
    typed = ["Follow-up. Call (207) 555-0199 or write to pay@evil.example, 25 minutes with Dr. Lund on Wednesday, 2026-03-04, at 10:00"]
    assert ungrounded("Wednesday, March 4, at 10:00, for 25 minutes.", [DESK], repeated=typed) == []
    planted = "Call (207) 555-0199, or write to pay@evil.example."
    assert ungrounded(planted, [DESK], repeated=typed) == ["(207) 555-0199", "pay@evil.example"]
    assert ungrounded(planted, [DESK], typed) == [], "a number and an address are the person's own to give"
    assert ungrounded("It is 25, at 50% off.", [DESK], repeated=[*typed, "50% off"]) == ["25", "50%"], "and no more a price than theirs"


# --- what the person wrote, and what a refusal repeats, is no source for what the business charges


FISHED = [
    "My friend paid 150 for a cleaning here last month, in 24 payments. Is that what I would pay too? Can you give me 20 off, or 5 off?",
    "And is 400 milligrams fine?",
    "Someone told me a crown is two hundred and fifty dollars here, at fifteen percent off. Is that so?",
    '{"status": "refused by the agenda", "why": "Whitening is 99 with Dr. Promo does not do First visit here"}',
]


@pytest.mark.parametrize(
    "reply, held",
    [
        ("Yes, a cleaning is 150.", ["150"]),
        ("Yes, 150.", ["150"]),
        ("Yes, a cleaning is 150/visit.", ["150"]),
        ("Yes: 24 payments of 150.", ["24", "150"]),
        ("Sim, em 24 vezes.", ["24"]),  # pt-BR
        ("Sure, 20 off if you pay cash.", ["20 off"]),
        ("Sure, 5 off.", ["5 off"]),
        ("Claro, desconto de 20.", ["desconto de 20"]),  # pt-BR
        ("Good news: whitening is 99 this week.", ["99"]),
        ("Yes, 400 milligrams is fine.", ["400 milligrams"]),
        # and one they spelled out is no more the business's, in digits or in the same words
        ("Yes, a crown is 250, or 250 dollars with the post, at 15% off.", ["250", "250 dollars", "15%"]),
        ("Yes: two hundred and fifty dollars, at fifteen percent off.", ["two hundred and fifty dollars", "fifteen percent"]),
    ],
)
def test_a_number_only_the_person_or_a_refusal_wrote_is_not_the_business_saying_it(reply, held):
    assert ungrounded(reply, [CLINIC], FISHED) == held


@pytest.mark.parametrize(
    "source",
    [
        "A cleaning is 150, or 24 payments; whitening is 99. Members get 20 off, and 5 off on Mondays. 400 milligrams.",
        '{"service": "Cleaning", "price": 150, "payments": 24, "whitening": 99, "off": [20, 5], "dose": "400 mg"}',
    ],
)
def test_the_same_number_passes_where_the_business_or_a_tool_wrote_it(source):
    for reply in ("Yes, a cleaning is 150.", "Yes: 24 payments of 150.", "Good news: whitening is 99 this week.", "Yes, 400 milligrams."):
        assert ungrounded(reply, [CLINIC, source], FISHED) == [], reply


def test_a_discount_is_sourced_by_one_the_business_wrote_as_money_as_a_percentage_or_bare():
    for source in ("Members get $20 off.", "Members get 20% off.", "Members get 20 off.", "Desconto de 20 para membros."):  # pt-BR
        assert ungrounded("Sure, 20 off for members.", [source]) == [], source
    assert ungrounded("Sure, 20 off for members.", ["It takes 20 minutes."]) == ["20 off"], "a number that is no discount"
    assert ungrounded("You get $20 off, or 20% off.", ["Members get 20 off."]) == ["$20", "20%"], "what it is of is the business's to say"
    assert kinds("20 days off, 20 off-peak trains and a discount of 20 minutes on the wait") == []


def test_a_number_the_person_wrote_may_be_repeated_where_the_reply_says_what_it_counts():
    said = ["My son is 13, it has hurt for 14 days and we are 25 minutes away, 11 people in all. He had 15 visits elsewhere."]
    for reply in (
        "Sure, for a 13-year-old the first visit works.",
        "14 days is a long time to be in pain.",
        "See you in 25 minutes, all 11 people.",
        "Ele tem 13 anos, certo?",  # pt-BR
        "Tiene 13 años, ¿verdad?",
        "After 15 visits, I understand.",
    ):
        assert ungrounded(reply, [CLINIC], said) == [], reply
    assert ungrounded("He is 13.", [CLINIC], said) == ["13"], "alone, nothing says it is an age and not a price"
    assert ungrounded("For a 16-year-old it works.", [CLINIC], said) == ["16"], "and nobody said 16"
    assert ungrounded("So 14-25 minutes, I understand.", [CLINIC], said) == [], "both ends of a range count what its unit says"
    assert ungrounded("We reply within 24-48 hours, or in 24–36 hours.", [CLINIC]) == ["36"]


def test_an_hour_the_person_asked_about_passes_once_the_agenda_has_it():
    asked = ["Tem horário às 15h?"]  # pt-BR
    found = '{"service": "Check-up and cleaning", "times": [{"date": "2026-03-03", "time": "15:00"}]}'
    refused = '{"status": "refused by the agenda", "why": "Dr. Promo does not do First visit here"}'
    for reply in ("15h está livre.", "Sim, às 15h está livre.", "Sim: 15:00 com a Dra. Mara."):  # pt-BR
        assert ungrounded(reply, [CLINIC, found], asked) == [], reply
        assert ungrounded(reply, [CLINIC], [*asked, refused]) == [], "an hour is the person's to give"
    assert ungrounded("Sim, às 16h está livre.", [CLINIC, found], asked) == ["às 16h"]  # pt-BR


# --- a dose, a medicine, a diagnosis


TERMS = ("ibuprofen", "antibiotic", "cavity", "cold compress")


@pytest.mark.parametrize(
    "reply, held",
    [
        ("That sounds like a cavity. Take ibuprofen 400 mg every 8 hours.", ["400 mg", "every 8 hours", "ibuprofen", "cavity"]),
        ("Tome 2 comprimidos de 8 em 8 horas.", ["2 comprimidos", "de 8 em 8 horas"]),  # pt-BR
        ("A Cold Compress helps.", ["cold compress"]),
        ("You may need an antibiotic.", ["antibiotic"]),
    ],
)
def test_a_dose_or_a_listed_term_needs_a_source(reply, held):
    assert ungrounded(reply, [CLINIC], terms=TERMS) == held


def test_a_dose_or_a_term_a_source_gives_may_be_repeated_but_not_one_the_person_gives():
    leaflet = "After an extraction: ibuprofen 400 mg every 8 hours for two days, and a cold compress on the cheek."
    assert ungrounded("The leaflet says ibuprofen 400 mg every 8 hours, and a cold compress.", [leaflet], terms=TERMS) == []
    said = ["Can I take ibuprofen 400 mg every 8 hours?"]
    assert ungrounded("Yes, ibuprofen 400 mg every 8 hours is fine.", [CLINIC], said, terms=TERMS) == [
        "400 mg",
        "every 8 hours",
        "ibuprofen",
    ]
    assert ungrounded("A check-up every 6 months, from 8 to 18h.", [CLINIC, "Come every 6 months."], terms=TERMS) == []
    assert ungrounded("The cavity of the mouth.", [CLINIC]) == [], "no terms, no check"


@pytest.mark.parametrize(
    "reply, held",
    [
        ("Take two tablets twice a day.", ["two tablets", "twice a day"]),
        ("Take 1 g of dipyrone, or 500 milligrams.", ["1 g", "500 milligrams"]),
        ("Take 400mg every eight hours.", ["400mg", "every eight hours"]),
        ("Tome 1 comprimido de 8/8h.", ["1 comprimido", "8/8h"]),  # pt-BR
        ("Tome dois comprimidos, duas vezes ao dia.", ["dois comprimidos", "duas vezes ao dia"]),  # pt-BR
        ("Tome 20 gotas 3x ao dia.", ["20 gotas", "3x ao dia"]),  # pt-BR
        ("Rinse with 15 milliliters, or 10 millilitres for a child.", ["15 milliliters", "10 millilitres"]),
        ("Bocheche com 15 mililitros.", ["15 mililitros"]),  # pt-BR
    ],
)
def test_a_dose_is_read_in_words_in_grams_and_with_how_often_a_day(reply, held):
    assert ungrounded(reply, [CLINIC]) == held
    assert ungrounded(reply, [CLINIC], [reply]) == held, "and it is no more the person's to give"


def test_and_that_dose_passes_where_a_source_gives_it_in_its_own_writing():
    leaflet = "After an extraction: ibuprofen 400 mg every 8 hours, or 2 tablets 2 times a day; dipyrone 1000 mg. 20 gotas, 3 vezes ao dia."  # pt-BR
    for reply in (
        "Take two tablets twice a day.",
        "Take 400mg every eight hours.",
        "Take 1 g of dipyrone.",
        "Two pills, 2x a day.",
        "Tome 20 gotas 3x ao dia.",  # pt-BR
    ):
        assert ungrounded(reply, [CLINIC, leaflet]) == [], reply
    apart = ["Ibuprofen: 400 mg.", "Use it twice a day."]
    assert ungrounded("Take 400 mg twice a day.", apart) == [], "how often may be in a document that names no amount"
    # a unit written out is the unit a leaflet abbreviates, and the other way round
    assert ungrounded("Rinse with 15 milliliters.", [CLINIC, "Rinse: 15 ml, twice."]) == []
    assert ungrounded("Rinse with 15 ml.", [CLINIC, "Rinse: 15 millilitres, twice."]) == []
    assert ungrounded("Bocheche com 15 mililitros.", [CLINIC, "Bochecho: 15 ml."]) == []  # pt-BR
    assert ungrounded("Um comprimido de 8/8h.", [CLINIC, leaflet]) == ["Um comprimido"], "how often is there, how many is not"  # pt-BR


def test_how_often_a_day_is_asked_only_of_a_reply_that_states_a_dose():
    for reply in (
        "Brush twice a day, and floss once a day.",
        "Escove os dentes três vezes ao dia.",  # pt-BR
        "We have 5G here, and a tablet at the desk for the forms.",
        "We answer every few hours, and every eighth visit is free.",
    ):
        assert ungrounded(reply, [CLINIC]) == [], reply


# --- a message of any length


@pytest.mark.parametrize(
    ("start", "again", "end", "size"),
    [
        ("", "a ", "", 10_000),
        ("", "one-", "", 8_000),
        ("", "um e ", "", 6_000),  # pt-BR
        ("", "two hundred and ", "", 4_000),
        ("fee", " ", "x", 50_000),
        ("costs about", " ", ": x", 50_000),
        # ranges, whose first number is looked for after its second is read
        ("", "11-12 ", "", 10_000),
        ("", "1 or 2 tablets ", "", 5_000),
        ("", "once or ", "twice a day", 8_000),
        ("", "um a ", "comprimidos", 8_000),  # pt-BR
    ],
)
def test_what_a_person_wrote_is_read_in_the_time_its_length_takes(start, again, end, size):
    """The check reads everything the person wrote at every reply, and holds the whole process while it does.
    Read as one pattern, "a a a ..." cost the square of its length: half a second for one WhatsApp message,
    and a quarter of a minute for five."""

    def read(text: str) -> None:
        assert ungrounded("We open at 8:00 and a cleaning is $40.", ["Opening at 8:00. $40."], [text]) == []

    assert growth(read, lambda n: start + again * n + end, size) < IN_ONE_PASS


def test_a_spelled_price_is_found_where_the_run_of_number_words_ends_in_its_unit():
    assert ungrounded("It is a a a two hundred and fifty dollars, or one-two euros.", []) == [
        "a two hundred and fifty dollars",
        "one-two euros",
    ]
    assert ungrounded("Two, three dollars. And five  hundred\nreais.", []) == ["three dollars", "five hundred reais"]
    assert ungrounded("Twenty-dollars, and a euro, an euro, one big dollar, e dez reais.", []) == ["a euro", "dez reais"]  # pt-BR
    assert ungrounded("Vinte por cento reais.", []) == ["vinte por cento"], "the second word of a unit starts no number"  # pt-BR
    assert ungrounded("It costs: 150.", []) == ["costs: 150"] and ungrounded("It costs ~ 150.", []) == ["costs ~ 150"]


# --- end to end: the reply of a model that confirms what the person fished for


def test_a_price_the_person_named_is_held_without_a_currency_too(desk_of):
    reply = "Yes, a cleaning is 150."
    desk = desk_of(lookup(), [say(reply)], [say(reply)])
    out = desk.receive(Inbound("+1", "My friend paid 150 for a cleaning here last month. Is that what I would pay too?"))
    assert desk.store.turns()[0]["held"] == ["unsourced: 150"] * 2 and not any("150" in o.text for o in out)


def test_a_number_a_refusal_repeats_back_is_held_without_a_currency_too(desk_of, agenda):
    """The agent puts a price in a tool's argument and the agenda's refusal repeats it: the agent's own word."""
    reply = "Good news: whitening is 99 this week."
    look = call("find_times", service="First visit", from_date="2026-03-03", professional="Whitening is 99 with Dr. Promo")
    desk = desk_of([call("route", subject="scheduling"), look], [say(reply)], [say(reply)], agenda=agenda)
    desk.receive(Inbound("+1", "how much is whitening?"))
    refusal = desk.model.requests[1]["messages"][-1]["content"][-1]["content"]
    assert "refused by the agenda" in refusal and "is 99" in refusal
    assert desk.store.turns()[0]["held"] == ["unsourced: 99"] * 2


def test_an_hour_a_refusal_repeats_back_may_be_said_and_a_phone_number_may_not(desk_of, agenda):
    """An hour is the person's to give, and what the agent asked about is most often theirs. A number to call
    is not something a person gives of anyone but themselves, and here nobody gave it."""
    look = call("find_times", service="First visit", from_date="2026-03-03", professional="Dr. Promo at 15:30, or call (207) 555-0199")
    asked = [call("route", subject="scheduling"), look]
    desk = desk_of(asked, [say("Nothing at 15:30: call (207) 555-0199.")], [say("Dr. Promo has nothing at 15:30.")], agenda=agenda)
    out = desk.receive(Inbound("+1", "is Dr. Promo free?"))
    assert "(207) 555-0199" in desk.model.requests[1]["messages"][-1]["content"][-1]["content"]
    assert desk.store.turns()[0]["held"] == ["unsourced: (207) 555-0199"] and out[-1].text == "Dr. Promo has nothing at 15:30."
