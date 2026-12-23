from __future__ import annotations

import copy
import tomllib
from pathlib import Path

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
    assert (config.agenda.history_days, config.agenda.missed_limit, config.agenda.notice_hours) == (180, 2, 24.0)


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


def test_the_variables_an_agenda_command_is_given_are_named():
    started = {"command": ["npx", "clinic-agenda"], "subject": "information"}
    assert parse_config(parsed(agenda=started), ".").agenda.env == ()
    assert parse_config(parsed(agenda={**started, "env": ["CLINIC_KEY", " CLINIC_URL "]}), ".").agenda.env == ("CLINIC_KEY", "CLINIC_URL")
    refuses(r"\[agenda\]: `env` must be a list of texts", agenda={**started, "env": "CLINIC_KEY"})
    refuses(r"\[agenda\]: `env` must be a list of texts", agenda={**started, "env": ["CLINIC_KEY", ""]})
    at_url = {"url": "https://agenda.example.com/mcp", "subject": "information"}
    refuses(
        r"`env` names the environment variables a `command` is given, and a server at a `url` is not started",
        agenda={**at_url, "env": ["K"]},
    )
    assert parse_config(parsed(agenda={**at_url, "env": []}), ".").agenda.env == ()


def reaching(rule: dict | None = None, messages: dict | None = None, with_agenda: bool = True, **outreach):
    """The minimal configuration with an agenda, one message the desk starts, and what a case changes."""
    data = parsed()
    if with_agenda:
        data["agenda"] = {"command": ["x"], "subject": "information"}
    data["messages"].update({"reminder": "Hi {first_name}, see you {weekday} at {time}.", **(messages or {})})
    data["outreach"] = {"messages": [{"when": "reminder", "message": "reminder", **(rule or {})}], **outreach}
    return data


def test_a_date_in_the_messages_the_desk_starts_can_be_written_as_people_write_it():
    from datetime import date

    from ai_frontdesk.config import write_date

    assert write_date(date(2026, 3, 4), "%B %-d") == "March 4", "with no leading zero, on Windows too"
    assert write_date(date(2026, 3, 4), "%-d/%-m/%Y") == "4/3/2026" and write_date(date(2026, 3, 4), "%d/%m/%Y") == "04/03/2026"
    assert load_config(CLINIC).outreach.date_format == "%B %-d", "the example tells a person no date in figures"


def test_the_messages_the_desk_starts():
    example = load_config(CLINIC).outreach
    assert [(r.when, r.mode, r.hours) for r in example.rules] == [
        ("reminder", "autonomous", 24.0),
        ("moved", "autonomous", 0.0),
        ("cancelled", "draft", 0.0),
        ("after", "draft", 24.0),
        ("missed", "draft", 2.0),
    ]
    assert example.rules[0].unanswered_hours == 3.0 and example.rules[3].services == ("Tooth extraction",)
    assert [f"{t:%H:%M}" for t in example.quiet] == ["20:00", "08:00"] and example.stop[:3] == ("stop", "unsubscribe", "stop sending")

    plain = parse_config(reaching(), ".").outreach
    (rule,) = plain.rules
    assert (rule.mode, rule.hours, rule.services, plain.quiet, plain.stop, plain.days_ahead) == ("draft", 24.0, (), None, (), 60), (
        "a message waits for the team unless told otherwise"
    )
    assert plain.weekdays[0] == "Monday" and plain.date_format == "%Y-%m-%d"
    assert parse_config(parsed(), ".").outreach is None


@pytest.mark.parametrize(
    "match, changes",
    [
        (r"follow the agenda, and there is no \[agenda\]", dict(with_agenda=False)),
        (r"`when` must be one of booked, moved", dict(rule={"when": "birthday"})),
        (r"`message` names 'remind', and \[messages\] has none", dict(rule={"message": "remind"})),
        (r"`reminder` uses \{surname\}; a reminder message can fill in: name, first_name", dict(messages={"reminder": "Hi {surname}"})),
        (r"`reminder` uses \{old_time\}", dict(messages={"reminder": "It was at {old_time}"})),
        (r"`reminder` is not a text with \{fields\}", dict(messages={"reminder": "Hi {first_name"})),
        (r"`mode` must be one of autonomous, draft, person", dict(rule={"mode": "auto"})),
        (r"`hours` belongs to a reminder, an after or a missed message; a moved one", dict(rule={"when": "moved", "hours": 2})),
        (r"`unanswered_hours` belongs to a reminder, and is fewer hours", dict(rule={"unanswered_hours": 24})),
        (r"`unanswered_hours` belongs to a reminder", dict(rule={"when": "after", "unanswered_hours": 1})),
        (r"`services` must be a list of texts", dict(rule={"services": "Cut"})),
        (r"unknown key 'service'; did you mean 'services'", dict(rule={"service": ["Cut"]})),
        (r"`quiet` is two times", dict(quiet=["20:00"])),
        (r"`quiet` is two times", dict(quiet="night")),
        (r"`stop` needs the message that answers it, and \[messages\] has no 'stopped'", dict(stop=["stop"])),
        (r"`weekdays` is the seven names, from Monday", dict(weekdays=["seg", "ter"])),
        (r"`date_format` must be a strftime format", dict(date_format="soon")),
        (r"\[\[outreach.messages\]\] must be a list", dict(messages_list="x")),
        (r"\[outreach\]: unknown key 'silent'", dict(silent=True)),
    ],
)
def test_a_message_the_desk_starts_is_checked(match, changes):
    wrong_list = changes.pop("messages_list", None)
    data = reaching(**changes)
    if wrong_list:
        data["outreach"]["messages"] = wrong_list
    with pytest.raises(ConfigError, match=match):
        parse_config(data, ".")


def test_a_moved_message_may_say_where_it_was():
    data = reaching(
        rule={"when": "moved", "message": "moved"}, messages={"moved": "Now {weekday} {time}; it was {old_weekday} {old_time}."}
    )
    data["outreach"]["messages"].append("not a table")
    with pytest.raises(ConfigError, match=r"#2 must be a table"):
        parse_config(data, ".")
    data["outreach"]["messages"].pop()
    assert parse_config(data, ".").outreach.rules[0].when == "moved"
    assert parse_config(reaching(stop=["stop"], stopped="bye", messages={"bye": "Done."}), ".").outreach.stopped == "bye"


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


# --- the team's own rules


def test_the_team_table():
    from datetime import time

    team = load_config(CLINIC).team
    assert (team.upset, team.away) == ("person", "away")
    assert team.hours[0] == ((time(8), time(18)),) and team.hours[5] == ((time(9), time(13)),) and team.hours[6] == ()
    assert (team.limit("urgent"), team.limit("person"), team.limit("draft")) == (10.0, 60.0, 30.0)

    bare = parse_config(parsed(), ".").team
    assert (bare.upset, bare.hours, bare.away) == ("person", (), ""), "an upset person gets someone unless the team says otherwise"
    assert (bare.urgent_minutes, bare.person_minutes, bare.draft_minutes) == (0.0, 0.0, 0.0), "and no wait has a limit"
    split = parse_config(parsed(team__hours__mon=[["08:00", "12:00"], ["13:00", "18:00"]]), ".").team
    assert len(split.hours) == 7 and len(split.hours[0]) == 2 and split.hours[1] == ()


def test_what_the_team_table_refuses():
    refuses("`upset` must be one of person, note, off", team__upset="handoff")
    refuses("unknown key 'monday'; did you mean 'mon'", team__hours__monday=[["08:00", "18:00"]])
    refuses("`mon` is a list of two times each, the first before the second", team__hours__mon=[["18:00", "08:00"]])
    refuses("`sat` is a list of two times each", team__hours__sat=["09:00", "13:00"])
    refuses("`tue` is a list of two times each", team__hours__tue=[["8h", "18h"]])
    refuses(r"\[team.hours\] must be a table", team__hours=["mon"])
    refuses("`away` names the message 'closed', and \\[messages\\] has none", team__away="closed", team__hours__mon=[["08:00", "18:00"]])
    refuses("`away` is said outside the team's hours, and there is no \\[team.hours\\]", team__away="handoff")
    refuses("`person_minutes` must be a number, 0 or more", team__person_minutes=-5)
    refuses("unknown key 'sla'", team__sla=30)


# --- who serves the model


def test_a_configuration_names_who_serves_the_model(tmp_path):
    from ai_frontdesk import AgentSdkModel, CodexModel, open_model

    plain = parse_config(parsed(), tmp_path).model
    assert (plain.provider, plain.command, plain.home) == ("anthropic", "", None)
    # Claude Code brings its own login: there is no folder to name, and the program is the SDK's unless one is given
    sdk = parse_config(parsed(model__provider="claude-agent-sdk", model__name="claude-haiku-5-5"), tmp_path).model
    served = open_model(sdk)
    assert isinstance(served, AgentSdkModel) and (served.name, served.command, sdk.home) == ("claude-haiku-5-5", None, None)
    given = parse_config(parsed(model__provider="claude-agent-sdk", model__command="/opt/claude/bin/claude"), tmp_path).model
    assert (given.name, open_model(given).command) == ("claude-opus-5-5", "/opt/claude/bin/claude")
    codex = parse_config(parsed(model__provider="codex", model__name="gpt-6.2-sol", model__effort="low"), tmp_path).model
    # Codex keeps its login in a folder of its own, next to the rest of what the deployment keeps
    assert (codex.provider, codex.command, codex.home) == ("codex", "codex", tmp_path / ".frontdesk" / "codex")
    model = open_model(codex)
    assert isinstance(model, CodexModel) and (model.name, model.home, model.command) == ("gpt-6.2-sol", codex.home, ["codex"])
    own = parse_config(
        parsed(model__provider="codex", model__name="gpt-6-luna", model__command="/opt/codex/bin/codex", model__home="state/codex"),
        tmp_path,
    ).model
    assert (own.command, own.home) == ("/opt/codex/bin/codex", tmp_path / "state" / "codex")


def test_how_long_the_model_and_a_turn_may_take(tmp_path):
    plain = parse_config(parsed(), tmp_path)
    assert (plain.model.timeout, plain.model.retries, plain.limits.turn_seconds) == (60.0, 1, 180.0)
    # a program that runs the model in a process of its own starts slower
    assert parse_config(parsed(model__provider="codex", model__name="gpt-6.2-sol"), tmp_path).model.timeout == 300.0
    own = parse_config(parsed(model__timeout=20, model__retries=0, limits__turn_seconds=45), tmp_path)
    assert (own.model.timeout, own.model.retries, own.limits.turn_seconds) == (20.0, 0, 45.0)
    refuses("`timeout` must be a number, 1 or more", model__timeout=0)
    refuses("`retries` must be a number, 0 or more", model__retries=-1)
    refuses("`turn_seconds` must be a number, 10 or more", limits__turn_seconds=5)


@pytest.mark.parametrize(
    "key, span",
    [
        ("model__timeout", "1 or more"),
        ("limits__turn_seconds", "10 or more"),
        ("limits__session_idle_hours", "0.01 or more"),
        ("limits__day_dollars", "0 or more"),
        ("team__person_minutes", "0 or more"),
    ],
)
def test_no_time_or_amount_is_infinite_or_not_a_number(key, span):
    """TOML writes `inf` and `nan` as numbers. `nan` is under no least, so every key took it; and a time of
    `inf` is one that never comes."""
    name = key.split("__")[1]
    for written in ("inf", "nan"):
        number = tomllib.loads(f"n = {written}")["n"]
        refuses(f"`{name}` must be a number, {span}, and {written} is not one$", **{key: number})


def test_what_a_person_and_a_day_may_spend_of_the_model(tmp_path):
    plain = parse_config(parsed(), tmp_path).limits
    assert (plain.person_turns_hour, plain.day_dollars) == (30, 0.0), "a person is limited unless 0 says not; the day is not"
    own = parse_config(parsed(limits__person_turns_hour=12, limits__day_dollars=5), tmp_path).limits
    assert (own.person_turns_hour, own.day_dollars) == (12, 5.0)
    refuses("`day_dollars` must be a number, 0 or more", limits__day_dollars=-1)
    refuses("`person_turns_hour` must be a number, 0 or more", limits__person_turns_hour=-1)


def test_what_the_model_table_refuses_about_providers():
    refuses("`provider` must be one of anthropic, claude-agent-sdk, codex", model__provider="openai")
    refuses('`home` is for `provider = "codex"`', model__home="x")
    refuses('`home` is for `provider = "codex"`', model__provider="claude-agent-sdk", model__home="x")
    refuses('`command` is for `provider = "codex"` or `"claude-agent-sdk"`', model__command="codex")
    refuses("`command` must be text", model__provider="claude-agent-sdk", model__command="")
    refuses('`provider = "codex"` needs `name`', model__provider="codex")


def test_the_team_reads_its_own_words_and_writes_its_own_commands(tmp_path):
    own = parse_config(
        parsed(
            team__messages={"sent": "Enviado para {person}."},
            team__commands={"enviar": "send", "fila": "queue"},
            team__language="Portuguese",
        ),
        tmp_path,
    ).team
    assert own.text("sent", person="#1 Ada") == "Enviado para #1 Ada." and own.text("cleared", count=2) == "2 cleared."
    assert (own.command("enviar"), own.command("send"), own.name_of("send"), own.name_of("drop")) == ("send", "send", "enviar", "drop")
    assert own.language == "Portuguese"
    refuses("no text is called 'sennt' \\(did you mean 'sent'\\?\\)", team__messages={"sennt": "x"})
    refuses("`sent` can use \\{person\\}, and it uses \\{name\\}", team__messages={"sent": "Enviado para {name}."})
    refuses("`enviar` stands for 'mandar', and the commands are", team__commands={"enviar": "mandar"})
    refuses("`retirar` stands for 'forget', and the commands are .* withdraw, ", team__commands={"retirar": "forget"})
    refuses("`drop` is already the name of a command", team__commands={"drop": "send"})
    refuses("`Enviar` must be one word in lowercase", team__commands={"Enviar": "send"})


def test_a_text_with_a_brace_that_does_not_close_is_refused_and_says_where():
    refuses(r"\[team.messages\]: `sent` is not a text with \{fields\}", team__messages={"sent": "Sent to {person"})
    refuses(r"`sent` can use \{person\}, and it uses \{\}", team__messages={"sent": "Sent to {}"})
    whatsapp = {"phone_number_id": "1", "team": ["+1 555 0100"], "templates": {"team_notice": "frontdesk_team"}}
    refuses(r"\[messages\]: `team_notice` is not a text with \{fields\}", whatsapp=whatsapp, messages__team_notice="About {what")
    refuses(r"\[messages\]: `team_notice` is not a text with \{fields\}", whatsapp=whatsapp, messages__team_notice="About {what}}")


def test_the_deployment_in_portuguese_on_the_config_page_parses(tmp_path):
    page = (Path(__file__).resolve().parent.parent / "docs" / "CONFIG.md").read_text(encoding="utf-8")
    block = page.split("```toml pt-BR\n", 1)[1].split("```", 1)[0]
    config = parse_config(tomllib.loads(block), tmp_path)
    assert config.agenda.subject == "agenda" and config.outreach.date_format == "%d/%m/%Y"
    assert config.team.command("fila") == "queue" and config.team.language == "Brazilian Portuguese"
    assert [f.name for f in config.registration] == ["nome", "nascimento"]
