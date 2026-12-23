"""The `ai-frontdesk` command."""

from __future__ import annotations

import argparse
import contextlib
import errno
import io
import signal
import sqlite3
import sys
import threading

from . import __version__
from .config import ConfigError, load_config
from .numerals import past, whole


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai-frontdesk", description="The front desk of an appointment-based business, as an agent.")
    parser.add_argument("--version", action="version", version=f"ai-frontdesk {__version__}")
    commands = parser.add_subparsers(dest="command")
    chat = commands.add_parser("chat", help="talk to the front desk in this terminal, as a person writing in")
    chat.add_argument("--config", help="the deployment's frontdesk.toml (default: the one here or above)")
    chat.add_argument("--as", dest="address", default="you", help="who is writing: an address, as a phone number would be")
    chat.add_argument("--name", help="the name the channel would show for them")
    chat.add_argument(
        "--scripted",
        metavar="FILE",
        help="a Python file that sets `model`, such as a ScriptedModel (examples/clinic/scripted.py): a rehearsal, in which "
        "no model is called and nothing is kept in the deployment's store; what it books in the agenda stays",
    )
    check = commands.add_parser(
        "check",
        help="read the configuration, index the documents, open the agenda and check its answers, and say what the agent would be told",
    )
    check.add_argument("--config")
    check.add_argument("--offline", action="store_true", help="do not open the agenda or index the documents")
    corrected = commands.add_parser("corrections", help="the replies the team rewrote or dropped, as eval cases still to confirm (JSONL)")
    corrected.add_argument("--config")
    corrected.add_argument("--since", help="only those resolved on or after this date (YYYY-MM-DD)")
    counted = commands.add_parser("report", help="what the store says: cost, time, conversations without a person, drafts sent as written")
    counted.add_argument("--config")
    counted.add_argument("--since", help="only what was recorded on or after this date (YYYY-MM-DD)")
    counted.add_argument("--json", action="store_true", help="the numbers as JSON")
    whatsapp = commands.add_parser(
        "serve", help="run the front desk on WhatsApp: the Cloud API's webhook, and the messages the desk starts"
    )
    whatsapp.add_argument("--config")
    whatsapp.add_argument(
        "--host", default="127.0.0.1", help="where to listen (default: 127.0.0.1, behind a proxy or a tunnel that speaks TLS)"
    )
    whatsapp.add_argument("--port", type=port, default=8090)
    whatsapp.add_argument(
        "--scripted",
        metavar="FILE",
        help="a Python file that sets `model`, as for chat: a rehearsal of the channel, in which the desk starts no message, "
        "no model is called and nothing is kept in the deployment's store; what it books in the agenda stays",
    )
    exported = commands.add_parser("export", help="everything the store keeps about one person, as JSON")
    exported.add_argument("person", help="their number at the desk: 5 for #5 (a shell reads #5 as a comment)")
    exported.add_argument("--config")
    forgotten = commands.add_parser("forget", help="delete everything the store keeps about one person, and the files they sent")
    forgotten.add_argument("person", help="their number at the desk: 5 for #5 (a shell reads #5 as a comment)")
    forgotten.add_argument("--config")
    forgotten.add_argument("--yes", action="store_true", help="delete: without it, only say what would go")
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
    # what it prints is UTF-8 wherever it goes: a file on Windows would otherwise get the locale's code page,
    # which has no emoji, and JSON read elsewhere is read as UTF-8
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    # and what is piped in is read as UTF-8: in the code page, a line with an accent would reach the desk as
    # other letters, and a signal written with one would not fire. A terminal keeps the encoding it types in.
    # The mark Notepad and PowerShell 5.1 put at the start of a UTF-8 file is not part of its first line
    if isinstance(sys.stdin, io.TextIOWrapper) and not sys.stdin.isatty():
        sys.stdin.reconfigure(encoding="utf-8-sig")
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"ai-frontdesk: {e}", file=sys.stderr)
        return 2
    if args.command == "check":
        return show(config, offline=args.offline)
    if args.command in ("corrections", "report"):
        try:
            since = start_of(args.since, config.business.zone)
        except ValueError:
            print(f"ai-frontdesk: --since is a date, YYYY-MM-DD, and {args.since!r} is not one", file=sys.stderr)
            return 2
        return corrections(config, since) if args.command == "corrections" else numbers(config, since, args.json)
    # `--scripted` given is a rehearsal, whatever its value: `--scripted "$SCRIPT"` with the variable empty is
    # refused as a script, not run as the deployment, with its model and its store
    if args.command == "serve" and args.scripted is not None:
        return rehearse(config, args.scripted, lambda config, model: serve(config, args.host, args.port, model, rehearsal=True))
    if args.command == "serve":
        return serve(config, args.host, args.port)
    if args.command in ("export", "forget"):
        number = whole(args.person.lstrip("#"))
        if number is None and past(args.person.lstrip("#")):  # nobody's: the store would not even take it to look
            print(f"ai-frontdesk: the store has no #{args.person.lstrip('#')}", file=sys.stderr)
            return 1
        if number is None:
            print(f"ai-frontdesk: a person is named by their number at the desk, 5 for #5, not {args.person!r}", file=sys.stderr)
            return 2
        return export(config, number) if args.command == "export" else forget(config, number, args.yes)
    if args.scripted is not None:
        return rehearse(config, args.scripted, lambda config, model: talk(config, args.address, args.name, model))
    return talk(config, args.address, args.name)


def show(config, offline: bool = False) -> int:
    """What the model is sent before any conversation: the way to read a configuration as the agent will.
    And whether the agenda it names answers, with the tools the desk needs: 1 when it does not."""
    from .prompt import build

    print(build(config, appointments=config.agenda.subject if config.agenda else None).system)
    print()
    for subject in config.subjects.values():
        print(f"{subject.name}: {subject.mode}" + (f", signals: {', '.join(subject.signals)}" if subject.signals else ""))
    for rule in config.outreach.rules if config.outreach else ():
        print(f"the desk starts: {rule.when} ({rule.mode}), with the message `{rule.message}`")
    for line in rules(config):
        print(line)
    if config.documents:
        from .files import takes

        asked = f"; it asks for: {', '.join(k.name for k in config.documents.kinds)}" if config.documents.kinds else ""
        print(f"files are kept under {config.documents.folder}: {takes(config.documents)}{asked}")
    if config.whatsapp:
        channel = config.whatsapp
        print(f"on WhatsApp: number {channel.phone_number_id}; the team's numbers end in {', '.join(n[-4:] for n in channel.team)}")
        for key in dict.fromkeys(rule.message for rule in (config.outreach.rules if config.outreach else ())):
            template = channel.templates.get(key)
            how = f"goes as the template `{template}`" if template else "has no template: it reaches only who wrote in the last 24 hours"
            print(f"  the message `{key}` {how}")
        if channel.templates:
            print(f"  templates are asked for in {channel.language} ([whatsapp] language), the language Meta approved them in")
            spoken = config.team.language
            if channel.language.lower().startswith("en") and spoken and not spoken.lower().startswith("en"):
                print(
                    f"  warning: [team] language is {spoken}, and the templates are asked for in {channel.language}: "
                    "Meta refuses a template asked for in a language it was not approved in"
                )
        notice, waiting = channel.templates.get("team_notice"), channel.templates.get("reply_waiting")
        print(
            f"  a notice to a team's number that has not written in the last 24 hours goes as the template `{notice}`"
            if notice
            else "  warning: no `team_notice` template: a team's number that has not written in the last 24 hours gets no notices"
        )
        print(
            f"  an answer the team sends after the person's last 24 hours waits for them, and they get the template `{waiting}`"
            if waiting
            else "  an answer the team sends after the person's last 24 hours is tried as text, and the team is told when WhatsApp refuses it"
        )
    known = True
    if config.knowledge:
        lines, known = knowledge_check(config, offline)
        for line in lines:
            print(line)
    if config.agenda and not offline:
        lines, fine = agenda_check(config)
        for line in lines:
            print(line)
        return 0 if fine and known else 1
    return 0 if known else 1


def knowledge_check(config, offline: bool) -> tuple[list[str], bool]:
    """Read the documents' configuration as the desk would and, unless `offline`, index them and say how many
    there are. False when ai-recall does not take the configuration, or a source of documents was not read:
    either would show only when the desk opened, the first as a traceback."""
    from .knowledge import KnowledgeError, survey

    try:
        lines, problems = survey(config.knowledge, index=not offline)
    except KnowledgeError as e:
        return [f"error: [knowledge]: {e}"], False
    return [*lines, *(f"error: the documents: {problem}" for problem in problems)], not problems


def agenda_check(config) -> tuple[list[str], bool]:
    """Open the agenda as the desk would, say what it offers, and read a little of it. False when it did not
    open, or answered in a shape the desk does not read."""
    import os

    from datetime import datetime

    from .agenda import AgendaError, open_agenda
    from .mcp import McpError

    settings, lines = config.agenda, []
    if settings.url and settings.token_env and not os.environ.get(settings.token_env, "").strip():
        lines.append(
            f"warning: [agenda] sends the token in {settings.token_env}, which is not set: a server that wants one will refuse the desk"
        )
    try:
        agenda = open_agenda(settings, config.root)
    except (McpError, AgendaError, OSError) as e:
        lines.append(f"error: the agenda did not open: {e}")
        return lines, False
    try:
        lines.append(f"the agenda answers, with: {', '.join(sorted(t['name'] for t in agenda.client.tools()))}")
        if config.outreach and not agenda.lists:
            lines.append("warning: the agenda has no list_agenda, which [outreach] needs: the desk will start no message")
        # what the desk reads, read once: an answer in another shape would show only in a conversation
        today = datetime.now(config.business.zone).date()
        problems = agenda.conformance(today)
        lines += [f"error: the agenda's answer is not the contract's (docs/AGENDA.md): {p}" for p in problems]
    finally:
        agenda.close()
    return lines, not problems


def rules(config) -> list[str]:
    """What the code keeps about the team and about a person's history, whatever a conversation says."""
    from .config import DAYS

    team, agenda = config.team, config.agenda
    upset = {"person": "a person is called", "note": "the team is told, and the agent carries on", "off": "the agent is not asked"}
    lines = [f"someone the agent reads as upset: {upset[team.upset]}"]
    if team.hours:
        days = "; ".join(f"{day} {', '.join(f'{a:%H:%M}-{b:%H:%M}' for a, b in spans)}" for day, spans in zip(DAYS, team.hours) if spans)
        lines.append(
            f"the team is there: {days}" + (f" (outside them, someone handed over is also sent `{team.away}`)" if team.away else "")
        )
    names = (("urgent", "an urgent call"), ("person", "any other call"), ("draft", "a draft to read"))
    limits = [f"{team.limit(what):g} minutes for {name}" for what, name in names if team.limit(what)]
    if limits:
        lines.append(
            "the team is told again when someone has waited " + ", ".join(limits) + (", counted in its hours" if team.hours else "")
        )
    if agenda and agenda.missed_limit:
        lines.append(f"the team books for someone who missed {agenda.missed_limit} appointments in {agenda.history_days} days")
    if agenda and agenda.notice_hours:
        lines.append(f"the team moves or cancels an appointment less than {agenda.notice_hours:g} hours away")
    return lines


def start_of(day: str | None, zone) -> str | None:
    """A date as the store's time of its first moment where the business is: what --since cuts at."""
    from datetime import date, datetime, time

    from .store import stamp

    return stamp(datetime.combine(date.fromisoformat(day), time(), tzinfo=zone)) if day else None


def unwritten(config) -> bool:
    """True, and said, when the deployment has no store: the desk has not run there. A command that only reads
    makes none: an empty one would answer that nobody ever wrote, in a folder that may just be the wrong one."""
    if config.store.is_file():
        return misplaced(config)
    print(f"ai-frontdesk: there is no store at {config.store}: the desk has not run here", file=sys.stderr)
    return True


def port(written: str) -> int:
    """The number of a port, 0 for one the system chooses."""
    if not written.isascii() or not written.isdigit() or int(written) > 65535:
        raise argparse.ArgumentTypeError(f"{written!r} is no port: it is a whole number from 0 to 65535")
    return int(written)


def misplaced(config) -> bool:
    """True, and said, when what is where the store goes is not one: a folder, a file SQLite did not write or
    cannot read, or the database of something else. The first ones end in a traceback when they are opened,
    and the last would be written in."""
    why = None
    if config.store.is_dir():
        why = "it is a folder"
    elif config.store.is_file():
        with open(config.store, "rb") as file:
            start = file.read(16)
        # every file SQLite writes starts with these; and one with nothing in it is a store nobody has written to
        if start and start != b"SQLite format 3\x00":
            why = "SQLite did not write that file"
        elif start:
            why = _other(config.store)
    if why:
        print(f"ai-frontdesk: what is at {config.store} is not a store: {why}", file=sys.stderr)
    return why is not None


def _other(path) -> str | None:
    """Why a database is not the desk's, when it is not. It is read, and not written in."""
    try:
        with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.OperationalError:
        return None  # busy, or not to be opened now: whoever opens it next says so
    except sqlite3.DatabaseError as e:
        return f"SQLite cannot read it ({e})"
    return "it is another SQLite database, with none of the desk's tables" if tables and "contacts" not in tables else None


def corrections(config, since: str | None) -> int:
    """One JSON line per reply the team did not send as written. Reads the store; calls nothing."""
    import json

    from .corrections import cases
    from .store import Store

    if unwritten(config):
        return 1
    with Store(config.store) as store:
        for case in cases(store, since):
            print(json.dumps(case, ensure_ascii=False))
    return 0


def numbers(config, since: str | None, as_json: bool) -> int:
    """The report of what the store recorded. Reads the store; calls nothing."""
    import json

    from .metrics import render, report
    from .store import Store

    if unwritten(config):
        return 1
    with Store(config.store) as store:
        found = report(store, since, config)
    print(json.dumps(found, indent=2) if as_json else render(found))
    return 0


def export(config, contact_id: int) -> int:
    """Everything the store keeps about a person, as JSON on stdout. Reads the store; calls nothing."""
    import json

    from .store import Store

    if unwritten(config):
        return 1
    with Store(config.store) as store:
        try:
            found = store.everything_about(contact_id)
        except LookupError:
            print(f"ai-frontdesk: the store has no #{contact_id}", file=sys.stderr)
            return 1
    print(json.dumps(found, indent=2, ensure_ascii=False))
    return 0


def forget(config, contact_id: int, yes: bool) -> int:
    """Delete a person from the store, and the files they sent from the folder they were kept in."""
    from pathlib import Path

    from .store import Store

    if unwritten(config):
        return 1
    with Store(config.store) as store:
        try:
            found = store.everything_about(contact_id)
        except LookupError:
            print(f"ai-frontdesk: the store has no #{contact_id}", file=sys.stderr)
            return 1
        rows = {k: len(v) for k, v in found.items() if isinstance(v, list) and v}
        who = f"#{contact_id} {found['contact'].get('name') or ''}".strip()
        if not yes:
            print(
                f"would delete {who}: " + ", ".join(f"{n} {table}" for table, n in rows.items())
                if rows
                else f"would delete {who}: the record only"
            )
            print("nothing was deleted: run again with --yes")
            return 1
        gone, paths = store.forget(contact_id)
    folder = config.documents.folder.resolve() if config.documents else None
    kept = []
    for path in map(Path, paths):
        # only what the store put under the deployment's folder
        if folder is None or not path.resolve().is_relative_to(folder):
            kept.append(str(path))
            continue
        path.unlink(missing_ok=True)
        if path.parent != folder and not any(path.parent.iterdir()):
            path.parent.rmdir()
    print(f"forgot {who}: " + ", ".join(f"{n} {table}" for table, n in gone.items()))
    for left in kept:
        print(f"  not deleted, outside the files folder: {left}")
    if config.agenda:
        print("  the agenda keeps its own record of them: remove it there")
    return 0


class _Unscripted(Exception):
    """`--scripted` named no script that sets a model: why, in a line."""


def scripted(path: str):
    """The model a script sets, as `model`."""
    import runpy

    if not path.strip():
        raise _Unscripted("no file was named: its value is empty")
    try:
        found = runpy.run_path(path).get("model")
    except (Exception, SystemExit) as e:
        # the file is its user's code, and anything may come out of running it: an import left out, a name
        # with a typo, a file that is not there, the program's end. Its kind and its words, in the one line the refusal has
        said = " ".join(str(e).split())
        raise _Unscripted(f"{type(e).__name__}: {said}" if said else type(e).__name__) from e
    if not hasattr(found, "respond"):
        raise _Unscripted(f"{path} sets no `model` (a ScriptedModel, or anything with `respond`)")
    return found


def rehearse(config, script: str, run) -> int:
    """`run(config, model)` as a rehearsal: the model is the script's, and the store and the files people send
    are temporary ones. What is written to try the desk is not the business's record: in the deployment's
    store it would wait on the team's queue, count in `report`, and be there at the next try."""
    import tempfile
    from dataclasses import replace
    from pathlib import Path

    try:
        model = scripted(script)
    except _Unscripted as e:
        print(f"ai-frontdesk: --scripted: {e}", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory(prefix="ai-frontdesk-", ignore_cleanup_errors=True) as folder:
        documents = replace(config.documents, folder=Path(folder) / "files") if config.documents else None
        print("ai-frontdesk: a rehearsal: the store and the files people send are temporary ones, gone when it ends", file=sys.stderr)
        if config.agenda:
            # the agenda is another system, and a script that books is not held back from it
            print("ai-frontdesk: the agenda is the deployment's own: what the script books, moves or cancels there stays", file=sys.stderr)
        return run(replace(config, store=Path(folder) / "frontdesk.db", documents=documents), model)


def talk(config, address: str, name: str | None, model=None) -> int:
    from .console import Console

    unread = []

    def typed(prompt: str) -> str:
        try:
            return input(prompt)
        except UnicodeDecodeError:
            # a line piped in from a file in a code page: the chat ends there, as if the lines were over
            unread.append(prompt)
            raise EOFError from None

    code = with_desk(config, lambda desk: Console(desk, address, name).run(typed), model=model)
    if unread:
        print("ai-frontdesk: what was piped to chat is not UTF-8, and was not read from there on: save the lines as UTF-8", file=sys.stderr)
        return 2
    return code


def serve(config, host: str, port: int, model=None, rehearsal: bool = False) -> int:
    """The front desk on WhatsApp, until interrupted. A `rehearsal` makes no pass over the agenda: the desk
    answers whoever writes, and starts no message."""
    import logging
    import os

    from . import whatsapp
    from .operator import Notice

    settings = config.whatsapp
    if settings is None:
        print("ai-frontdesk: the configuration has no [whatsapp]", file=sys.stderr)
        return 2
    secrets = {name: os.environ.get(name, "").strip() for name in (settings.token_env, settings.secret_env, settings.verify_env)}
    missing = [name for name, value in secrets.items() if not value]
    if missing:
        print(f"ai-frontdesk: [whatsapp] reads its secrets from the environment, and {', '.join(missing)} is not set", file=sys.stderr)
        return 2
    if rehearsal:
        print(
            "ai-frontdesk: a rehearsal makes no pass over the agenda: the desk starts no message, and writes only to whoever "
            "writes to it and to the team's numbers",
            file=sys.stderr,
        )
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    def run(desk) -> None:
        cloud = whatsapp.Cloud(settings, secrets[settings.token_env])
        channel = whatsapp.WhatsApp(desk, cloud, secret=secrets[settings.secret_env], verify=secrets[settings.verify_env])
        try:
            http = whatsapp.server(channel, host, port)
        except OSError as e:
            # most often a second `serve`: two on one deployment would each answer what the other answers
            if e.errno == errno.EADDRINUSE:
                raise _Unheard(f"{host}:{port} is taken: another `ai-frontdesk serve`, or another program, is listening there") from e
            # Windows refuses a port as forbidden, not as in use, when a listener that keeps it to itself has it on
            # every address (a first `serve --host 0.0.0.0`), and when the system holds the port back
            if getattr(e, "winerror", None) == _FORBIDDEN:
                raise _Unheard(
                    f"{host}:{port} is taken: another `ai-frontdesk serve`, or another program, has the port on every address, "
                    "or Windows keeps it for itself (`netsh interface ipv4 show excludedportrange protocol=tcp` lists those)"
                ) from e
            raise _Unheard(f"cannot listen at {host}:{port}: {e}") from e
        if desk.agenda_later is not None:
            # people are still answered: what needs the agenda goes to the team until it answers
            again = "a rehearsal makes no pass, and does not try it again" if rehearsal else "it is tried again at each pass"
            why = f"the desk started without the agenda, which did not answer ({desk.agenda_later.down}): {again}"
            desk.notify(Notice("alert", None, reason=why))
        # a rehearsal makes no pass: the agenda is the deployment's own and the store a new one, which does not
        # know who was reminded already, who asked for no messages, or whose conversation the team has. And
        # nothing waits in a new store to be answered from before
        if not rehearsal:
            channel.start()
        print(f"ai-frontdesk: the webhook is at http://{host}:{http.server_address[1]}{whatsapp.PATH}", file=sys.stderr)
        # a service manager stops a process with SIGTERM: it ends as Ctrl+C does, answering what already arrived.
        # Windows delivers no SIGTERM from outside: what tells a process there, besides Ctrl+C, is Ctrl+Break
        heard = [signal.SIGTERM]
        if sys.platform == "win32":
            heard.append(signal.SIGBREAK)
        previous = {s: signal.signal(s, _interrupt) for s in heard} if threading.current_thread() is threading.main_thread() else {}
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            http.server_close()
            channel.close()
            for s, handler in previous.items():
                signal.signal(s, handler)

    return with_desk(config, run, wait_for_agenda=True, model=model)


def _interrupt(signum, frame) -> None:
    raise KeyboardInterrupt


class _Unheard(Exception):
    """`serve` could not listen where it was told to: why, in a line."""


# WSAEACCES, Windows' "forbidden by its access permissions", as `OSError.winerror` has it
_FORBIDDEN = 10013


def with_desk(config, use, wait_for_agenda: bool = False, model=None) -> int:
    """Open the deployment (its knowledge, its agenda, the model), hand its front desk to `use`, and close it."""
    from .agenda import AgendaError
    from .agent import Frontdesk
    from .knowledge import KnowledgeError
    from .mcp import McpError

    # the desk makes its store where there is none, and opens the one that is there: said before anything is opened
    if misplaced(config):
        return 1
    try:
        with Frontdesk.open(config, model, wait_for_agenda=wait_for_agenda) as desk:
            use(desk)
    except (McpError, AgendaError) as e:
        print(f"ai-frontdesk: the agenda: {e}", file=sys.stderr)
        return 1
    except _Unheard as e:
        print(f"ai-frontdesk: {e}", file=sys.stderr)
        return 1
    except KnowledgeError as e:
        print(f"ai-frontdesk: [knowledge]: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
