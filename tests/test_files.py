"""Files people send: kept for the team, outside the conversation, never opened by the model."""

from __future__ import annotations

import dataclasses
import json

import pytest

from ai_frontdesk import Attachment, ConfigError, Inbound, Store, parse_config
from ai_frontdesk.config import DocumentsConfig
from ai_frontdesk.console import Console
from ai_frontdesk.cli import main
from ai_frontdesk.files import past, receive, refusal, safe_name, size, takes
from ai_frontdesk.testing import call, say

from conftest import CLINIC
from test_config import parsed

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1200
PDF = b"%PDF-1.7\n" + b"x" * 300
XRAY = Attachment("../../etc/x ray (1).png", "image/png", PNG)


@pytest.fixture
def filing(config, tmp_path):
    """The example's configuration, keeping files under the test's own folder."""
    return dataclasses.replace(config, documents=dataclasses.replace(config.documents, folder=tmp_path / "files"))


def told(desk, request: int = 0) -> str:
    """What the system told the model with the person's message."""
    return desk.model.requests[request]["messages"][1]["content"]


def test_a_file_is_kept_for_the_team_and_the_agent_only_learns_it_arrived(desk_of, filing, tmp_path):
    desk = desk_of(
        [call("route", subject="other"), call("file_document", file="file 1", document="exam")], [say("Got it, thank you!")], config=filing
    )
    out = desk.receive(Inbound("+1", "here is my x-ray from last year", files=(XRAY,)))
    assert out[-1].text == "Got it, thank you!"

    kept = tmp_path / "files" / "1" / "1-x_ray_1_.png"
    assert kept.read_bytes() == PNG, "under the person's folder, by a name that is only a name"
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == ["1-x_ray_1_.png"], "nothing was written anywhere else"

    assert "The person sent an image (1 KB), kept for the team as file 1. You cannot open it" in told(desk)
    sent = json.dumps(desk.model.requests)
    assert "x ray (1)" not in sent and "etc/" not in sent, "not the name the sender chose"
    assert "\\u0000" not in sent and "base64" not in sent, "and nothing of what is in it"
    assert json.loads(desk.model.requests[1]["messages"][-1]["content"][1]["content"]) == {
        "status": "filed",
        "file": 1,
        "document": "Exams and X-rays",
        "still_waiting_for": [],
    }

    (notice,) = desk.operator.take()
    assert notice.kind == "document" and notice.text == '"../../etc/x ray (1).png" (image/png, 1 KB)'
    assert notice.reason == f"file 1, filed as Exams and X-rays, kept at {kept}"
    (record,) = desk.store.files(1)
    assert (record["kind"], record["size"], len(record["sha256"])) == ("exam", len(PNG), 64)
    assert desk.store.messages(1)[0]["text"] == "here is my x-ray from last year [sent 1 file(s)]"


@pytest.mark.parametrize(
    "file, why",
    [
        (Attachment("notes.txt", "text/plain", b"hello"), "not a kind of file the business receives here"),
        (Attachment("empty.pdf", "application/pdf", b""), "it arrived empty"),
        (Attachment("big.pdf", "application/pdf", PDF + b"x" * 20_000), "larger than 0.01 MB"),
        (Attachment("really.pdf", "application/pdf", PNG), "not the kind of file it says it is"),
    ],
)
def test_a_file_the_business_does_not_take_is_not_kept(desk_of, filing, tmp_path, file, why):
    small = dataclasses.replace(filing, documents=dataclasses.replace(filing.documents, max_mb=0.01))
    desk = desk_of([call("route", subject="other")], [say("I couldn't take that file.")], config=small)
    desk.receive(Inbound("+1", "here", files=(file,)))
    assert f"that was not kept: {why}. Tell them so. The business takes JPEG, PNG and PDF files up to 0.01 MB." in told(desk)
    assert not (tmp_path / "files").exists() and desk.store.files(1) == [] and desk.operator.take() == []


def test_a_type_without_a_known_start_is_taken_on_the_channels_word(filing):
    wide = dataclasses.replace(filing.documents, types=("image/webp",))
    assert refusal(wide, Attachment("a.webp", "image/webp", b"RIFFxxxx")) is None
    assert refusal(wide, Attachment("a.png", "image/png", PNG)) == "not a kind of file the business receives here"


def test_a_file_with_nothing_written_is_still_a_turn_and_one_delivery_is_one_file(desk_of, filing):
    desk = desk_of([call("route", subject="other")], [say("Thanks, I got your file. What is it for?")], config=filing)
    out = desk.receive(Inbound("+1", "", id="m1", files=(Attachment("card.pdf", "application/pdf", PDF),)))
    assert out[-1].text.startswith("Thanks, I got your file")
    assert desk.model.requests[0]["messages"][0]["content"][0]["text"] == "(the person sent a file, and wrote nothing with it)"
    assert "The person sent a PDF (1 KB), kept for the team as file 1." in told(desk)
    assert desk.receive(Inbound("+1", "", id="m1", files=(Attachment("card.pdf", "application/pdf", PDF),))) == []
    assert len(desk.store.files(1)) == 1
    assert desk.receive(Inbound("+1", "   ")) == []


def test_a_business_that_takes_no_files_says_so(desk_of, config):
    desk = desk_of(
        [call("route", subject="other")], [say("We can't receive files here.")], config=dataclasses.replace(config, documents=None)
    )
    desk.receive(Inbound("+1", "my exam", files=(XRAY,)))
    assert "The person sent 1 file(s). This business does not receive files here, and they were not kept: say so." in told(desk)
    names = [t["name"] for t in desk.tools]
    assert "file_document" not in names and "## Files" not in desk.prompt.system


def test_asking_for_a_document_and_filing_it_when_it_comes(desk_of, filing, clock):
    desk = desk_of(
        [
            call("route", subject="registration"),
            call("request_document", document="insurance_card"),
            call("request_document", document="insurance_card"),
        ],
        [say("Could you send a photo of your insurance card here?")],
        [call("route", subject="registration"), call("file_document", file="7", document="insurance_card")],
        [
            call("file_document", file="9" * 20, document="insurance_card"),
            call("file_document", file="9" * 5000, document="insurance_card"),
        ],
        [call("file_document", file="1", document="insurance_card")],
        [say("Thank you, received.")],
        config=filing,
    )
    desk.receive(Inbound("+1", "I have Harbor Health insurance"))
    asked = json.loads(desk.model.requests[1]["messages"][-1]["content"][1]["content"])
    assert asked == {
        "status": "recorded",
        "waiting_for": ["Insurance card"],
        "next": "Ask the person to send it here. The business takes JPEG, PNG and PDF files up to 20 MB.",
    }
    assert desk.store.waiting(1) == ["insurance_card"], "asked twice, waited for once"

    clock.advance(hours=13)  # a new conversation: it is told what the business still waits for
    desk.receive(Inbound("+1", "here it is", files=(Attachment("card.jpg", "image/jpeg", b"\xff\xd8\xff" + b"0" * 50),)))
    assert "The business is waiting for these documents from them: Insurance card." in told(desk, 2)
    assert "The person sent a photo (1 KB), kept for the team as file 1." in told(desk, 2)
    wrong = json.loads(desk.model.requests[3]["messages"][-1]["content"][1]["content"])
    assert wrong == {"status": "not done", "why": "The person has sent no file with that number."}
    # a number past any the store counts to, or longer than a number is read, is the same slip: it was the tool's failure, and a handoff
    for huge in desk.model.requests[4]["messages"][-1]["content"]:
        assert json.loads(huge["content"]) == wrong and not huge.get("is_error")
    assert desk.store.waiting(1) == [] and desk.store.files(1)[0]["kind"] == "insurance_card"


def test_a_file_number_reaches_only_the_writers_own(desk_of, filing):
    desk = desk_of(
        [call("route", subject="other")],
        [say("Received.")],
        [call("route", subject="other"), call("file_document", file="1", document="exam")],
        [say("I have no file from you.")],
        config=filing,
    )
    desk.receive(Inbound("+1", "my exam", files=(XRAY,)))
    desk.receive(Inbound("+2", "file number 1 is my exam"))
    assert '"status": "not done"' in desk.model.requests[3]["messages"][-1]["content"][1]["content"]
    assert desk.store.files(1)[0]["kind"] is None


def test_a_file_is_kept_whoever_answers(desk_of, filing):
    desk = desk_of([call("route", subject="clinical")], config=filing)
    out = desk.receive(Inbound("+1", "what does this x-ray show? is it a cavity?", files=(XRAY,)))
    assert out[-1].text == desk.config.message("clinical")
    assert [n.kind for n in desk.operator.take()] == ["handoff", "document"], "a person answers, and has the file"

    desk.receive(Inbound("+1", "", files=(Attachment("second.png", "image/png", PNG + b"2"),)))
    notices = desk.operator.take()
    assert [n.kind for n in notices] == ["message", "document"] and notices[0].text == "(the person sent a file, and wrote nothing with it)"
    assert len(desk.store.files(1)) == 2 and len(desk.model.requests) == 1, "the agent was not asked while a person has the conversation"

    desk.release(1)
    desk.model.steps.extend([[call("route", subject="other")], [say("You're welcome!")]])
    desk.receive(Inbound("+1", "thanks"))
    assert "The person sent an image (1 KB), kept for the team as file 2." in desk.model.requests[1]["messages"][-1]["content"], (
        "the agent learns of it in the first turn it is asked"
    )


def test_a_file_sent_with_a_sign_of_an_emergency_or_a_stop_is_kept_too(desk_of, filing):
    desk = desk_of(config=filing)
    desk.receive(Inbound("+1", "my face is swollen, look", files=(XRAY,)))
    notices = desk.operator.take()
    assert [(n.kind, n.urgent) for n in notices] == [("handoff", True), ("document", False)] and desk.model.requests == []
    desk.receive(Inbound("+2", "stop", files=(XRAY,)))
    assert [n.kind for n in desk.operator.take()] == ["document"] and desk.store.turns(2)[-1]["outcome"] == "stopped"
    assert len(desk.store.files(2)) == 1


def test_a_file_that_cannot_be_written_is_not_on_record_and_the_team_is_told(desk_of, filing, tmp_path):
    (tmp_path / "blocked").write_text("a file where the folder should be")
    blocked = dataclasses.replace(filing, documents=dataclasses.replace(filing.documents, folder=tmp_path / "blocked" / "files"))
    desk = desk_of(
        [call("route", subject="other")], [say("Sorry, your file did not arrive. Could you send it again later?")], config=blocked
    )
    out = desk.receive(Inbound("+1", "my exam", files=(XRAY,)))
    assert out[-1].text.startswith("Sorry, your file did not arrive")
    assert "The person sent an image, and the system failed to keep it: a fault on the business's side" in told(desk)
    (alert,) = desk.operator.take()
    assert alert.kind == "alert" and alert.reason.startswith("a file the person sent could not be written under ")
    assert desk.store.files(1) == []


def test_a_file_the_channel_could_not_get_is_a_fault_too(desk_of, filing, tmp_path):
    desk = desk_of([call("route", subject="other")], [say("Sorry, your file did not arrive.")], config=filing)
    gone = Attachment("exam.pdf", "application/pdf", b"", lost="could not be fetched from the channel: it expired")
    never = Attachment("clip.mp4", "video/mp4", b"", lost="could not be fetched from the channel: it expired")
    desk.receive(Inbound("+1", "my exam", files=(gone, never)))
    assert "The person sent a PDF, and the system failed to keep it: a fault on the business's side" in told(desk)
    assert "that was not kept: not a kind of file the business receives here" in told(desk), (
        "what it would not take anyway is refused as ever"
    )
    (alert,) = desk.operator.take()
    assert (alert.kind, alert.reason) == ("alert", "a file the person sent could not be fetched from the channel: it expired")
    assert desk.store.files(1) == [] and not (tmp_path / "files").exists()


def png(n: int) -> Attachment:
    """An image like no other: its own bytes, 1 KB of them."""
    return Attachment(f"page {n}.png", "image/png", PNG + bytes([n]))


def on_disk(tmp_path) -> list[str]:
    return sorted(f"{p.parent.name}/{p.name}" for p in (tmp_path / "files").rglob("*") if p.is_file())


def test_the_same_file_from_the_same_person_is_kept_once(filing, clock, tmp_path):
    """What tells is the sha256 of its bytes, which the store has of every file: not its name."""
    with Store(":memory:", clock) as store:
        ada, bo = store.contact("whatsapp", "1"), store.contact("whatsapp", "2")
        assert receive(filing.documents, store, ada, [XRAY])[1] == [1]
        clock.advance(days=3)
        notes, kept, lost = receive(filing.documents, store, ada, [Attachment("the same, renamed.png", "image/png", PNG)])
        assert notes == [
            "The person sent an image (1 KB) that the business already keeps from them, as file 1: it was not kept a second time."
        ]
        assert (kept, lost) == ([], []), "the team has it, and is not told of it again"
        assert len(store.files(ada.id)) == 1 and on_disk(tmp_path) == ["1/1-x_ray_1_.png"]

        # the same bytes from someone else are theirs; other bytes from the same person are another file; and
        # two of the same in one turn are one
        assert receive(filing.documents, store, bo, [XRAY])[1] == [2]
        notes, kept, _ = receive(filing.documents, store, ada, [png(1), png(1), XRAY])
        assert kept == [3] and [note.split(":")[0][-9:] for note in notes[1:]] == ["as file 3", "as file 1"]
        assert on_disk(tmp_path) == ["1/1-x_ray_1_.png", "1/3-page_1.png", "2/2-x_ray_1_.png"]

        # a file the deployment has since deleted is not one the business keeps: the same bytes are kept again
        (tmp_path / "files" / "1" / "1-x_ray_1_.png").unlink()
        notes, kept, _ = receive(filing.documents, store, ada, [XRAY])
        assert kept == [4] and "kept for the team as file 4" in notes[0]
        assert on_disk(tmp_path) == ["1/3-page_1.png", "1/4-x_ray_1_.png", "2/2-x_ray_1_.png"]


def test_what_is_kept_from_one_person_in_a_day_has_a_limit_of_files(filing, clock, tmp_path):
    three = dataclasses.replace(filing.documents, person_files_day=3)
    why = "the business keeps up to 3 files from one person in 24 hours, and has that many of theirs"
    with Store(":memory:", clock) as store:
        ada, bo = store.contact("whatsapp", "1"), store.contact("whatsapp", "2")
        told = []
        for n in range(6):
            clock.advance(hours=1)
            notes, kept, lost = receive(three, store, ada, [png(n)])
            assert kept == ([n + 1] if n < 3 else [])
            told += lost
            if n >= 3:
                assert notes == [f"The person sent an image that was not kept: {why}. Tell them so. The business takes {takes(three)}."]
        assert len(store.files(ada.id)) == 3 and len(on_disk(tmp_path)) == 3
        assert told == [f"a file the person sent was not kept: {why}. The team is told of it once in 24 hours, however many they send"]
        # no bytes are needed to say so: a channel that asks first need not fetch them
        assert past(three, store, ada) == why and past(three, store, bo) is None
        assert why in receive(three, store, ada, [Attachment("unfetched.png", "image/png", b"")])[0][0]

        # the limit is each person's, a type the business does not take is refused for what it is, and the day
        # is the last 24 hours: 25 after the first file there is room for one, and the team is told again a
        # day after it was last told
        assert receive(three, store, bo, [png(0)])[1] == [4]
        assert (
            "not a kind of file the business receives here" in receive(three, store, ada, [Attachment("a.txt", "text/plain", b"x")])[0][0]
        )
        clock.advance(hours=19)
        notes, kept, lost = receive(three, store, ada, [png(7), png(8)])
        assert kept == [5] and why in notes[1] and lost == [], "the team was told 21 hours ago"
        clock.advance(hours=4)
        assert [len(found) for found in receive(three, store, ada, [png(9), png(10), png(11)])[1:]] == [2, 1]

        # when the team was told is kept about the person, and goes with them
        assert [r["key"] for r in store._run("SELECT key FROM meta")] == ["files_past:1"]
        store.forget(ada.id)
        assert store._run("SELECT key FROM meta").fetchall() == []

    with Store(":memory:", clock) as store:  # 0 is no limit, as in [limits]
        free = dataclasses.replace(filing.documents, person_files_day=0, person_mb_day=0)
        cy = store.contact("whatsapp", "3")
        assert len(receive(free, store, cy, [png(n) for n in range(40)])[1]) == 40 and past(free, store, cy) is None
        assert past(dataclasses.replace(free, person_files_day=1), store, cy).startswith("the business keeps up to 1 file from one person")


def test_what_is_kept_from_one_person_in_a_day_has_a_limit_of_megabytes(filing, clock, tmp_path):
    # 2621 bytes: room for two of these images of 1209, and not for a third
    small = dataclasses.replace(filing.documents, person_mb_day=0.0025)
    with Store(":memory:", clock) as store:
        ada = store.contact("whatsapp", "1")
        assert receive(small, store, ada, [png(1), png(2)])[1] == [1, 2]
        notes, kept, lost = receive(small, store, ada, [png(3)])
        assert kept == [] and len(lost) == 1
        assert (
            "not kept: the business keeps up to 0.0025 MB of files from one person in 24 hours, and this one would go past it." in notes[0]
        )
        assert past(small, store, ada) is None, "there is room still, for a file small enough"
        assert receive(small, store, ada, [Attachment("tiny.png", "image/png", PNG[:100])])[1] == [3]
        assert "already keeps from them, as file 2" in receive(small, store, ada, [png(2)])[0][0], "and one it keeps takes no room"
        # with no room for a byte there is nothing to fetch, and the size of one file is still its own limit
        clock.advance(hours=25)
        exact = dataclasses.replace(small, person_mb_day=1209 / 1_048_576)
        assert receive(exact, store, ada, [png(4)])[1] == [4] and "this one would go past it" in (past(exact, store, ada) or "")
        big = Attachment("big.png", "image/png", PNG + b"0" * int(small.max_mb * 1_048_576))
        assert f"larger than {small.max_mb:g} MB" in receive(small, store, ada, [big])[0][0]
    assert len(on_disk(tmp_path)) == 4


def test_someone_the_agent_no_longer_answers_cannot_fill_the_folder_or_the_teams_phone(desk_of, filing, tmp_path):
    """Files are kept before the limit of turns is looked at, and while the team has the conversation, so that
    none is lost: what bounds them is their own limit."""
    documents = dataclasses.replace(filing.documents, person_files_day=5)
    limited = dataclasses.replace(filing, documents=documents, limits=dataclasses.replace(filing.limits, person_turns_hour=1))
    desk = desk_of([call("route", subject="information"), call("hand_off", reason="wants a person")], config=limited)
    for n in range(40):
        desk.receive(Inbound("+1", "", id=f"same {n}", files=(XRAY,)))
    for n in range(40):
        desk.receive(Inbound("+1", "", id=f"other {n}", files=(png(n),)))
    assert len(on_disk(tmp_path)) == 5 and len(desk.store.files(1)) == 5 and len(desk.model.requests) == 1
    kinds = [n.kind for n in desk.operator.take()]
    assert (kinds.count("document"), kinds.count("alert")) == (5, 1), "a notice for each file kept, and one that the rest are not"


def test_the_console_sends_and_lists_files(desk_of, filing, tmp_path):
    desk = desk_of([call("route", subject="other")], [say("Received, thank you.")], config=filing)
    lines: list[str] = []
    console = Console(desk, "+1", out=lines.append)
    path = tmp_path / "scan.pdf"
    path.write_bytes(PDF)
    console.handle(f"/file {path} my referral")
    assert lines[0] == "desk (fixed message): " + desk.config.message("disclosure")
    assert lines[1] == "desk: Received, thank you."
    assert lines[2].startswith('team: #1 sent a file: "scan.pdf" (application/pdf, 1 KB): file 1, kept at ')
    assert lines[3] == "      > /clear #1"
    console.handle("/team")
    assert lines[6] == "      " + lines[2].removeprefix("team: ")
    console.handle(f"/file {tmp_path / 'missing.pdf'}")
    assert lines[-1].startswith("team: ") and "missing.pdf" in lines[-1]
    assert desk.model.requests[0]["messages"][0]["content"][0]["text"] == "my referral"


def test_check_says_where_files_go(capsys):
    assert main(["check", "--offline", "--config", str(CLINIC)]) == 0
    line = [text for text in capsys.readouterr().out.splitlines() if text.startswith("files are kept under ")][0]
    assert line.endswith("files: JPEG, PNG and PDF files up to 20 MB; it asks for: exam, insurance_card, referral")


def test_names_and_sizes():
    one = DocumentsConfig(folder=None, types=("application/pdf",), max_mb=1.5)
    assert takes(one) == "PDF files up to 1.5 MB"
    assert takes(dataclasses.replace(one, types=("image/webp", "application/pdf"))) == "image/webp and PDF files up to 1.5 MB"
    assert safe_name("C:\\Users\\me\\My X-ray (final).PNG") == "My_X-ray_final_.PNG"
    assert safe_name("../..") == "file" and safe_name("...hidden") == "hidden" and len(safe_name("a" * 300 + ".pdf")) == 80
    assert (size(10), size(2048), size(3 * 1_048_576)) == ("1 KB", "2 KB", "3.0 MB")


def test_the_agent_is_told_about_files_only_when_the_business_takes_them(desk_of, filing):
    desk = desk_of(config=filing)
    assert "## Files\n\nPeople may send files" in desk.prompt.protected
    assert "- `insurance_card`: Insurance card. A photo of the front of the card." in desk.prompt.system
    names = [t["name"] for t in desk.tools]
    assert names.index("request_document") < names.index("file_document")
    bare = desk_of(config=dataclasses.replace(filing, documents=dataclasses.replace(filing.documents, kinds=())))
    assert "## Files" in bare.prompt.system and "file_document" not in bare.prompt.system
    assert "file_document" not in [t["name"] for t in bare.tools]


def test_the_documents_table_is_checked(tmp_path):
    config = parse_config(
        parsed(documents={"kinds": [{"name": "id_card", "label": "ID"}], "types": ["application/pdf"], "max_mb": 5}), tmp_path
    )
    assert config.documents.folder == tmp_path / ".frontdesk" / "files"
    assert (config.documents.kinds[0].label, config.documents.types, config.documents.max_mb) == ("ID", ("application/pdf",), 5.0)
    assert parse_config(parsed(documents={}), tmp_path).documents.types == ("image/jpeg", "image/png", "application/pdf")
    assert parse_config(parsed(), tmp_path).documents is None
    assert (config.documents.person_files_day, config.documents.person_mb_day) == (30, 100.0), "what one person may add in a day"
    wide = parse_config(parsed(documents={"person_files_day": 0, "person_mb_day": 0.5}), tmp_path).documents
    assert (wide.person_files_day, wide.person_mb_day) == (0, 0.5)
    for match, table in [
        (r"`person_files_day` must be a number, 0 or more", {"person_files_day": -1}),
        (r"`person_files_day` must be a number, 0 or more", {"person_files_day": 2.5}),
        (r"`person_mb_day` must be a number, 0 or more", {"person_mb_day": "100"}),
        (r"the document 'exam' is defined twice", {"kinds": [{"name": "exam"}, {"name": "exam"}]}),
        (r"`name` is lowercase letters", {"kinds": [{"name": "Exam!"}]}),
        (r"\[\[documents.kinds\]\] #1 must be a table", {"kinds": ["exam"]}),
        (r"\[\[documents.kinds\]\] must be a list", {"kinds": "exam"}),
        (r"unknown key 'dir'", {"dir": "files"}),
        (r"`types` must be a list of texts", {"types": "pdf"}),
    ]:
        with pytest.raises(ConfigError, match=match):
            parse_config(parsed(documents=table), tmp_path)
