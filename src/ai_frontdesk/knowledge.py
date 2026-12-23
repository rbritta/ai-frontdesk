"""What the business wrote down, searched: the only place the agent's facts about it come from.

The search is ai-recall, in this process: a folder of documents and a `recall.toml` next to the
deployment. By words it needs no model at all; point its embedder at one to search by meaning too."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

# how often a search looks at the documents' folders for a change, in seconds
LOOK_EVERY = 30.0


@dataclass(frozen=True)
class Passage:
    ref: str
    title: str
    text: str


class Knowledge(Protocol):
    def search(self, query: str, k: int = 4) -> list[Passage]: ...


class KnowledgeError(Exception):
    """The documents' configuration (`[knowledge] config`) is missing, or ai-recall does not take it, or
    their index does not open: the message says what to fix."""


@contextmanager
def _said(doing: str) -> Iterator[None]:
    """What ai-recall raises while `doing` something with the documents, as a KnowledgeError, which whoever opens
    the desk says in one line. A configuration it refuses is said in its own words. What it has no words for
    is said with what was being done: a table of another shape than it reads (ValueError, TypeError), an index
    that does not open (sqlite3.Error) or that this account may not write (OSError)."""
    from ai_recall import ConfigError

    try:
        yield
    except ConfigError as e:
        raise KnowledgeError(str(e)) from e
    except (OSError, sqlite3.Error, ValueError, TypeError) as e:
        raise KnowledgeError(f"{doing} failed ({type(e).__name__}: {e})") from e


def survey(config: str | Path, index: bool = True) -> tuple[list[str], list[str]]:
    """The documents as `ai-frontdesk check` says them, and what is wrong with them. With `index` they are
    indexed as the desk does when it opens, by words only: no embedder is asked. Without it nothing is
    opened, and only the folders the configuration names are looked for."""
    from ai_recall import Recall, load_config

    with _said(f"reading {Path(config).name}"):
        settings = load_config(config)
        names = ", ".join(s["name"] for s in settings.sources)
        if not index:
            folders = [(s["name"], Path(settings.root) / s["path"]) for s in settings.sources if s.get("kind") == "folder"]
            gone = [f"source {name!r}: {folder} is not a folder" for name, folder in folders if not folder.is_dir()]
            return [f"the documents: {Path(config).name} names {names or 'no source'} (not opened)"], gone
    with _said(f"indexing the documents into {settings.index}"), Recall(settings, log=log.info) as recall:
        report = recall.sync(embed=False)
    documents, passages = (sum(t[what] for t in report.totals.values()) for what in ("docs", "passages"))
    if not documents and not report.errors:
        return ["warning: [knowledge] has no document: the agent has only what [business] about says"], []
    return [f"the documents are indexed: {documents} documents in {passages} passages, from {names}"], list(report.errors)


class RecallKnowledge:
    """The documents, indexed when the desk opens and again when a search finds their folders changed: a
    document edited while the desk runs is searched as it is now, at most `look_every` seconds later."""

    def __init__(self, config: str | Path, look_every: float = LOOK_EVERY):
        from ai_recall import Recall, load_config

        # what goes wrong here is said by whoever opens the desk in one line, as the deployment's own are
        with _said(f"reading {Path(config).name}"):
            settings = load_config(config)
            # the folders whose files are watched: a source of another kind is indexed when the desk opens
            root = Path(settings.root)
            self._folders = [root / s["path"] for s in settings.sources if s.get("kind") == "folder" and s.get("path")]
        self._look_every = look_every
        self._looked = 0.0
        self._seen: tuple = ()
        # a channel answers several people at once, and the index is one connection
        self._lock = threading.Lock()
        with _said(f"indexing the documents into {settings.index}"):
            self._recall = Recall(settings, log=log.info)
            try:
                self.sync()
            except BaseException:
                self._recall.close()  # a desk that does not open leaves no index open behind it
                raise

    def _files(self) -> tuple:
        """The watched files as they are: name, size and time of the last change."""
        found = []
        for folder in self._folders:
            for path in folder.rglob("*") if folder.is_dir() else ():
                try:
                    if path.is_file():
                        stat = path.stat()
                        found.append((str(path), stat.st_size, stat.st_mtime_ns))
                except OSError:
                    continue  # gone between the listing and the look
        return tuple(sorted(found))

    def sync(self) -> None:
        """Index what changed in the documents. A source that fails is logged, and the others are searched."""
        with self._lock:
            self._seen, self._looked = self._files(), time.monotonic()
            report = self._recall.sync()
        for error in report.errors:
            log.warning("knowledge: %s", error)

    def _fresh(self) -> None:
        with self._lock:
            if time.monotonic() - self._looked < self._look_every:
                return
            self._looked = time.monotonic()
            changed = self._files() != self._seen
        if changed:
            log.info("knowledge: the documents changed, indexing them again")
            self.sync()

    def search(self, query: str, k: int = 4) -> list[Passage]:
        self._fresh()
        with self._lock:
            hits, warnings = self._recall.search(query, k=k)
        for warning in warnings:
            log.warning("knowledge: %s", warning)
        return [Passage(ref=h.ref, title=" > ".join(x for x in (h.title, h.heading) if x), text=h.text) for h in hits]

    def close(self) -> None:
        self._recall.close()
