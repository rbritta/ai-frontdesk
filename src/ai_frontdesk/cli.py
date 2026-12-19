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
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"ai-frontdesk: {e}", file=sys.stderr)
        return 2
    if args.command == "check":
        return show(config)
    return talk(config, args.address, args.name)


def show(config) -> int:
    """What the model is sent before any conversation: the way to read a configuration as the agent will."""
    from .prompt import build

    print(build(config).system)
    print()
    for subject in config.subjects.values():
        print(f"{subject.name}: {subject.mode}" + (f", signals: {', '.join(subject.signals)}" if subject.signals else ""))
    return 0


def talk(config, address: str, name: str | None) -> int:
    from .agent import Frontdesk
    from .console import Console
    from .knowledge import RecallKnowledge
    from .model import AnthropicModel

    knowledge = RecallKnowledge(config.knowledge) if config.knowledge else None
    try:
        with Frontdesk(config, AnthropicModel(config.model), knowledge=knowledge) as desk:
            Console(desk, address, name).run()
    finally:
        if knowledge:
            knowledge.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
