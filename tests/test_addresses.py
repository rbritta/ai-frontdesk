"""One person per address, however a system writes their number."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from ai_frontdesk import Inbound, Store
from ai_frontdesk.addresses import canonical, digits
from ai_frontdesk.agenda import Appointment, Person
from ai_frontdesk.agenda_server import ReferenceAgenda, load_settings
from ai_frontdesk.whatsapp import read

from conftest import CLINIC

PHONE = "123456123"
ADA, MARA = "12075550100", "Dr. Mara Quinn"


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


@pytest.mark.parametrize("written", [ADA, "+12075550100", "+1 (207) 555-0100", "1-207-555-0100", "1.207.555.0100", " 1 207 555 0100 "])
def test_a_number_on_whatsapp_is_one_address_however_it_is_punctuated(written):
    assert canonical("whatsapp", written) == ADA and Person("whatsapp", written) == Person("whatsapp", ADA)


def test_only_a_number_on_whatsapp_is_changed():
    assert canonical("whatsapp", "554187654321") == "5541987654321" and canonical("whatsapp", "+55 41 8765-4321") == "5541987654321"
    assert canonical("console", "554187654321") == "554187654321" and canonical("console", "+1 207") == "+1 207"
    for no_number in ("ada", "ada 2", "US.13491208655302741918", "+", ""):
        assert canonical("whatsapp", no_number) == no_number, "what is no number stays as written: two of them are two people"
    assert Person("console", "+1 207").address == "+1 207" and Person("whatsapp", None).address is None  # type: ignore[arg-type]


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


def listing(*addresses: str):
    """A server whose agenda has one check-up on Wednesday at 10:00 for each address, written as given."""
    from test_mcp import GOOD, answering

    wednesday = {**GOOD, "date": "2026-03-04", "time": "10:00"}
    listed = [
        {**wednesday, "id": f"A{i}", "person": {"channel": "whatsapp", "address": a, "name": "Ada Byron"}}
        for i, a in enumerate(addresses, 1)
    ]
    return answering(list_agenda={"appointments": listed}, list_services={"services": []})


@pytest.mark.parametrize("written", ["+1 (207) 555-0100", "+12075550100", ADA])
def test_who_said_stop_is_not_reminded_however_the_agenda_writes_their_number(desk_of, clock, written):
    """The agenda's software keeps the phone as it was typed. Read as another address it was another person:
    one who never said stop, and the reminder went out."""
    desk = desk_of(agenda=listing(written))
    desk.tick()
    desk.receive(Inbound(ADA, "stop", channel="whatsapp"))
    clock.advance(hours=25)
    assert desk.tick() == []
    assert [(c.address, c.opted_out) for c in desk.store.find_contacts("")] == [(ADA, True)], "one person, who said stop"


def test_a_reminder_goes_to_the_number_and_not_to_its_punctuation(desk_of, clock):
    desk = desk_of(agenda=listing("+1 (207) 555-0100"))
    desk.tick()
    clock.advance(hours=25)
    (sent,) = desk.tick()
    assert (sent.address, sent.template) == (ADA, "reminder")
    assert desk.store.seen()["A1"]["address"] == ADA


def as_before(path, *rows: str) -> None:
    """Rows written into a store's file as an earlier version wrote them: the address as it came."""
    old = sqlite3.connect(path)
    for row in rows:
        old.execute(row)
    old.commit()
    old.close()


SEEN = (
    "INSERT INTO agenda_seen (appointment, channel, address, name, service, date, time, professional, minutes, status, seen_at) "
    "VALUES ('A1', 'whatsapp', '+1 (207) 555-0100', 'Ada', 'Cleaning', '2026-03-04', '10:00', 'Dr. Q', 30, 'booked', '2026-03-01T09:00:00+00:00')"
)


def contact(address: str, opted_out: bool = False, channel: str = "whatsapp") -> str:
    out = "'2026-03-01T10:00:00+00:00'" if opted_out else "NULL"
    return f"INSERT INTO contacts (channel, address, name, opted_out_at, created_at) VALUES ('{channel}', '{address}', 'Ada', {out}, '2026-03-01T09:00:00+00:00')"


def test_a_person_an_earlier_version_kept_under_a_punctuated_number_is_still_found(tmp_path, clock):
    path = tmp_path / "desk.db"
    Store(path, clock).close()  # the tables
    as_before(
        path, contact("12075550199"), contact("+1 (207) 555-0100", opted_out=True), contact("+1 (207) 555-0100", channel="console"), SEEN
    )
    with Store(path, clock) as store:
        ada = store.contact("whatsapp", ADA)
        assert (ada.id, ada.address, ada.name, ada.opted_out) == (2, ADA, "Ada", True), "their history and their stop, under the number"
        assert store.contact("whatsapp", "+1 (207) 555-0100").id == 2 and store.seen()["A1"]["address"] == ADA
        assert [c.address for c in store.find_contacts("")] == ["12075550199", ADA, "+1 (207) 555-0100"], "another channel's is as typed"


@pytest.mark.parametrize("stopped", ["+1 (207) 555-0100", "+12075550100", ADA])
def test_a_person_kept_twice_is_the_one_under_the_number_and_a_stop_said_to_either_holds(tmp_path, clock, stopped):
    """The bug this closes left them twice: once as they wrote, once as the agenda wrote them."""
    path = tmp_path / "desk.db"
    Store(path, clock).close()  # the tables
    as_before(path, *[contact(a, opted_out=a == stopped) for a in ("+1 (207) 555-0100", ADA, "+12075550100")])
    with Store(path, clock) as store:
        assert [(c.id, c.address) for c in store.find_contacts("")] == [(1, "+1 (207) 555-0100"), (2, ADA), (3, "+12075550100")]
        assert store.contact("whatsapp", "+1 (207) 555-0100").id == 2 and store.contact("whatsapp", ADA).opted_out


def test_nobody_is_stopped_by_a_file_with_no_stop_in_it(tmp_path, clock):
    path = tmp_path / "desk.db"
    Store(path, clock).close()  # the tables
    as_before(path, contact("+1 (207) 555-0100"), contact(ADA), contact("554187654321"))
    with Store(path, clock) as store:
        assert [(c.address, c.opted_out) for c in store.find_contacts("")] == [
            ("+1 (207) 555-0100", False),
            (ADA, False),
            ("5541987654321", False),
        ]


def test_the_reference_agenda_keeps_one_person_per_number_too(tmp_path, clock):
    """In its file from an earlier version as well, where a person may be there twice: what was booked
    under the number as someone typed it is theirs, and is found."""
    path, settings = tmp_path / "agenda.db", load_settings(CLINIC / "agenda.toml")
    with closing(ReferenceAgenda(settings, path, clock)) as agenda:
        typed = agenda.book(Person("whatsapp", "+1 (207) 555-0100", "Ada Byron"), "Follow-up", "2026-03-03", "09:30", MARA)
        assert agenda.appointments(Person("whatsapp", ADA)) == [typed]
        assert [b.person.address for b in agenda.between("2026-03-02", "2026-03-06")] == [ADA]
        theirs = agenda.book(Person("whatsapp", "12075550111"), "Follow-up", "2026-03-04", "09:30", MARA)
        bos = agenda.book(Person("whatsapp", "12075550122", "Bo Li"), "Follow-up", "2026-03-05", "09:30", MARA)
    as_before(
        path,
        "UPDATE people SET address = '+1 (207) 555-0100' WHERE id = 1",
        f"UPDATE people SET address = '{ADA}' WHERE id = 2",
        "UPDATE people SET address = '+1 207 555 0122' WHERE id = 3",
    )
    with closing(ReferenceAgenda(settings, path, clock)) as agenda:
        assert agenda.appointments(Person("whatsapp", ADA)) == [typed, theirs] and agenda.appointments(
            Person("whatsapp", "12075550122")
        ) == [bos]
        assert agenda.cancel(Person("whatsapp", ADA), typed.id).status == "cancelled"
        assert [tuple(r) for r in agenda._db.execute("SELECT address, name FROM people ORDER BY id")] == [
            (ADA, "Ada Byron"),
            ("12075550122", "Bo Li"),
        ]
