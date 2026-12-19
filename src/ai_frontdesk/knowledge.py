"""What the business wrote down, searched: the only place the agent's facts about it come from.

The search is ai-recall, in this process: a folder of documents and a `recall.toml` next to the
deployment. By words it needs no model at all; point its embedder at one to search by meaning too."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Passage:
    ref: str
    title: str
    text: str


class Knowledge(Protocol):
    def search(self, query: str, k: int = 4) -> list[Passage]: ...


class RecallKnowledge:
    def __init__(self, config: str | Path):
        from ai_recall import Recall, load_config

        self._recall = Recall(load_config(config), log=log.info)
        # a channel answers several people at once, and the index is one connection
        self._lock = threading.Lock()
        self.sync()

    def sync(self) -> None:
        """Index what changed in the documents. A source that fails is logged, and the others are searched."""
        with self._lock:
            report = self._recall.sync()
        for error in report.errors:
            log.warning("knowledge: %s", error)

    def search(self, query: str, k: int = 4) -> list[Passage]:
        with self._lock:
            hits, warnings = self._recall.search(query, k=k)
        for warning in warnings:
            log.warning("knowledge: %s", warning)
        return [Passage(ref=h.ref, title=" > ".join(x for x in (h.title, h.heading) if x), text=h.text) for h in hits]

    def close(self) -> None:
        self._recall.close()
