from __future__ import annotations

import dataclasses
import io
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import ai_frontdesk
from ai_frontdesk import Frontdesk, Store
from ai_frontdesk.cli import main
from ai_frontdesk.agenda import McpAgenda
from ai_frontdesk.mcp import McpError, ToolResult
from ai_frontdesk.console import Console
from ai_frontdesk.testing import ScriptedModel, call, say

from conftest import CLINIC, lookup, with_mode

ANSWER = "We're open Monday to Friday, 8:00 to 18:00."


@pytest.fixture
def typed(desk_of, config):
    """A console over a scripted desk: `lines = typed(steps...)(line, line, ...)`."""

    def start(*steps, **options):
        lines: list[str] = []
        console = Console(desk_of(*steps, **options), address="+1", name="Ada", out=lines.append)

        def type_(*typed_lines: str) -> list[str]:
            del lines[:]
            for line in typed_lines:
                assert console.handle(line) is True
            return list(lines)

        type_.console = console
        return type_

    return start


def test_a_line_is_the_person_and_the_reply_is_shown(typed):
    type_ = typed(lookup(), [say(ANSWER)])
    shown = type_("", "what time do you open?")
    assert shown == [f"desk (fixed message): {type_.console.desk.config.message('disclosure')}", f"desk: {ANSWER}"]
    assert type_("/team") == ["team: Nothing is waiting."]


def test_the_teams_side_of_a_handoff(typed):
    type_ = typed([call("route", subject="prices")], lookup(), [say(ANSWER)])
    desk = type_.console.desk
    shown = type_("how much is an implant?")
    assert shown[1] == f"desk (fixed message): {desk.config.message('prices')}"
    assert shown[2:] == [
        "team: #1 Ada needs a person [prices]: subject: prices",
        "      They wrote: how much is an implant?",
        "      > /say #1 text | /back #1",
    ], "as the team reads it on a chat, with the commands as they are typed here"
    assert type_("hello?") == ["team: #1 Ada wrote: hello?", "      > /say #1 text | /back #1"]
    assert type_("/team")[0] == "team: #1 Ada, waiting since 2026-03-02 09:00"
    assert type_("/say Hi, Nell here.") == ["desk (a person): Hi, Nell here."], "the person typing, when no one is named"
    assert type_("/back", "/back #1") == [
        "team: The agent has #1 Ada's conversation again.",
        "team: No one had taken #1 Ada's conversation.",
    ]
    assert type_("and the hours?") == [f"desk: {ANSWER}"]


def test_an_urgent_handoff_says_so(typed):
    assert 'team: URGENT. #1 Ada needs a person [emergency]: the person wrote "bleeding"' in typed()("my gum is bleeding")


def test_the_teams_side_of_a_draft(typed, config):
    type_ = typed(
        lookup(),
        [say(ANSWER)],
        lookup(),
        [say(ANSWER)],
        lookup(),
        [say(ANSWER)],
        [say("Weekdays 8:00 to 18:00, Saturday 9:00 to 13:00.")],
        config=with_mode(config, "information", "draft"),
    )
    shown = type_("hours?")
    assert shown[-3:] == ["team: #1 Ada, draft 1 [information]:", f"      {ANSWER}", "      > /send 1 | /send 1 new text | /drop 1 reason"]
    assert type_("/team")[-3:] == [
        "      #1 Ada, draft 1 [information]:",
        f"      {ANSWER}",
        "      > /send 1 | /send 1 new text | /drop 1 reason",
    ]
    assert type_("/send 1") == ["team: Sent to #1 Ada.", f"desk: {ANSWER}"]
    type_("hours again?")
    assert type_("/send 2 We open at 8:00 sharp.") == ["team: Sent to #1 Ada.", "desk (a person): We open at 8:00 sharp."]
    type_("and again?")
    assert type_("/drop 3") == ["team: Not done: say why: the agent is told the reason and writes the reply again"]
    assert type_("/drop 3 Shorter, please.") == [
        "team: Draft 3 dropped. `keep 3` makes that reason guidance for its subject.",
        "team: #1 Ada, draft 4 [information]:",
        "      Weekdays 8:00 to 18:00, Saturday 9:00 to 13:00.",
        "      > /send 4 | /send 4 new text | /drop 4 reason",
    ]
    assert type_("/send 3") == ["team: Not done: draft 3 was already discarded"]
    assert type_("/keep 3", "/guide") == ["team: Guidance 1 for `information` (2026-03-02): Shorter, please."] * 2
    assert type_("/guide other Always greet by name.") == ["team: Guidance 2 for `other` (2026-03-02): Always greet by name."]
    assert type_("/withdraw 1", "/withdraw 1", "/withdraw 2", "/guide") == [
        "team: Guidance 1 withdrawn.",
        "team: No guidance 1 in force.",
        "team: Guidance 2 withdrawn.",
        "team: No guidance in force.",
    ]
    assert type_("/send 9") == ["team: Not done: no draft 9"]
    assert type_("/send x") == ["team: Not done: a draft goes by its number, and 'x' is not one"]
    huge = "9" * 20
    assert type_(f"/send {huge}", f"/who #{huge}") == ["team: Not done: that number is past any the desk has given"] * 2
    assert type_(f"/who {huge}") == [f"team: Nobody on record matches '{huge}'."]


def test_the_console_reads_the_teams_lines_as_the_teams_chat_does(typed, config):
    """One reader for the team's lines, with the business's words for them."""
    own = dataclasses.replace(
        config, team=dataclasses.replace(config.team, messages={"nothing_waiting": "All clear."}, commands={"line": "queue"})
    )
    type_ = typed(config=own)
    assert type_("/line", "/queue") == ["team: All clear."] * 2
    assert type_("/withdraw x") == ["team: Not done: a piece of guidance goes by its number, and 'x' is not one"]


def test_anything_else_with_a_slash_shows_the_commands(typed):
    shown = typed()("/what", "/say")
    assert len(shown) == 2 and all("/team" in text and "/quit" in text for text in shown)


def test_leaving(typed, desk_of):
    console = typed().console
    assert console.handle("/quit") is False and console.handle(" /q ") is False

    fed = iter(["/team", "/quit", "never read"])
    out: list[str] = []
    Console(desk_of(), out=out.append).run(read=lambda prompt: next(fed))
    assert out[0].startswith("Type as the person") and out[1] == "team: Nothing is waiting." and next(fed) == "never read"

    def closed(prompt):
        raise EOFError

    Console(desk_of(), out=out.append).run(read=closed)


def test_an_operator_that_is_not_the_recorder_gets_the_notices_itself(config, clock):
    class Pager:
        def __init__(self):
            self.pages = []

        def notify(self, notice):
            self.pages.append(notice)

    pager = Pager()
    out: list[str] = []
    with Frontdesk(config, ScriptedModel(), store=Store(":memory:", clock), operator=pager, clock=clock) as desk:
        Console(desk, out=out.append).handle("my gum is bleeding")
        desk.store.close()
    assert [n.kind for n in pager.pages] == ["handoff"] and not any(line.startswith("team:") for line in out)


# --- the command


def test_the_version(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0 and capsys.readouterr().out.strip() == f"ai-frontdesk {ai_frontdesk.__version__}"


def test_no_command_shows_the_help(capsys):
    assert main([]) == 0
    assert "chat" in capsys.readouterr().out


def test_the_help_says_what_a_rehearsal_keeps_and_what_check_does(capsys):
    """The help said of a rehearsal that "nothing is kept", when what its script books stays in the agenda, and
    of `--offline` only "do not open the agenda", when it leaves the documents unindexed too."""
    said = {}
    for command in ("chat", "serve", "check", None):
        with pytest.raises(SystemExit):
            main([command, "--help"] if command else ["--help"])
        said[command] = " ".join(capsys.readouterr().out.split())
    for command in ("chat", "serve"):
        assert "nothing is kept in the deployment's store; what it books in the agenda stays" in said[command]
    assert "a rehearsal of the channel, in which the desk starts no message" in said["serve"]
    assert "starts no message" not in said["chat"], "on the console a pass is a command typed, `/tick`, in a rehearsal too"
    assert "do not open the agenda or index the documents" in said["check"]
    assert "read the configuration, index the documents, open the agenda and check its answers" in said[None]


def test_check_prints_what_the_agent_is_told(capsys):
    assert main(["check", "--offline", "--config", str(CLINIC)]) == 0
    out = capsys.readouterr().out
    assert "Harbor Dental" in out and "You answer these:" in out
    assert "emergency: person, signals: bleeding" in out and "information: autonomous" in out


def test_a_configuration_problem_is_one_line_and_exit_2(tmp_path, capsys):
    (tmp_path / "frontdesk.toml").write_text('[business]\nname = "x"\n', encoding="utf-8")
    assert main(["check", "--config", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("ai-frontdesk: [business]: `kind` must be text") and captured.out == ""


def test_chat_runs_the_console_over_the_deployment(tmp_path, monkeypatch, capsys):
    clinic = tmp_path / "clinic"
    shutil.copytree(CLINIC, clinic, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    made = []

    def scripted(config):
        made.append(config)
        return ScriptedModel(
            [call("route", subject="information"), call("search_info", query="opening hours")], [say("We open at 8:00 on weekdays.")]
        )

    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", scripted)
    typed_lines = iter(["what time do you open?", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed_lines))
    assert main(["chat", "--config", str(clinic), "--as", "+1", "--name", "Ada"]) == 0
    out = capsys.readouterr().out
    assert "desk: We open at 8:00 on weekdays." in out
    assert made[0].name == "claude-opus-5-6"
    assert (clinic / ".frontdesk" / "frontdesk.db").is_file() and (clinic / ".recall").is_dir()


def test_chat_with_a_script_tries_the_desk_with_no_model(tmp_path, monkeypatch, capsys):
    """The example's script, typed as it says: the documents searched, the team called, nothing signed in to."""
    clinic = tmp_path / "clinic"
    shutil.copytree(CLINIC, clinic, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))

    def nobody(config):
        raise AssertionError("no model is opened")

    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", nobody)
    typed_lines = iter(["what time do you open on Saturday?", "how much is an implant?", "/back", "thanks!", "and again?", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed_lines))
    assert main(["chat", "--config", str(clinic), "--as", "+1", "--scripted", str(clinic / "scripted.py")]) == 0
    out = capsys.readouterr().out
    assert "desk: On Saturday we're open from 9:00 to 13:00, and Monday to Friday from 8:00 to 18:00." in out
    assert "team: #1 needs a person [prices]: subject: prices" in out and "desk: You're welcome! Write any time." in out
    assert "model: the script is over" in out, "one more line than the script holds is said, and the console goes on"
    (tmp_path / "none.py").write_text("x = 1\n", encoding="utf-8")
    assert main(["chat", "--config", str(clinic), "--scripted", str(tmp_path / "none.py")]) == 2
    assert "sets no `model`" in capsys.readouterr().err
    # `--scripted "$SCRIPT"` with the variable empty names no file: it is refused, and is not the deployment itself
    for empty in ("", " "):
        assert main(["chat", "--config", str(clinic), "--scripted", empty]) == 2
        assert capsys.readouterr().err == "ai-frontdesk: --scripted: no file was named: its value is empty\n"
    assert not (clinic / ".frontdesk" / "frontdesk.db").exists(), "the deployment's store was not opened"


@pytest.mark.parametrize(
    "script, said",
    [
        pytest.param("model = ScriptedModel()\n", "NameError: name 'ScriptedModel' is not defined", id="it forgot its import"),
        pytest.param(
            "import no_such_module_anywhere\n",
            "ModuleNotFoundError: No module named 'no_such_module_anywhere'",
            id="it imports what is not installed",
        ),
        pytest.param(
            "raise RuntimeError('no replies:\\n   the file they are in is empty')\n",
            "RuntimeError: no replies: the file they are in is empty",
            id="what it raises takes two lines",
        ),
        pytest.param("raise RuntimeError\n", "RuntimeError", id="what it raises says nothing"),
        pytest.param("import sys\nsys.exit('no replies yet')\n", "SystemExit: no replies yet", id="it ends the program"),
        pytest.param("raise KeyError('replies')\n", "KeyError: 'replies'", id="what it raises is a kind the command raises too"),
    ],
)
def test_a_script_that_raises_is_said_in_a_line_with_what_it_raised(tmp_path, capsys, script, said):
    """`--scripted` runs a file its user wrote. Leaving out the import of ScriptedModel is the first mistake made
    in one, and it ended in a traceback: only a file that was not there, or was not Python, had the line."""
    (tmp_path / "script.py").write_text(script, encoding="utf-8")
    for command in (["chat"], ["serve", "--port", "0"]):
        assert main([*command, "--config", str(CLINIC), "--scripted", str(tmp_path / "script.py")]) == 2
        assert capsys.readouterr().err == f"ai-frontdesk: --scripted: {said}\n"


def test_a_script_that_cannot_be_run_is_said_the_same_way(tmp_path, capsys):
    (tmp_path / "broken.py").write_text("model = [\n", encoding="utf-8")
    for wrong, said in (
        (tmp_path / "broken.py", "SyntaxError: "),
        (tmp_path / "nowhere.py", "FileNotFoundError: "),
        (tmp_path, "ImportError: can't find '__main__' module in "),
    ):
        assert main(["chat", "--config", str(CLINIC), "--scripted", str(wrong)]) == 2
        err = capsys.readouterr().err
        assert err.startswith(f"ai-frontdesk: --scripted: {said}") and wrong.name in err and err.count("\n") == 1


def test_a_rehearsal_with_a_script_keeps_nothing_in_the_deployment(tmp_path, monkeypatch, capsys, clock):
    """Tried with a script in the deployment's own folder, the desk left a person, their file and an urgent call
    in the store the team and the report read, and the next try began with the team holding the conversation."""
    clinic = tmp_path / "clinic"
    shutil.copytree(CLINIC, clinic, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    # the desk on the tests' clock: what two rehearsals show is compared whole, and it says since when someone
    # waits, to the minute. On the machine's clock the two differ whenever the minute turns between them
    opening = Frontdesk.open.__func__
    monkeypatch.setattr(Frontdesk, "open", classmethod(lambda cls, *args, **options: opening(cls, *args, clock=clock, **options)))
    (tmp_path / "x-ray.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 1200)
    lines = ["what time do you open on Saturday?", f"/file {tmp_path / 'x-ray.png'}", "my gum is bleeding", "/team", "/quit"]
    shown = []
    for _ in range(2):
        typed_lines = iter(lines)
        monkeypatch.setattr("builtins.input", lambda prompt="": next(typed_lines))
        assert main(["chat", "--config", str(clinic), "--scripted", str(clinic / "scripted.py")]) == 0
        shown.append(capsys.readouterr())
    assert shown[0].err.splitlines() == [
        "ai-frontdesk: a rehearsal: the store and the files people send are temporary ones, gone when it ends",
        "ai-frontdesk: the agenda is the deployment's own: what the script books, moves or cancels there stays",
    ]
    assert "team: #1 sent a file" in shown[0].out and "team: URGENT. #1, waiting since 2026-03-02 09:00" in shown[0].out
    kept = [re.search(r"\S*ai-frontdesk-\S+1-x-ray\.png", said.out)[0] for said in shown]
    assert kept[0] != kept[1] and not Path(kept[0]).parent.parent.parent.exists(), "kept apart, and gone with the rehearsal"
    assert shown[1].out.replace(kept[1], kept[0]) == shown[0].out, "the next rehearsal starts from nothing, as the first did"
    assert not (clinic / ".frontdesk" / "frontdesk.db").exists() and not (clinic / ".frontdesk" / "files").exists()
    # the same line with the deployment's model is the business's record
    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", lambda config: ScriptedModel())
    typed_lines = iter([f"/file {tmp_path / 'x-ray.png'} my gum is bleeding", "/quit"])
    assert main(["chat", "--config", str(clinic)]) == 0
    assert "a rehearsal" not in capsys.readouterr().err
    with Store(ai_frontdesk.load_config(clinic).store) as store:
        assert store.handoff(1).urgent and [Path(f["path"]).parent for f in store.files(1)] == [clinic / ".frontdesk" / "files" / "1"]


def piped(clinic, lines: bytes) -> subprocess.CompletedProcess:
    """`chat --scripted` as a process whose streams are in a code page, as on Windows, with `lines` piped in."""
    environment = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    command = [sys.executable, "-m", "ai_frontdesk", "chat", "--config", str(clinic), "--scripted", str(clinic / "scripted.py")]
    return subprocess.run(command, input=lines, capture_output=True, env=environment)


def test_chat_reads_the_lines_piped_to_it_as_utf8_whatever_the_code_page(tmp_path):
    """A rehearsal piped in on Windows was read in the code page: a signal with an accent did not fire, and
    the store kept other letters."""
    clinic = tmp_path / "clinic"
    shutil.copytree(CLINIC, clinic, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    toml = clinic / "frontdesk.toml"
    text = toml.read_text(encoding="utf-8")
    assert 'signals = ["bleeding"' in text
    toml.write_text(text.replace('signals = ["bleeding"', 'signals = ["inchaço", "bleeding"'), encoding="utf-8")  # pt-BR
    done = piped(clinic, "meu rosto está com inchaço\n/quit\n".encode())  # pt-BR
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    out = done.stdout.decode("utf-8").splitlines()
    assert 'team: URGENT. #1 needs a person [emergency]: the person wrote "inchaço"' in out  # pt-BR
    assert "      They wrote: meu rosto está com inchaço" in out, "and it is kept as it was written"  # pt-BR
    # the same line in a code page is not UTF-8: said in one line, and nothing of it reaches the desk
    done = piped(clinic, "meu rosto está com inchaço\n/quit\n".encode("cp1252"))  # pt-BR
    err = done.stderr.decode("utf-8")
    assert done.returncode == 2 and err.splitlines()[-1].startswith("ai-frontdesk: what was piped to chat is not UTF-8")
    assert "Traceback" not in err and "desk" not in done.stdout.decode("utf-8"), "no one was answered"
    # saved as UTF-8 by Notepad or PowerShell 5.1, the file starts with a mark that is not part of its first line
    plain, marked = (piped(clinic, mark + b"/team\n/quit\n") for mark in (b"", b"\xef\xbb\xbf"))
    assert "you> team: Nothing is waiting." in plain.stdout.decode("utf-8").splitlines()
    assert (marked.returncode, marked.stdout) == (0, plain.stdout), "a command on the first line is still one"
    # and what `>` writes there is UTF-16, mark and all: not UTF-8, said the same way
    done = piped(clinic, "/team\n/quit\n".encode("utf-16"))
    err = done.stderr.decode("utf-8")
    assert done.returncode == 2 and err.splitlines()[-1].startswith("ai-frontdesk: what was piped to chat is not UTF-8")
    assert "team:" not in done.stdout.decode("utf-8")


def test_chat_leaves_a_terminal_in_the_encoding_it_types_in(tmp_path, monkeypatch):
    clinic = tmp_path / "clinic"
    shutil.copytree(CLINIC, clinic, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))

    class Terminal(io.TextIOWrapper):
        def isatty(self) -> bool:
            return True

    typed_at = Terminal(io.BytesIO("/quit\n".encode("cp1252")), encoding="cp1252")
    monkeypatch.setattr("sys.stdin", typed_at)
    assert main(["chat", "--config", str(clinic), "--scripted", str(clinic / "scripted.py")]) == 0
    assert typed_at.encoding == "cp1252"


def test_check_shows_the_appointments_part_when_an_agenda_is_configured(capsys):
    assert main(["check", "--offline", "--config", str(CLINIC)]) == 0
    out = capsys.readouterr().out
    assert "## Appointments\n\nIn the `scheduling` subject" in out and "scheduling: autonomous" in out
    assert "## Messages the business starts" in out and "the desk starts: reminder (autonomous), with the message `reminder`" in out
    lines = out.splitlines()
    first = lines.index("someone the agent reads as upset: a person is called")
    assert lines[first : first + 5] == [
        "someone the agent reads as upset: a person is called",
        "the team is there: mon 08:00-18:00; tue 08:00-18:00; wed 08:00-18:00; thu 08:00-18:00; fri 08:00-18:00; sat 09:00-13:00 "
        "(outside them, someone handed over is also sent `away`)",
        "the team is told again when someone has waited 10 minutes for an urgent call, 60 minutes for any other call, "
        "30 minutes for a draft to read, counted in its hours",
        "the team books for someone who missed 2 appointments in 180 days",
        "the team moves or cancels an appointment less than 24 hours away",
    ]


def test_check_says_only_the_rules_a_deployment_has(tmp_path, capsys):
    (tmp_path / "frontdesk.toml").write_text(
        '[business]\nname = "Corner Studio"\nkind = "hair salon"\ntimezone = "Europe/Lisbon"\n'
        '[team]\nupset = "note"\ndraft_minutes = 15\n'
        '[subjects.information]\nabout = "Hours and address."\nmode = "autonomous"\n'
        '[messages]\ndisclosure = "The studio\'s assistant."\nhandoff = "I called the team."\ntrouble = "Something went wrong."\n',
        encoding="utf-8",
    )
    assert main(["check", "--config", str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "someone the agent reads as upset: the team is told, and the agent carries on",
        "the team is told again when someone has waited 15 minutes for a draft to read",
    ]


def test_chat_opens_the_configured_agenda(tmp_path, monkeypatch, capsys):
    clinic = tmp_path / "clinic"
    shutil.copytree(CLINIC, clinic, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    monkeypatch.setattr(
        "ai_frontdesk.model.AnthropicModel",
        lambda config: ScriptedModel(
            [call("route", subject="scheduling"), call("find_times", service="Follow-up", from_date="2099-01-01")],
            [say("Nothing that far ahead.")],
        ),
    )
    typed_lines = iter(["a follow-up in 2099?", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed_lines))
    assert main(["chat", "--config", str(clinic), "--as", "+1"]) == 0
    assert "desk: Nothing that far ahead." in capsys.readouterr().out
    assert (clinic / ".frontdesk" / "agenda.db").is_file(), "the reference agenda ran from the deployment's folder"


def test_an_agenda_that_does_not_start_is_one_line_and_exit_1(tmp_path, monkeypatch, capsys):
    clinic = tmp_path / "clinic"
    shutil.copytree(CLINIC, clinic, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    text = (clinic / "frontdesk.toml").read_text(encoding="utf-8")
    (clinic / "frontdesk.toml").write_text(
        text.replace('"ai_frontdesk.agenda_server", "agenda.toml"', '"ai_frontdesk.agenda_server"'), "utf-8"
    )
    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", lambda config: ScriptedModel())
    assert main(["chat", "--config", str(clinic)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("ai-frontdesk: the agenda: ") and len(err.strip().splitlines()) == 1


def test_the_agenda_server_command_serves_the_reference_agenda(monkeypatch):
    asked = []
    monkeypatch.setattr("ai_frontdesk.agenda_server.main", lambda argv: asked.append(argv) or 0)
    assert main(["agenda-server", "--config", "agenda.toml"]) == 0
    assert main(["agenda-server", "--config", "agenda.toml", "--database", "x.db"]) == 0
    assert asked == [["agenda.toml"], ["agenda.toml", "x.db"]]


def test_the_desk_starts_its_messages_on_tick(desk_of, agenda, clock):
    from ai_frontdesk.agenda import Person
    from ai_frontdesk.console import Console

    agenda.book(Person("console", "+9", "Bo Li"), "Check-up and cleaning", "2026-03-04", "10:00", "Dr. Theo Lund")
    mine = agenda.book(Person("console", "+1", "Ada Byron"), "Follow-up", "2026-03-04", "11:00", "Dr. Theo Lund")
    desk = desk_of([call("route", subject="prices")], agenda=agenda)
    lines: list[str] = []
    console = Console(desk, "+1", out=lines.append)

    def typed(line: str) -> list[str]:
        del lines[:]
        console.handle(line)
        return list(lines)

    assert typed("/tick") == ["team: nothing to send now"]
    clock.advance(hours=25, minutes=30)
    agenda.cancel(Person("console", "+1"), mine.id)
    shown = typed("/tick")
    assert shown[0].startswith("desk (fixed message) to +9: Hi Bo! This is Harbor Dental. You have a Check-up and cleaning")
    assert (
        shown[1]
        == "team: #1 Ada Byron, draft 1 [cancelled: appointment A002, Follow-up with Dr. Theo Lund on Wednesday, 2026-03-04, at 11:00]:"
    )
    assert (
        shown[2].startswith("      Hi Ada, this is Harbor Dental. We're sorry")
        and shown[3] == "      > /send 1 | /send 1 new text | /drop 1 reason"
    )
    assert typed("/team")[2:] == ["      " + shown[1].removeprefix("team: "), shown[2], shown[3]]
    assert typed("/send 1")[1].startswith("desk (fixed message): Hi Ada, this is Harbor Dental.")

    agenda.book(Person("console", "+1"), "Follow-up", "2026-03-06", "09:00", "Dr. Theo Lund")
    assert typed("how much is an implant?")[-2:] == [
        "      next appointment: Follow-up with Dr. Theo Lund on Friday, March 6, at 09:00 (booked)",
        "      > /say #1 text | /back #1",
    ]
    clock.advance(hours=21)
    shown = typed("/tick")
    assert (
        shown[0].startswith("team: #2 Bo Li, note: reminded and still not confirmed (reminder: appointment A001")
        and shown[1] == "      > /clear #2"
    )
    assert shown[2].startswith("team: LATE. #1 Ada Byron: ") and shown[2].endswith(" minutes waiting for a person; the limit is 60")


def test_who_the_person_is_in_the_console(typed):
    type_ = typed(lookup(), [say("We open at 8:00 on weekdays.")])
    type_("hours?")
    shown = type_("/who")
    assert shown[0].startswith("team: #1") and shown[0].endswith("(console +1)")
    assert shown[1] == "      wrote first on 2026-03-02, last on 2026-03-02; 1 conversation, the last about information (answered)"
    assert shown[-1] == "      a person was needed in 0 of 1 turn"
    assert type_("/who #1") == shown and type_("/who Ada") == ["team: #1 Ada"]


# --- check opens the agenda


@pytest.fixture
def copy(tmp_path):
    """A copy of the example, so that its agenda writes its database outside the repository."""
    folder = tmp_path / "clinic"
    shutil.copytree(CLINIC, folder, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    return folder


def test_check_opens_the_agenda_and_says_what_it_offers(copy, capsys):
    assert main(["check", "--config", str(copy)]) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("the agenda answers, with: book_appointment, cancel_appointment, confirm_appointment, find_slots, list_agenda")


class Offering:
    """An agenda that opened, offering what it is given."""

    def __init__(self, *tools):
        self.client = type("Client", (), {"tools": lambda client: [{"name": t} for t in tools]})()
        self.lists = "list_agenda" in tools
        self.closed = False

    def conformance(self, today):
        return []

    def close(self):
        self.closed = True


def test_check_warns_of_an_agenda_that_cannot_start_the_desks_messages(copy, capsys, monkeypatch):
    offered = Offering("list_services", "find_slots", "list_appointments", "book_appointment")
    monkeypatch.setattr("ai_frontdesk.agenda.open_agenda", lambda settings, root: offered)
    assert main(["check", "--config", str(copy)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        "warning: the agenda has no list_agenda, which [outreach] needs: the desk will start no message"
    )
    assert offered.closed


class Answering:
    """An MCP client of a server with all the contract's tools, whose answers are what it is given."""

    def __init__(self, **answers):
        self.answers = answers

    def tools(self):
        return [{"name": name} for name in (*McpAgenda.TOOLS, "list_agenda")]

    def call(self, name, arguments=None):
        return ToolResult(data=self.answers.get(name, {}), text="")

    def close(self):
        pass


def test_check_reads_a_little_of_the_agenda_and_says_what_is_not_the_contracts_shape(copy, capsys, monkeypatch):
    """A server of the right tools that answers in another shape would show only in a conversation, as a KeyError."""
    client = Answering(
        list_services={"services": [{"name": "Cut", "minutes": 30}]},
        find_slots={"slots": [{"date": "2026-03-03", "time": "9h"}]},
        list_agenda={
            "appointments": [
                {
                    "id": 7,
                    "date": "03/03/2026",
                    "time": "09:00",
                    "professional": "Mara",
                    "service": "Cut",
                    "minutes": "30",
                    "person": {"address": "1"},
                }
            ]
        },
    )
    monkeypatch.setattr("ai_frontdesk.agenda.open_agenda", lambda settings, root: McpAgenda(client))
    assert main(["check", "--config", str(copy)]) == 1
    said = [
        line.removeprefix("error: the agenda's answer is not the contract's (docs/AGENDA.md): ")
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("error:")
    ]
    assert said == [
        "find_slots: slots[0]: `time` is '9h', not HH:MM",
        "find_slots: slots[0] has no `professional`",
        "find_slots: slots[0] has no `minutes`",
        "list_agenda: appointments[0]: `date` is '03/03/2026', not YYYY-MM-DD",
        "list_agenda: appointments[0].person has no `channel`",
    ]
    client.answers = {"list_services": {"services": []}}
    assert main(["check", "--config", str(copy)]) == 1
    assert "list_services: no service, so nothing can be booked" in capsys.readouterr().out


def test_check_says_why_the_agenda_did_not_open_and_which_token_is_missing(copy, capsys, monkeypatch):
    toml = copy / "frontdesk.toml"
    text = toml.read_text(encoding="utf-8").replace(
        'command = ["{python}", "-m", "ai_frontdesk.agenda_server", "agenda.toml"]',
        'url = "https://agenda.example/mcp"\ntoken_env = "AGENDA_TOKEN"',
    )
    toml.write_text(text, encoding="utf-8")
    monkeypatch.delenv("AGENDA_TOKEN", raising=False)

    def refused(settings, root):
        raise McpError("the server answered 401 Unauthorized")

    monkeypatch.setattr("ai_frontdesk.agenda.open_agenda", refused)
    assert main(["check", "--config", str(copy)]) == 1
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "warning: [agenda] sends the token in AGENDA_TOKEN, which is not set: a server that wants one will refuse the desk",
        "error: the agenda did not open: the server answered 401 Unauthorized",
    ]


# --- check reads the documents


def test_check_counts_the_documents_and_offline_only_names_their_sources(copy, tmp_path, capsys):
    assert main(["check", "--offline", "--config", str(copy)]) == 0
    assert "the documents: recall.toml names clinic (not opened)" in capsys.readouterr().out.splitlines()
    assert not (copy / ".recall").exists(), "offline opens nothing"
    empty = shutil.copytree(copy, tmp_path / "empty")
    assert main(["check", "--config", str(copy)]) == 0
    said = [line for line in capsys.readouterr().out.splitlines() if line.startswith("the documents")]
    assert len(said) == 1 and re.fullmatch(r"the documents are indexed: 4 documents in \d+ passages, from clinic", said[0])
    for document in (empty / "knowledge").iterdir():
        document.unlink()
    assert main(["check", "--config", str(empty)]) == 0
    assert "warning: [knowledge] has no document: the agent has only what [business] about says" in capsys.readouterr().out.splitlines()
    (empty / "recall.toml").write_text('index = ".recall/index.db"\n', encoding="utf-8")
    assert main(["check", "--offline", "--config", str(empty)]) == 0
    assert "the documents: recall.toml names no source (not opened)" in capsys.readouterr().out.splitlines()


def test_check_says_what_is_wrong_with_the_documents_and_the_desk_does_not_open_in_a_traceback(copy, capsys):
    """A [knowledge] whose file was missing passed the check, and showed as ai-recall's traceback when the desk opened."""
    settings = (copy / "recall.toml").read_text(encoding="utf-8")
    (copy / "recall.toml").unlink()
    missing = f"[knowledge]: no config file at {copy / 'recall.toml'}"
    for offline in ([], ["--offline"]):
        assert main(["check", *offline, "--config", str(copy)]) == 1
        assert f"error: {missing}" in capsys.readouterr().out.splitlines()
    assert main(["chat", "--config", str(copy), "--scripted", str(copy / "scripted.py")]) == 2
    assert capsys.readouterr().err.splitlines()[-1] == f"ai-frontdesk: {missing}"
    # a key ai-recall does not take is said as ai-recall says it
    (copy / "recall.toml").write_text(settings.replace('path = "knowledge"', 'path = "knowledge"\nexlude = ["x"]'), encoding="utf-8")
    assert main(["check", "--offline", "--config", str(copy)]) == 1
    assert "error: [knowledge]: source 'clinic': unknown key 'exlude'; did you mean 'exclude'?" in capsys.readouterr().out.splitlines()
    # the configuration is right and the folder it names is not there: without its documents the desk would open, and answer nothing
    (copy / "recall.toml").write_text(settings, encoding="utf-8")
    shutil.rmtree(copy / "knowledge")
    gone = f"source 'clinic': {copy / 'knowledge'} is not a folder"
    assert main(["check", "--offline", "--config", str(copy)]) == 1
    assert f"error: the documents: {gone}" in capsys.readouterr().out.splitlines()
    assert main(["check", "--config", str(copy)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert f"error: the documents: clinic: {gone}" in out and out[-1].startswith("the agenda answers, with: "), "the agenda is still read"


SOURCE = '[[sources]]\nname = "clinic"\nkind = "folder"\npath = "knowledge"\n'


def errors(out: str) -> list[str]:
    return [line.removeprefix("error: ") for line in out.splitlines() if line.startswith("error: ")]


@pytest.mark.parametrize(
    "settings, offline, why",
    [
        # a table of another shape than ai-recall reads, which it has no words for
        pytest.param('sources = "knowledge"\n', 1, "reading recall.toml failed (ValueError: ", id="the sources are a text"),
        pytest.param("sources = 3\n", 1, "reading recall.toml failed (TypeError: ", id="the sources are a number"),
        # an index where none can be made: offline opens nothing, and so does not see it
        pytest.param(
            'index = "frontdesk.toml/index.db"\n' + SOURCE,
            0,
            "indexing the documents into {index} failed (OperationalError: unable to open database file)",
            id="the index is under a file",
        ),
    ],
)
def test_a_knowledge_ai_recall_fails_on_without_words_of_its_own_is_one_line_too(copy, capsys, settings, offline, why):
    """Only what ai-recall refuses in its own words was said in a line: a `sources` that is no list, or an index
    that does not open, still ended `check` and the desk's opening in a traceback."""
    (copy / "recall.toml").write_text(settings, encoding="utf-8")
    said = "[knowledge]: " + why.format(index=copy / "frontdesk.toml" / "index.db")
    assert main(["check", "--offline", "--config", str(copy)]) == offline
    assert [line.startswith(said) for line in errors(capsys.readouterr().out)] == [True] * offline
    assert main(["check", "--config", str(copy)]) == 1
    out = capsys.readouterr().out
    assert [line.startswith(said) for line in errors(out)] == [True]
    assert out.splitlines()[-1].startswith("the agenda answers, with: "), "the agenda is still read"
    assert main(["chat", "--config", str(copy), "--scripted", str(copy / "scripted.py")]) == 2
    assert capsys.readouterr().err.splitlines()[-1].startswith(f"ai-frontdesk: {said}")


def test_an_index_this_account_cannot_write_is_one_line_and_no_traceback(copy, capsys, monkeypatch):
    """`check` indexes the documents, as whoever runs it: run as root, it leaves the service's account an index it
    reads and cannot write, and the desk then did not open, in a traceback."""
    import ai_recall

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root writes a file whatever its mode says")
    assert main(["check", "--config", str(copy)]) == 0
    made = [path for path in (copy / ".recall").iterdir() if path.is_file()]
    for path in made:
        os.chmod(path, stat.S_IREAD)
    capsys.readouterr()
    said = f"[knowledge]: indexing the documents into {copy / '.recall' / 'index.db'} failed ("
    closed, close = [], ai_recall.Recall.close
    monkeypatch.setattr(ai_recall.Recall, "close", lambda index: closed.append(index) or close(index))
    try:
        assert main(["check", "--config", str(copy)]) == 1
        assert [line.startswith(said) for line in errors(capsys.readouterr().out)] == [True]
        assert main(["chat", "--config", str(copy), "--scripted", str(copy / "scripted.py")]) == 2
        assert capsys.readouterr().err.splitlines()[-1].startswith(f"ai-frontdesk: {said}")
        assert len(closed) == 2, "neither the check nor the desk that did not open left the index open"
    finally:
        # the whole folder, as OPERATING.md has it: on Linux SQLite made two files beside the index, read-only as it was
        for path in (copy / ".recall").iterdir():
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    # the index is this account's again: the same check passes
    assert main(["check", "--config", str(copy)]) == 0


def test_open_starts_what_the_configuration_names_and_close_stops_it(copy, caplog):
    import logging

    from ai_frontdesk import Inbound, load_config

    config = load_config(copy)
    closed = []
    with Frontdesk.open(config, ScriptedModel(lookup(), [say("We open at 8:00.")])) as desk:
        assert desk.toolbox.agenda is not None and "find_times" in [t["name"] for t in desk.tools]
        for part in desk._owned:
            part.close = noting(part, closed)
        desk.receive(Inbound("+1", "hours?"))
    assert closed == ["Reopening", "RecallKnowledge"] and desk._owned == []
    with caplog.at_level(logging.WARNING, logger="ai_frontdesk.agent"), Store(":memory:") as store:
        Frontdesk(config, ScriptedModel(), store=store).close()
    assert "has an [agenda] and none was given" in caplog.text


def test_a_desk_that_waits_for_its_agenda_opens_without_it_and_has_it_from_the_pass_after_it_answers(copy, monkeypatch, agenda):
    """The agenda is someone else's system: down when the desk starts, the desk still answers, and takes it up
    at a pass once it answers."""
    from ai_frontdesk import Inbound, load_config

    down = [True]

    def opening(settings, root):
        if down[0]:
            raise McpError("could not reach the server")
        return agenda

    monkeypatch.setattr("ai_frontdesk.agenda.open_agenda", opening)
    config = load_config(copy)
    with pytest.raises(McpError):
        Frontdesk.open(config, ScriptedModel())
    model = ScriptedModel(lookup(), [say("We open at 8:00.")], lookup(), [say("We open at 8:00.")])
    with Frontdesk.open(config, model, wait_for_agenda=True) as desk:
        assert desk.toolbox.agenda is None and "find_times" not in [t["name"] for t in desk.tools]
        assert desk.agenda_later.down == "could not reach the server"
        assert desk.receive(Inbound("+1", "hours?"))[-1].text == "We open at 8:00.", "answered without it"
        before = desk.prefix
        desk.tick()
        assert desk.toolbox.agenda is None, "still down"
        down[0] = False
        desk.tick()
        assert desk.toolbox.agenda is not None and "find_times" in [t["name"] for t in desk.tools] and desk.agenda_later is None
        assert "## Appointments" in desk.prompt.system and desk.prefix != before
        assert desk.operator.take()[-1].reason == "the agenda answers again: the agent has it from each person's next conversation"
        desk.receive(Inbound("+1", "and on Saturdays?"))
        assert len(desk.store.conversations(1)) == 2, "their next conversation is a new one, with the agenda"


def test_a_desk_that_waits_for_its_agenda_is_told_so_and_not_that_it_was_given_none(copy, monkeypatch, caplog):
    """The other warning is for whoever makes a desk and forgets the agenda its configuration names, and says
    how to open it: said of an agenda that was tried and did not answer, it would send them the wrong way."""
    import logging

    from ai_frontdesk import load_config

    def opening(settings, root):
        raise McpError("could not reach the server")

    monkeypatch.setattr("ai_frontdesk.agenda.open_agenda", opening)
    with caplog.at_level(logging.WARNING, logger="ai_frontdesk.agent"):
        with Frontdesk.open(load_config(copy), ScriptedModel(), wait_for_agenda=True) as desk:
            assert desk.agenda_later is not None
    assert "the agenda did not answer (could not reach the server): the desk starts without it" in caplog.text
    assert "none was given" not in caplog.text


def test_an_agenda_that_goes_away_is_opened_again_when_it_is_next_needed(agenda):
    from ai_frontdesk.agenda import Reopening

    class Flaky:
        """The reference agenda behind a server that stops once."""

        lists = True

        def __init__(self):
            self.closed = False
            self.fail = False

        def services(self):
            if self.fail:
                raise McpError("the server is gone")
            return agenda.services()

        def close(self):
            self.closed = True

    opened: list[Flaky] = []
    reopening = Reopening(lambda: opened.append(Flaky()) or opened[-1], pause=0)
    assert reopening.down == "it was not opened yet" and reopening.services() and len(opened) == 1
    opened[0].fail = True
    with pytest.raises(McpError, match="the server is gone"):
        reopening.services()
    assert opened[0].closed and reopening.down == "the server is gone"
    assert reopening.services() and len(opened) == 2 and reopening.down is None
    waiting = Reopening(lambda: (_ for _ in ()).throw(McpError("refused")), pause=60)
    with pytest.raises(McpError, match="refused"):
        waiting.services()
    with pytest.raises(McpError, match=r"the agenda is not answering \(refused\)"):
        waiting.services()  # not tried again so soon


def noting(part, closed: list):
    """`part.close`, noting the part's kind in `closed` first."""
    close = part.close

    def wrapped():
        closed.append(type(part).__name__)
        close()

    return wrapped


# --- the operating page, where it is a Windows machine


def test_the_backup_the_operating_page_gives_for_windows_copies_a_store_in_use(tmp_path):
    """No `sqlite3` program there: the page's line is Python's own, and it is run here as the page has it."""
    page = (Path(__file__).resolve().parent.parent / "docs" / "OPERATING.md").read_text(encoding="utf-8")
    line = next(line for line in page.split("## On Windows")[1].splitlines() if "python.exe -c " in line)
    code = line.split(' -c "', 1)[1].split('" ', 1)[0]
    copy = tmp_path / "backup" / "frontdesk.db"
    copy.parent.mkdir()
    with Store(tmp_path / "frontdesk.db") as store:
        store.contact("console", "+1", "Ada")
        assert (tmp_path / "frontdesk.db-wal").exists(), "what the desk wrote last is not in the file a plain copy would take"
        done = subprocess.run([sys.executable, "-c", code, str(tmp_path / "frontdesk.db"), str(copy)], capture_output=True, text=True)
        assert (done.returncode, done.stderr) == (0, "")
        store.contact("console", "+2", "Bo")  # the desk went on writing
    kept = sqlite3.connect(copy)
    try:
        assert kept.execute("SELECT name FROM contacts").fetchall() == [("Ada",)]
        assert kept.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        kept.close()
    again = subprocess.run([sys.executable, "-c", code, str(tmp_path / "frontdesk.db"), str(copy)], capture_output=True, text=True)
    assert again.returncode == 1 and "already exists" in again.stderr, "a copy is never written over: one file a day, as the page names it"
