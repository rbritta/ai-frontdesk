"""What the store keeps about one person: all of it out with `export`, all of it gone with `forget`."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest

from ai_frontdesk import Attachment, Inbound, Store, load_config
from ai_frontdesk.cli import main
from ai_frontdesk.testing import call, say

from conftest import CLINIC, lookup, with_mode

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1200
ANSWER = "We're open Monday to Friday, 8:00 to 18:00."


@pytest.fixture
def deployment(tmp_path, desk_of, clock):
    """A copy of the example, its store on disk, where Ada sent a file, got a draft and was handed over, and Bo wrote once."""
    folder = tmp_path / "clinic"
    shutil.copytree(CLINIC, folder, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    config = with_mode(load_config(folder), "information", "draft")
    store = Store(config.store, clock)
    desk = desk_of(
        [call("route", subject="other"), call("file_document", file="file 1", document="exam")],
        [say("Got it, thank you!")],
        lookup(),
        [say(ANSWER)],
        [call("route", subject="other"), call("hand_off", reason="wants to talk to the dentist")],
        lookup(),
        [say(ANSWER)],
        config=config,
        store=store,
    )
    desk.receive(Inbound("+1", "my x-ray", name="Ada", files=(Attachment("x-ray.png", "image/png", PNG),)))
    desk.receive(Inbound("+1", "what time do you open?"))
    desk.receive(Inbound("+1", "can I talk to the dentist?"))
    desk.receive(Inbound("+2", "hours?", name="Bo"))
    store.close()
    return folder, config


def test_export_is_everything_about_one_person_and_nothing_about_another(deployment, capsys):
    folder, config = deployment
    assert main(["export", "#1", "--config", str(folder)]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["contact"]["name"] == "Ada" and found["contact"]["address"] == "+1"
    assert [m["text"] for m in found["messages"] if m["direction"] == "in"][:2] == ["my x-ray [sent 1 file(s)]", "what time do you open?"]
    assert [d["text"] for d in found["drafts"]] == [ANSWER]
    assert found["files"][0]["path"].endswith("1-x-ray.png") and found["handoffs"][0]["reason"] == "wants to talk to the dentist"
    assert found["conversations"][0]["transcript"][0]["role"] == "user", "what the model was sent, block for block"
    assert "Bo" not in json.dumps(found) and "hours?" not in json.dumps(found)
    assert main(["export", "9", "--config", str(folder)]) == 1 and "the store has no #9" in capsys.readouterr().err
    assert main(["export", "ada", "--config", str(folder)]) == 2
    # a number past any SQLite counts to is nobody's, said as any other is: it ended in an OverflowError
    huge, _ = "9" * 20, capsys.readouterr()
    for command in (["export", huge], ["forget", huge], ["forget", f"#{huge}", "--yes"], ["export", "9" * 5000]):
        assert main([*command, "--config", str(folder)]) == 1
        assert capsys.readouterr().err == f"ai-frontdesk: the store has no #{command[1].lstrip('#')}\n"
    assert main(["export", "2", "--config", str(folder)]) == 0 and '"name": "Bo"' in capsys.readouterr().out


def test_export_gives_what_a_started_message_was_filled_in_with_as_data(deployment, clock, capsys):
    """A message the desk would start waits as a draft with its template's fields: they come out as the rest
    does, as data, not as text to be parsed again."""
    folder, config = deployment
    fields = {"name": "Bo", "date": "March 4", "time": "10:00"}
    with Store(config.store, clock) as store:
        store.add_draft(
            2, None, "Hi Bo, see you on March 4 at 10:00.", origin="outreach", about="reminder", template="reminder", fields=fields
        )
    assert main(["export", "2", "--config", str(folder)]) == 0
    reply, started = json.loads(capsys.readouterr().out)["drafts"]
    assert (started["template"], started["fields"]) == ("reminder", fields)
    assert (reply["template"], reply["fields"]) == ("", {}), "and a reply the agent wrote has none"


def test_what_a_command_prints_is_utf8_wherever_it_goes(deployment, clock, tmp_path):
    """Written to a file on Windows, stdout takes the code page, which has no emoji."""
    folder, config = deployment
    store = Store(config.store, clock)
    store.log(store.contact("console", "+3", "\u0141ukasz \u017b\u00f3\u0142w").id, "in", "Thank you \U0001f60a")
    store.close()
    out = tmp_path / "out.json"
    environment = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    with out.open("wb") as file:
        done = subprocess.run(
            [sys.executable, "-m", "ai_frontdesk", "export", "3", "--config", str(folder)],
            stdout=file,
            stderr=subprocess.PIPE,
            env=environment,
        )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    found = json.loads(out.read_text(encoding="utf-8"))
    assert found["contact"]["name"] == "\u0141ukasz \u017b\u00f3\u0142w" and found["messages"][0]["text"] == "Thank you \U0001f60a"


def test_forget_says_what_would_go_and_deletes_only_with_yes(deployment, capsys, clock):
    folder, config = deployment
    kept = config.documents.folder / "1" / "1-x-ray.png"
    assert kept.exists()
    assert main(["forget", "#1", "--config", str(folder)]) == 1
    said = capsys.readouterr().out
    assert said.startswith("would delete #1 Ada: ") and "1 files" in said and "nothing was deleted" in said
    assert kept.exists()
    assert main(["forget", "#1", "--yes", "--config", str(folder)]) == 0
    said = capsys.readouterr().out
    assert said.startswith("forgot #1 Ada: ") and "1 contacts" in said
    assert "the agenda keeps its own record of them" in said
    assert not kept.exists() and not kept.parent.exists(), "the file and the person's folder"
    with Store(config.store, clock) as store:
        tables = ("contacts", "messages", "drafts", "handoffs", "notices", "notes", "turns", "conversations", "files", "transcript")
        left = json.dumps([[dict(r) for r in store._run(f"SELECT * FROM {table}")] for table in tables])
        assert "Ada" not in left and "x-ray" not in left and "dentist" not in left
        assert store.contact_by_id(2).name == "Bo" and len(store.messages(2)) == 2, "Bo is untouched"
        assert store._one("SELECT COUNT(*) AS n FROM transcript")["n"] > 0
    assert main(["forget", "#1", "--yes", "--config", str(folder)]) == 1


def test_a_person_is_named_on_the_command_line_as_a_shell_lets_them_be(deployment, capsys):
    """`forget #5` is `forget` to a shell: the # starts a comment. The help and the error say to write 5."""
    folder, _ = deployment
    with pytest.raises(SystemExit):
        main(["forget", "--help"])
    assert "5 for #5 (a shell reads #5 as a comment)" in " ".join(capsys.readouterr().out.split())
    assert main(["export", "Ada", "--config", str(folder)]) == 2
    assert "a person is named by their number at the desk, 5 for #5, not 'Ada'" in capsys.readouterr().err
    assert main(["export", "1", "--config", str(folder)]) == 0


def test_forget_is_all_or_nothing(deployment, clock, monkeypatch):
    _, config = deployment
    with Store(config.store, clock) as store:
        before = store.everything_about(1)
        run = store._run

        def failing(sql, *args):
            if sql.startswith("DELETE FROM contacts"):
                raise RuntimeError("the disk is full")
            return run(sql, *args)

        monkeypatch.setattr(store, "_run", failing)
        with pytest.raises(RuntimeError):
            store.forget(1)
        monkeypatch.setattr(store, "_run", run)
        assert store.everything_about(1) == before
