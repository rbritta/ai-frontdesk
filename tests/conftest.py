"""No test calls a model or the network: the model is a script (ai_frontdesk.testing), the knowledge base
a shelf of passages or ai-recall over a temp folder, the store an in-memory SQLite, the clock a variable."""

from __future__ import annotations

import dataclasses
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import pytest

from ai_frontdesk import Frontdesk, Recorder, Store, load_config
from ai_frontdesk.agenda_server import ReferenceAgenda, load_settings
from ai_frontdesk.knowledge import Passage
from ai_frontdesk.testing import ScriptedModel, call

CLINIC = Path(__file__).resolve().parent.parent / "examples" / "clinic"
HOURS = Passage(
    "clinic:visiting.md#L3-L5", "Visiting Harbor Dental > Opening hours", "Monday to Friday, 8:00 to 18:00. Saturday, 9:00 to 13:00."
)
FIRST_VISIT = Passage("clinic:services.md#L20-L22", "What we do > The first visit", "It takes about 40 minutes and costs 60 dollars.")


class Clock:
    """2026-03-02 is a Monday; 14:00 UTC is 09:00 at the example clinic."""

    def __init__(self):
        self.now = datetime(2026, 3, 2, 14, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta) -> None:
        self.now += timedelta(**delta)


class Shelf:
    """A knowledge base that returns the passages it was given, whatever the query, and keeps the queries."""

    def __init__(self, *passages: Passage):
        self.passages = list(passages)
        self.queries: list[str] = []

    def search(self, query: str, k: int = 4) -> list[Passage]:
        self.queries.append(query)
        return self.passages[:k]


def lookup(subject: str = "information", query: str = "opening hours") -> list[dict]:
    """The usual first reply of a turn the agent answers: say the subject, look it up."""
    return [call("route", subject=subject), call("search_info", query=query)]


def with_mode(config, subject: str, mode: str):
    subjects = {**config.subjects, subject: dataclasses.replace(config.subjects[subject], mode=mode, signals=())}
    return dataclasses.replace(config, subjects=subjects)


def growth(read: Callable[[str], object], text: Callable[[int], str], size: int) -> float:
    """How many times longer `read` takes on `text(size)` than on `text(size // 8)`: about 8 when the time follows
    the length, and 64 when it follows its square, on a fast machine and on a slow one. Each is the least of three
    readings, so that one the machine was busy in does not count. A limit in seconds did: it failed on a slow runner."""

    def least(length: int) -> float:
        written, took = text(length), []
        for _ in range(3):
            started = time.perf_counter()
            read(written)
            took.append(time.perf_counter() - started)
        return min(took)

    return least(size) / least(size // 8)


# between the two: three times what a reading in one pass takes, and well under half of what the square does
IN_ONE_PASS = 24


@pytest.fixture
def hangup():
    """An address that takes the connection and drops it at once: a server out of reach, without the
    seconds Windows spends trying a closed port again."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(0.1)
    stop = threading.Event()

    def drop() -> None:
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            connection.close()

    thread = threading.Thread(target=drop, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{listener.getsockname()[1]}"
    stop.set()
    thread.join(1)
    listener.close()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def config():
    return load_config(CLINIC)


@pytest.fixture
def agenda(clock):
    """The example clinic's agenda, empty, in memory, on the tests' clock: it is Monday, 09:00 there."""
    reference = ReferenceAgenda(load_settings(CLINIC / "agenda.toml"), ":memory:", clock)
    yield reference
    reference.close()


@pytest.fixture
def desk_of(config, clock):
    """A front desk whose model follows the given script: `desk_of(step, step, ..., knowledge=Shelf(...))`."""
    stores = []
    default = config

    def make(*steps, knowledge=None, config=None, store=None, agenda=None, **model_options) -> Frontdesk:
        store = store or Store(":memory:", clock)
        stores.append(store)
        desk = Frontdesk(
            config or default,
            ScriptedModel(*steps, **model_options),
            store=store,
            knowledge=knowledge if knowledge is not None else Shelf(HOURS),
            agenda=agenda,
            operator=Recorder(),
            clock=clock,
        )
        return desk

    yield make
    for store in stores:
        try:
            store.close()
        except Exception:
            pass
