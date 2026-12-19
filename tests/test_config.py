from __future__ import annotations

import copy
import tomllib

import pytest

from ai_frontdesk import ConfigError, load_config, parse_config
from ai_frontdesk.config import find_config

from conftest import CLINIC

MINIMAL = """
[business]
name = "Corner Studio"
kind = "hair salon"
timezone = "Europe/Lisbon"

[subjects.information]
about = "Hours and address."
mode = "autonomous"

[messages]
disclosure = "You are talking to the studio's assistant."
handoff = "I called someone from the team."
trouble = "Something went wrong here; the team will answer."
"""


def parsed(text: str = MINIMAL, **changes):
    data = tomllib.loads(text)
    for path, value in changes.items():
        table = data
        *parents, key = path.split("__")
        for parent in parents:
            table = table.setdefault(parent, {})
        if value is None:
            table.pop(key, None)
        else:
            table[key] = value
    return data


def refuses(match: str, **changes):
    with pytest.raises(ConfigError, match=match):
        parse_config(parsed(**changes), ".")


def test_the_example_clinic_loads():
    config = load_config(CLINIC)
    assert config.business.name == "Harbor Dental" and config.business.zone.key == "America/New_York"
    assert [s.name for s in config.subjects.values() if s.mode == "person"] == [
        "emergency",
        "clinical",
        "prices",
        "billing",
        "complaint",
    ]
    assert config.subjects["emergency"].urgent and "bleeding" in config.subjects["emergency"].signals
    assert [(f.name, f.kind, f.required) for f in config.registration][:3] == [
        ("full_name", "text", True),
        ("birth_date", "date", True),
        ("email", "email", False),
    ]
    assert config.knowledge == CLINIC / "recall.toml" and config.store == CLINIC / ".frontdesk" / "frontdesk.db"
    assert config.message("disclosure")
    assert (
        config.agenda.command == ("{python}", "-m", "ai_frontdesk.agenda_server", "agenda.toml") and config.agenda.subject == "scheduling"
    )


def test_the_least_a_deployment_must_say(tmp_path):
    config = parse_config(parsed(), tmp_path)
    assert config.model.name == "claude-opus-5-5" and config.model.effort == "medium" and config.model.fallbacks is True
    assert (config.limits.rounds, config.limits.session_idle_hours, config.limits.session_messages) == (6, 12.0, 80)
    assert config.registration == () and config.knowledge is None and config.passages == 4
    assert config.subjects["information"].reply == "handoff"


def test_a_misspelled_key_is_refused_with_the_one_meant():
    refuses("unknown key 'subject'; did you mean 'subjects'", subject={})
    refuses(r"\[subjects.information\]: unknown key 'signal'; did you mean 'signals'", subjects__information__signal=["x"])
    refuses(r"\[model\]: unknown key 'temperature'; known: name, effort", model__temperature=1)
    refuses(r"\[business\]: unknown key 'tz'", business__tz="x")


def test_what_the_business_must_say_about_itself():
    refuses(r"\[business\]: `name` must be text \(it is missing\)", business__name=None)
    refuses(r"`timezone` 'Lisbon' is not a time zone", business__timezone="Lisbon")
    refuses(r"\[business\] must be a table", business="x")


def test_the_messages_code_says_must_exist():
    for key in ("disclosure", "handoff", "trouble"):
        refuses(rf"\[messages\]: `{key}` is missing", **{f"messages__{key}": None})
    refuses(r"\[messages\]: `handoff` must be text", messages__handoff="  ")


def test_subjects_are_checked():
    refuses(r"`mode` must be one of autonomous, draft, person", subjects__information__mode="auto")
    refuses(r"`about` must be text", subjects__information__about=None)
    refuses(r"a subject's name is lowercase", **{"subjects__Opening hours": {"about": "x", "mode": "draft"}})
    refuses(r"\[subjects.information\] must be a table", subjects__information="x")
    refuses(r"`reply` names the message 'gone'", subjects__information__reply="gone")
    refuses(r"`urgent` must be true or false", subjects__information__urgent="yes")
    refuses(r"`signals` must be a list of phrases", subjects__information__signals="bleeding")
    refuses(r"declare at least one subject", subjects=None)


def test_signal_phrases_belong_to_a_persons_subject():
    """A phrase that skips the model must not land on a subject the model answers."""
    refuses(r"they belong to a subject whose mode is person", subjects__information__signals=["urgent"])
    config = parse_config(parsed(subjects__urgent={"about": "x", "mode": "person", "signals": [" help me "]}), ".")
    assert config.subjects["urgent"].signals == ("help me",)


def test_an_agent_with_nothing_to_answer_is_refused():
    refuses(r"every subject is a person's", subjects__information__mode="person")


def test_registration_fields_are_checked():
    field = {"name": "full_name", "label": "Full name"}
    config = parse_config(parsed(registration=[field, {"name": "phone", "kind": "phone", "required": False}]), ".")
    assert [(f.name, f.label, f.kind, f.required) for f in config.registration] == [
        ("full_name", "Full name", "text", True),
        ("phone", "phone", "phone", False),
    ]
    refuses(r"the field 'full_name' is defined twice", registration=[field, field])
    refuses(r"`kind` must be one of text, date, phone, email", registration=[{**field, "kind": "number"}])
    refuses(r"`name` is lowercase letters", registration=[{"name": "Full Name"}])
    refuses(r"must be a list of fields", registration={"name": "x"})
    refuses(r"#1 must be a table", registration=["full_name"])
    refuses(r"unknown key 'type'", registration=[{**field, "type": "text"}])


def test_model_and_limits_are_checked():
    config = parse_config(
        parsed(
            model={
                "name": "claude-haiku-5-5",
                "effort": "low",
                "max_tokens": 1024,
                "fallbacks": False,
                "prices": {"input": 1, "output": 5.5, "cache_read": 0, "cache_write": 1.25},
            }
        ),
        ".",
    )
    assert (config.model.name, config.model.effort, config.model.max_tokens, config.model.fallbacks) == (
        "claude-haiku-5-5",
        "low",
        1024,
        False,
    )
    assert config.model.prices.output == 5.5 and config.model.prices.cache_read == 0.0
    refuses(r"`effort` must be one of", model__effort="huge")
    refuses(r"`max_tokens` must be a number, 256 or more", model__max_tokens=10)
    refuses(r"`max_tokens` must be a number", model__max_tokens=True)
    refuses(r"`fallbacks` must be true or false", model__fallbacks="no")
    refuses(r"`prices` must be a table", model__prices=3)
    refuses(r"\[model\] prices: `output` must be a number", model__prices={"input": 1, "cache_read": 0, "cache_write": 1})
    refuses(r"`rounds` must be a number, 2 or more", limits__rounds=1)
    refuses(r"`session_idle_hours` must be a number", limits__session_idle_hours="12")
    refuses(r"unknown key 'idle'", limits__idle=3)


def test_paths_are_read_from_the_configuration_folder(tmp_path):
    config = parse_config(parsed(store={"path": "data/desk.db"}, knowledge={"config": "kb/recall.toml", "passages": 2}), tmp_path)
    assert config.store == tmp_path / "data" / "desk.db" and config.knowledge == tmp_path / "kb" / "recall.toml" and config.passages == 2
    refuses(r"\[store\]: unknown key 'file'", store={"file": "x"})
    refuses(r"`passages` must be a number, 1 or more", knowledge={"passages": 0})


def test_the_agenda_is_a_command_or_a_url():
    at_url = parse_config(
        parsed(agenda={"url": "https://agenda.example.com/mcp", "token_env": "AGENDA_TOKEN", "subject": "information", "timeout": 5}), "."
    )
    assert (at_url.agenda.url, at_url.agenda.token_env, at_url.agenda.subject, at_url.agenda.timeout, at_url.agenda.command) == (
        "https://agenda.example.com/mcp",
        "AGENDA_TOKEN",
        "information",
        5.0,
        (),
    )
    assert parse_config(parsed(), ".").agenda is None
    refuses(r"give `command` or `url`, one of them", agenda={})
    refuses(r"give `command` or `url`, one of them", agenda={"command": ["x"], "url": "https://x.example"})
    refuses(r"`command` must be a list", agenda={"command": "agenda-server"})
    refuses(r"`url` must be the http\(s\) address", agenda={"url": "agenda.example.com"})
    refuses(r"`subject` names 'scheduling', and \[subjects\] has none", agenda={"command": ["x"]})
    refuses(r"\[agenda\]: unknown key 'cmd'; did you mean 'command'", agenda={"cmd": ["x"]})


def test_where_the_configuration_is_looked_for(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_FRONTDESK_CONFIG", raising=False)
    (tmp_path / "frontdesk.toml").write_text(MINIMAL, encoding="utf-8")
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    assert find_config(cwd=deep) == tmp_path / "frontdesk.toml"
    assert find_config(tmp_path) == tmp_path / "frontdesk.toml", "a folder means the file in it"
    assert find_config(tmp_path / "other.toml") == tmp_path / "other.toml"
    assert load_config(cwd=deep).business.name == "Corner Studio"
    monkeypatch.setenv("AI_FRONTDESK_CONFIG", str(tmp_path))
    assert load_config(cwd=tmp_path.parent).business.name == "Corner Studio"


def test_a_configuration_that_cannot_be_read_says_why(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_FRONTDESK_CONFIG", raising=False)
    empty = tmp_path / "empty"
    empty.mkdir()
    if find_config(cwd=empty) is None:  # unless a frontdesk.toml sits above the temp folder
        with pytest.raises(ConfigError, match="no frontdesk.toml here or above"):
            load_config(cwd=empty)
    with pytest.raises(ConfigError, match="no such file"):
        load_config(tmp_path / "nope.toml")
    broken = tmp_path / "frontdesk.toml"
    broken.write_text("[business\nname = 1", encoding="utf-8")
    with pytest.raises(ConfigError, match="frontdesk.toml"):
        load_config(broken)


def test_a_file_saved_with_a_byte_order_mark_loads(tmp_path):
    (tmp_path / "frontdesk.toml").write_text(MINIMAL, encoding="utf-8-sig")
    assert load_config(tmp_path).business.kind == "hair salon"


def test_parsing_does_not_change_what_it_was_given():
    data = parsed()
    before = copy.deepcopy(data)
    parse_config(data, ".")
    assert data == before
