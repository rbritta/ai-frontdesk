"""The publication guard (scripts/check_public.py): Portuguese only where it is marked as meant."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

GUARD = Path(__file__).resolve().parent.parent / "scripts" / "check_public.py"


@pytest.fixture(scope="module")
def guard():
    spec = importlib.util.spec_from_file_location("check_public", GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_portuguese_is_refused_where_nothing_says_it_is_meant(guard):
    assert guard.scan_text("a.py", 'TODAY = ("today", "hoje")')  # pt-BR
    assert guard.scan_text("a.md", "Confirma ter\u00e7a?")


def test_the_days_of_the_week_and_a_thank_you_are_portuguese_too(guard):
    assert guard.scan_text("a.py", 'DAYS = ("segunda", "sexta")')  # pt-BR
    assert guard.scan_text("a.py", 'store.log(1, "in", "Obrigada, at 9 horas")')  # pt-BR
    assert guard.scan_text("a.py", 'DAYS = ("segunda", "sexta")  # pt-BR') == []  # pt-BR


def test_a_line_marked_pt_br_may_have_it(guard):
    assert guard.scan_text("a.py", 'TODAY = ("today", "hoje")  # pt-BR') == []  # pt-BR
    assert guard.scan_text("a.js", "const today = ['today', 'hoje']; // pt-BR") == []  # pt-BR


def test_a_markdown_block_opened_as_pt_br_may_have_it_and_nothing_after_it(guard):
    text = '```toml pt-BR\nquem = "who"\n```\nquem\n'  # pt-BR
    assert [problem.split(":")[1] for problem in guard.scan_text("a.md", text)] == ["4"]
    assert guard.scan_text("a.py", text), "outside Markdown a fence means nothing"


def test_a_recorded_reply_may_be_in_portuguese_and_is_still_read_for_personal_data(guard):
    reply = '"text": "Pode sim, a gente abre no s\u00e1bado."'  # pt-BR
    assert guard.scan_file("evals/cassettes/claude-opus-5-5.json", reply) == []
    assert guard.scan_file("evals/suite.js", reply), "only the cassettes"
    assert guard.scan_file("evals/cassettes/nested/x.json", reply), "only the cassettes"
    address = "someone@" + "mail.co"
    assert guard.scan_file("evals/cassettes/claude-opus-5-5.json", f'"text": "write to {address}"')
    assert guard.scan_file("evals/cassettes/claude-opus-5-5.json", '"text": "ask at Zebedee Dental"', ["zebedee"])


def test_the_run_over_what_is_published_reads_a_cassette_as_recorded_replies(guard, tmp_path, monkeypatch, capsys):
    reply = '"text": "Pode sim, a gente abre no s\u00e1bado."'  # pt-BR
    published = ["evals/cassettes/claude-opus-5-5.json"]
    (tmp_path / "evals" / "cassettes").mkdir(parents=True)
    (tmp_path / published[0]).write_text(reply, encoding="utf-8")
    monkeypatch.setattr(guard, "ROOT", tmp_path)
    monkeypatch.setattr(guard, "published_files", lambda: published)
    monkeypatch.setattr(guard, "git", lambda *args: "")
    monkeypatch.setattr(guard, "private_words", lambda: [])
    assert guard.main(["--quiet"]) == 0 and capsys.readouterr().out == ""
    # the control: the same words in a file that is no recording stop the run
    published.append("evals/suite.js")
    (tmp_path / published[1]).write_text(reply, encoding="utf-8")
    assert guard.main(["--quiet"]) == 1 and "evals/suite.js:1" in capsys.readouterr().out


def test_a_marked_line_is_still_read_for_personal_data(guard):
    address = "someone@" + "mail.co"
    assert guard.scan_text("a.py", f'TO = "{address}"  # pt-BR')
