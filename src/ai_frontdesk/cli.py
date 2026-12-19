"""The `ai-frontdesk` command."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .config import ConfigError, load_config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai-frontdesk", description="The front desk of an appointment-based business, as an agent.")
    parser.add_argument("--version", action="version", version=f"ai-frontdesk {__version__}")
    commands = parser.add_subparsers(dest="command")
    chat = commands.add_parser("chat", help="talk to the front desk in this terminal, as a person writing in")
    chat.add_argument("--config", help="the deployment's frontdesk.toml (default: the one here or above)")
    chat.add_argument("--as", dest="address", default="you", help="who is writing: an address, as a phone number would be")
    chat.add_argument("--name", help="the name the channel would show for them")
    check = commands.add_parser("check", help="read the configuration and say what the agent would be told")
    check.add_argument("--config")
    corrected = commands.add_parser("corrections", help="the replies the team rewrote or dropped, as eval cases still to confirm (JSONL)")
    corrected.add_argument("--config")
    corrected.add_argument("--since", help="only those resolved on or after this date (YYYY-MM-DD)")
    counted = commands.add_parser("report", help="what the store says: cost, time, conversations without a person, drafts sent as written")
    counted.add_argument("--config")
    counted.add_argument("--since", help="only what was recorded on or after this date (YYYY-MM-DD)")
    counted.add_argument("--json", action="store_true", help="the numbers as JSON")
    served = commands.add_parser("agenda-server", help="serve the reference agenda over MCP, on stdin and stdout")
    served.add_argument("--config", required=True, help="the agenda's settings (agenda.toml)")
    served.add_argument("--database", help="the SQLite file (default: the one the settings name)")
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "agenda-server":
        from . import agenda_server

        return agenda_server.main([args.config, *([args.database] if args.database else [])])
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"ai-frontdesk: {e}", file=sys.stderr)
        return 2
    if args.command == "check":
        return show(config)
    if args.command == "corrections":
        return corrections(config, args.since)
    if args.command == "report":
        return numbers(config, args.since, args.json)
    return talk(config, args.address, args.name)


def show(config) -> int:
    """What the model is sent before any conversation: the way to read a configuration as the agent will."""
    from .prompt import build

    print(build(config, appointments=config.agenda.subject if config.agenda else None).system)
    print()
    for subject in config.subjects.values():
        print(f"{subject.name}: {subject.mode}" + (f", signals: {', '.join(subject.signals)}" if subject.signals else ""))
    for rule in config.outreach.rules if config.outreach else ():
        print(f"the desk starts: {rule.when} ({rule.mode}), with the message `{rule.message}`")
    if config.documents:
        from .files import takes

        asked = f"; it asks for: {', '.join(k.name for k in config.documents.kinds)}" if config.documents.kinds else ""
        print(f"files are kept under {config.documents.folder}: {takes(config.documents)}{asked}")
    return 0


def corrections(config, since: str | None) -> int:
    """One JSON line per reply the team did not send as written. Reads the store; calls nothing."""
    import json

    from .corrections import cases
    from .store import Store

    with Store(config.store) as store:
        for case in cases(store, since):
            print(json.dumps(case, ensure_ascii=False))
    return 0


def numbers(config, since: str | None, as_json: bool) -> int:
    """The report of what the store recorded. Reads the store; calls nothing."""
    import json

    from .metrics import render, report
    from .store import Store

    with Store(config.store) as store:
        found = report(store, since)
    print(json.dumps(found, indent=2) if as_json else render(found))
    return 0


def talk(config, address: str, name: str | None) -> int:
    from .agenda import AgendaError, open_agenda
    from .agent import Frontdesk
    from .console import Console
    from .mcp import McpError
    from .knowledge import RecallKnowledge
    from .model import AnthropicModel

    knowledge = RecallKnowledge(config.knowledge) if config.knowledge else None
    agenda = None
    try:
        agenda = open_agenda(config.agenda, config.root) if config.agenda else None
        with Frontdesk(config, AnthropicModel(config.model), knowledge=knowledge, agenda=agenda) as desk:
            Console(desk, address, name).run()
    except (McpError, AgendaError) as e:
        print(f"ai-frontdesk: the agenda: {e}", file=sys.stderr)
        return 1
    finally:
        if knowledge:
            knowledge.close()
        if agenda:
            agenda.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
