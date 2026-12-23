from __future__ import annotations

import pytest

from ai_frontdesk import Store


@pytest.fixture
def store(clock):
    with Store(":memory:", clock) as s:
        yield s


def test_a_person_is_an_address_on_a_channel(store):
    ada = store.contact("whatsapp", "+1", "Ada")
    assert (ada.id, ada.name, ada.registration, ada.disclosed) == (1, "Ada", {}, False)
    assert store.contact("whatsapp", "+1", "Someone else").name == "Ada", "the first name the channel gave is kept"
    assert store.contact("console", "+1").id == 2, "the same address on another channel is another person"
    assert store.contact("whatsapp", "+2").name is None and store.contact("whatsapp", "+2", "Bo").name == "Bo"
    assert (store.contact_by_id(1).address, store.contact_by_id(2).address) == ("1", "+1"), "a number is its digits on WhatsApp"
    with pytest.raises(LookupError, match="no contact 9"):
        store.contact_by_id(9)


def test_disclosure_and_registration_are_kept(store):
    ada = store.contact("console", "+1")
    store.set_disclosed(ada.id)
    assert store.save_registration(ada.id, {"full_name": "Ada"}) == {"full_name": "Ada"}
    assert store.save_registration(ada.id, {"reason": "cleaning", "full_name": "Ada Byron"}) == {
        "full_name": "Ada Byron",
        "reason": "cleaning",
    }
    again = store.contact("console", "+1")
    assert again.disclosed and again.registration == {"full_name": "Ada Byron", "reason": "cleaning"}


def test_a_message_the_channel_repeats_is_logged_once(store):
    ada, bo = store.contact("console", "+1"), store.contact("console", "+2")
    assert store.log(ada.id, "in", "hi", "id-1") is True
    assert store.log(ada.id, "in", "hi", "id-1") is False
    assert store.log(bo.id, "in", "hi", "id-1") is True, "ids are the channel's, per person"
    assert store.log(ada.id, "out", "hello") and store.log(ada.id, "team", "Nell here")
    assert [(m["direction"], m["text"]) for m in store.messages(ada.id)] == [("in", "hi"), ("out", "hello"), ("team", "Nell here")]
    assert [m["text"] for m in store.messages(ada.id, since_id=store.messages(ada.id)[0]["id"])] == ["hello", "Nell here"]
    assert store.last_message(ada.id) == store.messages(ada.id)[-1]["id"] and store.last_message(99) == 0


def test_a_conversation_is_a_transcript_that_only_grows(store, clock):
    ada = store.contact("console", "+1")
    assert store.conversation(ada.id) is None and store.last_closed(ada.id) is None
    first = store.start_conversation(ada.id, "prefix-a")
    store.append(first.id, {"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello, how are you?"})
    clock.advance(minutes=5)
    store.append(first.id, {"role": "user", "content": "bye"})
    current = store.conversation(ada.id)
    assert (current.id, current.prefix, current.size, current.subject, current.outcome) == (first.id, "prefix-a", 3, None, None)
    assert (current.last_at - current.started_at).total_seconds() == 300
    assert [m["content"] for m in store.transcript(first.id)] == ["hi", "hello, how are you?", "bye"]
    store.mark(first.id, "information", "answered")
    store.mark(first.id, None, "quiet")
    assert (store.conversation(ada.id).subject, store.conversation(ada.id).outcome) == ("information", "quiet"), (
        "a turn with no subject keeps the last one"
    )

    second = store.start_conversation(ada.id, "prefix-b")
    assert store.conversation(ada.id).id == second.id and second.size == 0
    assert store.last_closed(ada.id).id == first.id
    assert store.transcript(second.id) == []


def test_one_open_handoff_per_person(store):
    ada = store.contact("console", "+1")
    store.log(ada.id, "in", "how much?")
    first = store.open_handoff(ada.id, "prices", "subject: prices")
    again = store.open_handoff(ada.id, "emergency", "another reason", urgent=True)
    assert again.id == first.id and (again.subject, again.reason, again.urgent) == ("prices", "subject: prices", False)
    assert first.after_message == store.last_message(ada.id)
    assert store.handoff(ada.id).id == first.id and store.handoff(99) is None
    assert store.release(ada.id).id == first.id
    assert store.handoff(ada.id) is None and store.release(ada.id) is None
    assert store.open_handoff(ada.id, "emergency", "bleeding", urgent=True).urgent is True


def test_drafts_wait_until_the_team_decides(store):
    ada, bo = store.contact("console", "+1"), store.contact("console", "+2")
    one = store.add_draft(ada.id, "information", "We open at 8:00.")
    two = store.add_draft(bo.id, None, "Hello!")
    assert (one.status, one.sent_text) == ("pending", None)
    assert [d.id for d in store.pending_drafts()] == [one.id, two.id] and [d.id for d in store.pending_drafts(bo.id)] == [two.id]
    edited = store.resolve_draft(one.id, "edited", "We open at 8:30 this week.")
    assert (edited.status, edited.sent_text, edited.text) == ("edited", "We open at 8:30 this week.", "We open at 8:00.")
    assert [d.id for d in store.pending_drafts()] == [two.id]
    with pytest.raises(LookupError, match="no draft 9"):
        store.draft(9)


def test_a_note_is_told_once(store):
    ada = store.contact("console", "+1")
    store.add_note(ada.id, "first")
    store.add_note(ada.id, "second")
    store.add_note(ada.id, "third", "what they wrote")
    assert store.take_notes(ada.id) == (["first", "second", "third"], ["what they wrote"])
    assert store.take_notes(ada.id) == ([], [])


def test_a_text_that_waits_for_a_person_is_read_only_while_it_waits(store):
    ada = store.contact("console", "+1")
    first, second = store.hold(ada.id, "We open at 8."), store.hold(ada.id, "And close at 18.")
    assert (store.held(first), store.held(second)) == ("We open at 8.", "And close at 18.")
    assert store.unhold(second) and store.held(second) is None, "the team's to pass on"
    assert store.take_held(ada.id) == ["We open at 8."] and store.held(first) is None, "it went"
    assert store.held(99) is None


def test_turns_are_the_record_metrics_are_computed_from(store):
    ada = store.contact("console", "+1")
    conversation = store.start_conversation(ada.id, "p")
    turn = dict(contact_id=ada.id, conversation_id=conversation.id, subject="information", outcome="answered", model="m", model_calls=2)
    store.record_turn(**turn, input_tokens=10, output_tokens=5, cost_usd=0.01, seconds=1.5, tools=["route"], held=["unsourced: $95"])
    store.record_turn(**{**turn, "outcome": "quiet", "subject": None})
    first, second = store.turns()
    assert (first["tools"], first["held"], first["cost_usd"], first["seconds"]) == (["route"], ["unsourced: $95"], 0.01, 1.5)
    assert (second["tools"], second["held"], second["subject"], second["input_tokens"]) == ([], [], None, 0)
    assert len(store.turns(ada.id)) == 2 and store.turns(99) == []


def test_what_was_stored_is_there_after_reopening(tmp_path, clock):
    path = tmp_path / "data" / "desk.db"
    with Store(path, clock) as store:
        ada = store.contact("console", "+1", "Ada")
        conversation = store.start_conversation(ada.id, "p")
        store.append(conversation.id, {"role": "user", "content": [{"type": "text", "text": "hi"}]})
        store.open_handoff(ada.id, None, "why")
    with Store(path, clock) as store:
        ada = store.contact("console", "+1")
        assert ada.name == "Ada" and store.handoff(ada.id).reason == "why"
        assert store.transcript(store.conversation(ada.id).id) == [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]


def test_when_a_person_last_wrote(store, clock):
    ada = store.contact("whatsapp", "+1")
    assert store.last_from(ada.id) is None
    store.log(ada.id, "in", "hi")
    wrote = clock.now
    clock.advance(hours=3)
    store.log(ada.id, "out", "hello!")
    store.log(ada.id, "team", "a person here")
    assert store.last_from(ada.id) == wrote, "what the desk and the team sent does not count"


def test_a_forgotten_persons_number_is_never_given_to_someone_else(store):
    store.contact("whatsapp", "+1", "Ada")
    bo = store.contact("whatsapp", "+2", "Bo")
    draft = store.add_draft(bo.id, "information", "hi Bo")
    store.forget(bo.id)
    cy = store.contact("whatsapp", "+3", "Cy")
    assert cy.id == 3, "the team may still have a notice that says #2"
    assert store.add_draft(cy.id, "information", "hi Cy").id == draft.id + 1
    with pytest.raises(LookupError, match="no contact 2"):
        store.contact_by_id(2)
    store.contact("whatsapp", "+1")
    assert store.contact("whatsapp", "+4").id == 4, "writing again uses up no number"


def test_a_forgotten_persons_notices_leave_their_numbers_unused_too(store):
    bo = store.contact("whatsapp", "+2", "Bo")
    number, _ = store.add_notice(bo.id, "alert", "", None, "a note about Bo", False, None, ())
    store.forget(bo.id)
    again, _ = store.add_notice(None, "alert", "", None, "a note about the desk", False, None, ())
    assert again == number + 1, "what the team was told under the old number is not what the new one is about"


def test_a_new_file_is_made_with_the_numbers_never_reused_and_needs_no_rebuilding():
    """The rebuilding at the start is for a file an earlier version made: the schema itself makes these tables so."""
    import sqlite3

    from ai_frontdesk.store.base import NEVER_REUSED, SCHEMA

    db = sqlite3.connect(":memory:")
    try:
        db.executescript(SCHEMA)
        made = {table: db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0] for table in NEVER_REUSED}
    finally:
        db.close()
    assert {"contacts", "drafts", "notices", "held"} <= set(made), "what is named by its number outside its row"
    assert all("AUTOINCREMENT" in sql for sql in made.values()), made


def test_a_file_from_before_gets_numbers_that_are_never_reused(tmp_path, clock):
    import sqlite3

    from ai_frontdesk.store.base import NEVER_REUSED

    path = tmp_path / "old.db"
    with Store(path, clock) as store:
        store.contact("whatsapp", "+1", "Ada")
        store.contact("whatsapp", "+2", "Bo")
    db = sqlite3.connect(path)  # as an earlier version made it: ids SQLite may reuse
    for table in NEVER_REUSED:
        old = db.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0].replace(" AUTOINCREMENT", "")
        db.executescript(
            "PRAGMA foreign_keys=OFF; BEGIN;"
            f"{old.replace(f'CREATE TABLE {table}', f'CREATE TABLE {table}_old')};"
            f"INSERT INTO {table}_old SELECT * FROM {table}; DROP TABLE {table}; ALTER TABLE {table}_old RENAME TO {table}; COMMIT;"
        )
    db.close()
    with Store(path, clock) as store:
        for table in NEVER_REUSED:
            assert "AUTOINCREMENT" in store._one("SELECT sql FROM sqlite_master WHERE name = ?", table)["sql"], table
        assert store.contact("whatsapp", "+2").name == "Bo", "the rows are kept"
        store.forget(2)
        assert store.contact("whatsapp", "+3").id == 3
