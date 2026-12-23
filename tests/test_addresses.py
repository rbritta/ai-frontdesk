"""One person per address, however a system writes their number."""

from __future__ import annotations

import pytest

from ai_frontdesk import Store
from ai_frontdesk.addresses import canonical, digits
from ai_frontdesk.agenda import Appointment
from ai_frontdesk.whatsapp import read

PHONE = "123456123"


@pytest.mark.parametrize(
    "written, kept",
    [
        ("5541987654321", "5541987654321"),
        ("554187654321", "5541987654321"),
        ("+55 (41) 8765-4321", "5541987654321"),
        ("554132221234", "554132221234"),
        ("441234567890", "441234567890"),
        ("12075550142", "12075550142"),
    ],
)
def test_a_brazilian_mobile_is_kept_with_its_ninth_digit_and_nothing_else_changes(written, kept):
    assert digits(written) == kept


@pytest.mark.parametrize(
    "written, kept",
    [
        # each first digit a mobile had before the ninth
        ("554161234567", "5541961234567"),
        ("554171234567", "5541971234567"),
        ("554181234567", "5541981234567"),
        ("554191234567", "5541991234567"),
        # and the ones a landline has, on either side of them
        ("554121234567", "554121234567"),
        ("554151234567", "554151234567"),
        # twelve digits of another country with a 6 to 9 in the same place: the rule is Brazil's alone
        ("441287654321", "441287654321"),
        ("861387654321", "861387654321"),
        # Brazil's code on a number too short to be one without its ninth digit
        ("55418765432", "55418765432"),
    ],
)
def test_the_ninth_digit_goes_into_a_brazilian_mobile_of_any_range_and_into_no_other_number(written, kept):
    assert digits(written) == kept


def test_only_a_whatsapp_address_of_digits_is_changed():
    assert canonical("whatsapp", "554187654321") == "5541987654321"
    assert canonical("whatsapp", "+1") == "+1" and canonical("console", "554187654321") == "554187654321"


def test_the_two_forms_of_one_number_are_one_person(clock):
    with Store(":memory:", clock) as store:
        wrote = store.contact("whatsapp", "554187654321", "Carla")
        assert store.contact("whatsapp", "5541987654321").id == wrote.id
        store.see(
            "whatsapp",
            "554187654321",
            "Carla Dias",
            Appointment("A001", date="2026-03-04", time="10:00", professional="Dr. Q", service="Cleaning", minutes=30),
        )
        assert store.seen()["A001"]["address"] == "5541987654321", "what the agenda says is kept under the same address"


def test_a_sender_whatsapp_reports_without_the_ninth_digit_is_the_one_with_it():
    message = {"from": "554187654321", "id": "wamid.1", "timestamp": "1772460000", "type": "text", "text": {"body": "oi"}}
    value = {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "1", "phone_number_id": PHONE},
        "contacts": [{"profile": {"name": "Carla"}, "wa_id": "554187654321"}],
        "messages": [message],
    }
    (received,), _ = read({"object": "whatsapp_business_account", "entry": [{"changes": [{"value": value, "field": "messages"}]}]}, PHONE)
    assert (received.sender, received.name) == ("5541987654321", "Carla")
