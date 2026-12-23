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


@pytest.mark.parametrize(
    "written", [ADA, "+12075550100", "+1 (207) 555-0100", "1-207-555-0100", "1.207.555.0100", " 1 207 555 0100 ", "+1/207/555/0100"]
)
def test_a_number_on_whatsapp_is_one_address_however_it_is_punctuated(written):
    assert canonical("whatsapp", written) == ADA and Person("whatsapp", written) == Person("whatsapp", ADA)


# the same number as it leaves a page, an editor and the integrations a clinic's software is fed by
PASTED = [
    "\u202a+1 (207) 555-0100\u202c",  # copied from a page: the marks of direction around it are not on the screen
    "\ufeff12075550100",  # the first cell of a spreadsheet saved with a byte-order mark
    "+1 207\u200b555\u200b0100",  # zero-width spaces
    "+1 207 555\u20130100",  # an editor's en dash
    "+1 (207) 555\u20110100",  # and its hyphen that does not break the line
    "1\u2014207\u2014555\u20140100",
    "\uff11\uff12\uff10\uff17\uff15\uff15\uff15\uff10\uff11\uff10\uff10",  # digits of full width
    "whatsapp:+12075550100",
    "WhatsApp: +1 (207) 555-0100",
    "tel:+1-207-555-0100",
    ADA + "@c.us",
    ADA + "@s.whatsapp.net",
    "whatsapp:" + ADA + "@C.US",
    " tel:" + ADA + "@c.us\n",
]


@pytest.mark.parametrize("written", PASTED)
def test_a_number_is_one_address_as_a_page_an_editor_or_an_integration_writes_it(written):
    """What the eye does not see, a dash of any kind, and the two prefixes and two endings a number travels
    with: kept as it came, each was a second person, with no "stop" on record."""
    assert canonical("whatsapp", written) == ADA and Person("whatsapp", written) == Person("whatsapp", ADA)
    assert digits(written) == ADA, "and it is the number the channel sends to"


def test_only_a_number_on_whatsapp_is_changed():
    assert canonical("whatsapp", "554187654321") == "5541987654321" and canonical("whatsapp", "+55 41 8765-4321") == "5541987654321"
    assert canonical("console", "554187654321") == "554187654321" and canonical("console", "+1 207") == "+1 207"
    for no_number in ("ada", "ada 2", "US.13491208655302741918", "+", ""):
        assert canonical("whatsapp", no_number) == no_number, "what is no number stays as written: two of them are two people"
    # nor is what an integration writes around a number one, without the number, or with more than it
    group, device = "120363041234567890" + "@g.us", "12075550100:12" + "@s.whatsapp.net"
    for no_number in ("whatsapp:", "tel:ada", "ada" + "@c.us", "\u202a\u202c", group, device, "+1 207 555 0100 ext 5", "sms:+12075550100"):
        assert canonical("whatsapp", no_number) == no_number, no_number
    assert canonical("console", "whatsapp:+12075550100") == "whatsapp:+12075550100", "another channel's address is as typed"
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


def listing(*addresses: str, channel: str = "whatsapp", **others: str):
    """A server whose agenda has one check-up on Wednesday at 10:00 for each address, written as given: on
    WhatsApp, and then one for each of `others`, an address by its channel."""
    from test_mcp import GOOD, answering

    wednesday = {**GOOD, "date": "2026-03-04", "time": "10:00"}
    people = [*((channel, a) for a in addresses), *others.items()]
    listed = [
        {**wednesday, "id": f"A{i}", "person": {"channel": on, "address": a, "name": "Ada Byron"}} for i, (on, a) in enumerate(people, 1)
    ]
    return answering(list_agenda={"appointments": listed}, list_services={"services": []})


@pytest.mark.parametrize("written", ["+1 (207) 555-0100", "+12075550100", ADA, *PASTED])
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


@pytest.mark.parametrize("written", ["+1 207 555 0100 (mobile)", "Ada: +1 (207) 555-0100", "p:+12075550100", "+1 207 555 0100\n(mobile)"])
def test_no_message_is_started_to_the_digits_of_someone_who_said_stop_when_the_address_is_no_number(desk_of, clock, written):
    """An address the desk does not read as a number is another person to the store, and the channel sends to
    its digits all the same: the reminder reached who had said stop."""
    desk = desk_of(agenda=listing(written, "12075550111"))
    desk.tick()
    desk.receive(Inbound(ADA, "stop", channel="whatsapp"))
    clock.advance(hours=25)
    (other,) = desk.tick()
    assert other.address == "12075550111", "whoever did not say stop is reminded"
    (notice,) = desk.operator.take()
    assert (notice.kind, notice.contact.address) == ("alert", written) and notice.text.startswith("Hi Ada!")
    assert notice.reason.startswith(
        f"the agenda writes this address as {' '.join(written.split())!r}, which the desk does not read as a number, and its "
        "digits are the number of someone who asked for no messages: not sent (reminder: appointment A1, "
    )
    assert [(r["appointment"], r["status"]) for r in desk.store.outreach()] == [
        ("A1", "skipped: the digits of someone who asked for no messages"),
        ("A2", "sent"),
    ]
    assert not desk.store.stopped("whatsapp", "12075550111"), "who was reminded is on record, and asked for nothing"
    clock.advance(minutes=5)
    assert desk.tick() == [] and desk.operator.take() == [], "said once"


def test_an_address_that_is_no_number_is_written_to_when_nobody_with_its_digits_said_stop(desk_of, clock):
    """And an address of another channel is nobody's number: the digits are where WhatsApp sends, and only it."""
    desk = desk_of(agenda=listing("+1 207 555 0100 (mobile)", "name only", console="+1 (207) 555-0111"))
    desk.tick()
    desk.receive(Inbound("12075550111", "stop", channel="whatsapp"))  # someone else
    clock.advance(hours=25)
    assert [o.address for o in desk.tick()] == ["+1 207 555 0100 (mobile)", "name only", "+1 (207) 555-0111"]
    assert desk.operator.take() == []
    assert not desk.store.stopped("whatsapp", ADA) and desk.store.stopped("whatsapp", "+1 (207) 555-0111")
    assert not desk.store.stopped("console", "12075550111"), "on their channel"
    assert len(desk.store.find_contacts("")) == 4, "and nobody is created by asking"


def as_before(path, *rows: str) -> None:
    """Rows written into a store's file as an earlier version wrote them: the address as it came."""
    old = sqlite3.connect(path)
    for row in rows:
        old.execute(row)
    old.commit()
    old.close()


TYPED = "+1 (207) 555-0100"
SEEN = (
    "INSERT INTO agenda_seen (appointment, channel, address, name, service, date, time, professional, minutes, status, seen_at) "
    f"VALUES ('A1', 'whatsapp', '{TYPED}', 'Ada', 'Cleaning', '2026-03-04', '10:00', 'Dr. Q', 30, 'booked', '2026-03-01T09:00:00+00:00')"
)


def contact(address: str, opted_out: bool = False, channel: str = "whatsapp") -> str:
    out = "'2026-03-01T10:00:00+00:00'" if opted_out else "NULL"
    return f"INSERT INTO contacts (channel, address, name, opted_out_at, created_at) VALUES ('{channel}', '{address}', 'Ada', {out}, '2026-03-01T09:00:00+00:00')"


@pytest.mark.parametrize("typed", ["+1 (207) 555-0100", *PASTED])
def test_a_person_an_earlier_version_kept_under_a_punctuated_number_is_still_found(tmp_path, clock, typed):
    path = tmp_path / "desk.db"
    Store(path, clock).close()  # the tables
    as_before(path, contact("12075550199"), contact(typed, opted_out=True), contact(typed, channel="console"), SEEN.replace(TYPED, typed))
    with Store(path, clock) as store:
        ada = store.contact("whatsapp", ADA)
        assert (ada.id, ada.address, ada.name, ada.opted_out) == (2, ADA, "Ada", True), "their history and their stop, under the number"
        assert store.contact("whatsapp", typed).id == 2 and store.seen()["A1"]["address"] == ADA
        assert [c.address for c in store.find_contacts("")] == ["12075550199", ADA, typed], "another channel's is as typed"


@pytest.mark.parametrize("stopped", ["+1 (207) 555-0100", "+12075550100", ADA])
def test_a_person_kept_twice_is_the_one_under_the_number_and_a_stop_said_to_either_holds(tmp_path, clock, stopped):
    """The bug this closes left them twice: once as they wrote, once as the agenda wrote them."""
    path = tmp_path / "desk.db"
    Store(path, clock).close()  # the tables
    as_before(path, *[contact(a, opted_out=a == stopped) for a in ("+1 (207) 555-0100", ADA, "+12075550100")])
    with Store(path, clock) as store:
        assert [(c.id, c.address) for c in store.find_contacts("")] == [(1, "+1 (207) 555-0100"), (2, ADA), (3, "+12075550100")]
        assert store.contact("whatsapp", "+1 (207) 555-0100").id == 2 and store.contact("whatsapp", ADA).opted_out


@pytest.mark.parametrize("typed", PASTED[::3])
@pytest.mark.parametrize("stopped", ["as the agenda wrote them", "as they wrote"])
def test_a_person_the_version_before_kept_twice_under_a_form_it_did_not_read_is_one_from_here_on(tmp_path, clock, typed, stopped):
    """The version that read punctuation and nothing else left them twice when the agenda wrote the number with
    a prefix or an invisible mark: the stop under either row holds for the one the desk now finds."""
    path = tmp_path / "desk.db"
    Store(path, clock).close()  # the tables
    as_before(
        path,
        contact(ADA, opted_out=stopped == "as they wrote"),
        contact(typed, opted_out=stopped != "as they wrote"),
        SEEN.replace(TYPED, typed),
    )
    with Store(path, clock) as store:
        assert [(c.id, c.address) for c in store.find_contacts("")] == [(1, ADA), (2, typed)]
        assert store.contact("whatsapp", typed).id == 1 and store.contact("whatsapp", ADA).opted_out
        assert store.seen()["A1"]["address"] == ADA and store.stopped("whatsapp", typed)


def test_someone_kept_twice_who_turns_the_messages_back_on_has_them_on_after_the_next_start(tmp_path, clock):
    """The stop of the row nobody finds any more is carried over once: carried at every start, it would undo what
    they, or the team, decided since."""
    path = tmp_path / "desk.db"
    Store(path, clock).close()  # the tables
    as_before(path, contact("+1 (207) 555-0100", opted_out=True), contact(ADA))
    with Store(path, clock) as store:
        ada = store.contact("whatsapp", ADA)
        assert ada.opted_out
        store.set_opted_out(ada.id, False)
    with Store(path, clock) as store:
        assert not store.contact("whatsapp", ADA).opted_out and not store.stopped("whatsapp", ADA)
        store.set_opted_out(ada.id, True)
    with Store(path, clock) as store:
        assert store.contact("whatsapp", ADA).opted_out, "and a stop said since holds"


def test_a_stop_said_under_both_rows_of_a_person_keeps_the_day_it_has_under_the_number(tmp_path, clock):
    """The row the desk finds from here on had its own stop, said a month before the other's: that day stays."""
    path = tmp_path / "desk.db"
    Store(path, clock).close()  # the tables
    first = contact(ADA, opted_out=True).replace("2026-03-01T10:00", "2026-02-01T10:00")
    as_before(path, first, contact("+1 (207) 555-0100", opted_out=True))
    with Store(path, clock) as store:
        assert store.contact("whatsapp", "+1 (207) 555-0100").id == 1 and store.contact("whatsapp", ADA).opted_out
        assert [(r["opted_out_at"] or "")[:10] for r in store._db.execute("SELECT opted_out_at FROM contacts ORDER BY id")] == [
            "2026-02-01",
            "",
        ]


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
        "UPDATE people SET address = 'whatsapp:+1 207 555\u20130122' WHERE id = 3",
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
