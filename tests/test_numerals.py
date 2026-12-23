"""A number written by someone outside the desk is read as one only when it is one: on the command line and
in the agenda here, and in a request's headers and a line of the team's in their own tests."""

from __future__ import annotations

import io
import shutil

import pytest

from ai_frontdesk import AgendaError
from ai_frontdesk.agenda import Person
from ai_frontdesk.agenda_server import Server
from ai_frontdesk.cli import main
from ai_frontdesk.numerals import past, whole

from conftest import CLINIC

# what `str.isdigit` takes for a digit and `int` does not, a number no store keeps, and one `int` gives up on
NO_NUMBERS = ("\u00b2", "9" * 19, "9" * 5000)


def test_a_text_is_a_number_when_it_is_digits_and_no_more_of_them_than_the_store_keeps():
    for text, number in (("0", 0), ("12", 12), ("007", 7), ("9" * 18, 10**18 - 1), ("\u0661\u0662", 12)):
        assert whole(text) == number
    for text in ("", " ", "twelve", "-1", "+1", "1.5", "1e3", "1_000", " 12", "12\n", "0x1f", "\u2460", "\u00bd", *NO_NUMBERS):
        assert whole(text) is None, text[:20]
    assert [past(text) for text in NO_NUMBERS] == [False, True, True] and not past("9" * 18) and not past("") and not past("1" * 30 + "a")


def test_a_person_named_on_the_command_line_by_no_number_is_a_slip_and_not_a_traceback(tmp_path, capsys):
    folder = tmp_path / "clinic"
    shutil.copytree(CLINIC, folder, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    for written in NO_NUMBERS:
        # digits alone are a number, and one past any the store counts to is nobody's; the rest is no number
        status, said = (
            (1, f"the store has no #{written}")
            if past(written)
            else (2, f"a person is named by their number at the desk, 5 for #5, not {written!r}")
        )
        assert main(["export", written, "--config", str(folder)]) == status
        assert said in capsys.readouterr().err
        assert main(["forget", f"#{written}", "--yes", "--config", str(folder)]) == status
    assert not (folder / ".frontdesk").exists(), "and no store was opened to say so"
    capsys.readouterr()
    assert main(["export", "9" * 18, "--config", str(folder)]) == 1, "the largest number there is, is one: nobody's"
    assert "there is no store at" in capsys.readouterr().err, "read as a number, it went on to look for the store"


def test_an_appointment_named_by_no_number_is_one_the_person_does_not_have(agenda):
    """Not a fault of the agenda's: the tool answers that there is no such appointment, as for any other."""
    ada = Person("console", "+1", "Ada Byron")
    booked = agenda.book(ada, "First visit", "2026-03-03", "08:00", "Dr. Mara Quinn")
    server = Server(agenda, out=io.BytesIO())
    for written in NO_NUMBERS:
        with pytest.raises(AgendaError, match="this person has no appointment A"):
            agenda.confirm(ada, f"A{written}")
        call = {"name": "cancel_appointment", "arguments": {"person": {"channel": "console", "address": "+1"}, "appointment": written}}
        answer = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call})
        assert answer["result"] == {"content": [{"type": "text", "text": f"this person has no appointment {written}"}], "isError": True}
    assert agenda.appointments(ada) == [booked]
    assert agenda.cancel(ada, " a001 ").status == "cancelled", "and its number, however it is written, is still its number"
