"""The store's file, its tables and the types it hands out: what every part of the store shares."""

from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Self, TypeVar

from ..addresses import canonical

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  channel TEXT NOT NULL,
  address TEXT NOT NULL,
  name TEXT,
  registration TEXT NOT NULL DEFAULT '{}',
  disclosed_at TEXT,
  opted_out_at TEXT,
  created_at TEXT NOT NULL,
  UNIQUE (channel, address)
);
CREATE TABLE IF NOT EXISTS conversations (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  prefix TEXT NOT NULL,
  subject TEXT,
  outcome TEXT,
  started_at TEXT NOT NULL,
  last_at TEXT NOT NULL,
  closed_at TEXT
);
CREATE TABLE IF NOT EXISTS transcript (
  conversation_id INTEGER NOT NULL REFERENCES conversations(id),
  seq INTEGER NOT NULL,
  message TEXT NOT NULL,
  PRIMARY KEY (conversation_id, seq)
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  direction TEXT NOT NULL,
  text TEXT NOT NULL,
  channel_id TEXT,
  at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS messages_channel_id ON messages (contact_id, channel_id) WHERE channel_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS handoffs (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  subject TEXT,
  reason TEXT NOT NULL,
  urgent INTEGER NOT NULL DEFAULT 0,
  after_message INTEGER NOT NULL DEFAULT 0,
  opened_at TEXT NOT NULL,
  released_at TEXT
);
CREATE TABLE IF NOT EXISTS drafts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  subject TEXT,
  text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  sent_text TEXT,
  origin TEXT NOT NULL DEFAULT 'reply',
  about TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  resolved_at TEXT
);
CREATE TABLE IF NOT EXISTS guidance (
  id INTEGER PRIMARY KEY,
  subject TEXT NOT NULL,
  text TEXT NOT NULL,
  draft_id INTEGER,
  added_at TEXT NOT NULL,
  removed_at TEXT
);
CREATE TABLE IF NOT EXISTS notices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  contact_id INTEGER,
  kind TEXT NOT NULL,
  text TEXT NOT NULL DEFAULT '',
  subject TEXT,
  reason TEXT NOT NULL DEFAULT '',
  urgent INTEGER NOT NULL DEFAULT 0,
  draft_id INTEGER,
  about TEXT NOT NULL DEFAULT '[]',
  at TEXT NOT NULL,
  closed_at TEXT
);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  text TEXT NOT NULL,
  created_at TEXT NOT NULL,
  told_at TEXT
);
CREATE TABLE IF NOT EXISTS turns (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  conversation_id INTEGER,
  at TEXT NOT NULL,
  subject TEXT,
  outcome TEXT NOT NULL,
  model TEXT,
  model_calls INTEGER NOT NULL DEFAULT 0,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cache_read_tokens INTEGER NOT NULL DEFAULT 0,
  cache_write_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0,
  seconds REAL NOT NULL DEFAULT 0,
  tools TEXT NOT NULL DEFAULT '[]',
  held TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS offers (
  conversation_id INTEGER NOT NULL,
  service TEXT NOT NULL,
  date TEXT NOT NULL,
  time TEXT NOT NULL,
  professional TEXT NOT NULL,
  PRIMARY KEY (conversation_id, service, date, time, professional)
);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  conversation_id INTEGER NOT NULL,
  action TEXT NOT NULL,
  args TEXT NOT NULL,
  message_id INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  closed_at TEXT
);
CREATE TABLE IF NOT EXISTS agenda_seen (
  appointment TEXT PRIMARY KEY,
  channel TEXT NOT NULL,
  address TEXT NOT NULL,
  name TEXT,
  service TEXT NOT NULL,
  date TEXT NOT NULL,
  time TEXT NOT NULL,
  professional TEXT NOT NULL,
  minutes INTEGER NOT NULL,
  status TEXT NOT NULL,
  seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agenda_changes (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  appointment TEXT NOT NULL,
  action TEXT NOT NULL,
  hours_before REAL,
  at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outreach (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  appointment TEXT NOT NULL,
  occasion TEXT NOT NULL,
  key TEXT NOT NULL,
  status TEXT NOT NULL,
  text TEXT NOT NULL DEFAULT '',
  at TEXT NOT NULL,
  UNIQUE (appointment, occasion, key)
);
CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  name TEXT NOT NULL,
  media_type TEXT NOT NULL,
  size INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  path TEXT NOT NULL DEFAULT '',
  kind TEXT,
  received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_requests (
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  kind TEXT NOT NULL,
  asked_at TEXT NOT NULL,
  received_at TEXT
);
CREATE TABLE IF NOT EXISTS late (
  what TEXT NOT NULL,
  ref INTEGER NOT NULL,
  since TEXT NOT NULL,
  told_at TEXT NOT NULL,
  PRIMARY KEY (what, ref, since)
);
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
-- a channel's messages that Meta was told arrived, until a turn takes them: a restart answers them still
CREATE TABLE IF NOT EXISTS inbox (
  id INTEGER PRIMARY KEY,
  channel TEXT NOT NULL,
  sender TEXT NOT NULL,
  body TEXT NOT NULL,
  arrived_at TEXT NOT NULL
);
-- a text for someone the channel could not reach yet: it goes out when they next write
CREATE TABLE IF NOT EXISTS held (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  text TEXT NOT NULL,
  held_at TEXT NOT NULL,
  sent_at TEXT
);
"""
# tables whose ids are used outside the row: by the team ("#5", "send 12"), and by the channel, which keeps the
# held answer a template told of. A deleted one's number is never given to another row
NEVER_REUSED = ("contacts", "drafts", "notices", "held")
# what waits for the quiet hours to end: the team's changes to tell people, kept between passes
OUTREACH_WAITING = "outreach_waiting"
# when the team was last told that a person is past what the business keeps of their files in a day: one for each
FILES_PAST = "files_past:{}"
# columns added after a table first existed: a file from an earlier version gets them when it is opened
ADDED = (
    ("contacts", "opted_out_at", "TEXT"),
    ("drafts", "origin", "TEXT NOT NULL DEFAULT 'reply'"),
    ("drafts", "about", "TEXT NOT NULL DEFAULT ''"),
    ("drafts", "conversation_id", "INTEGER"),
    ("drafts", "after_message", "INTEGER NOT NULL DEFAULT 0"),
    ("drafts", "reason", "TEXT NOT NULL DEFAULT ''"),
    ("conversations", "after_message", "INTEGER NOT NULL DEFAULT 0"),
    ("notes", "said", "TEXT NOT NULL DEFAULT ''"),
    # a message from the person is settled when the turn that read it ended: one the process died in the
    # middle of is read again at the next start
    ("messages", "settled", "INTEGER NOT NULL DEFAULT 1"),
    # `outreach` for a message the desk started: it asks nothing the agent proposed
    ("messages", "origin", "TEXT NOT NULL DEFAULT ''"),
    # an outreach draft's message key and fields: sent as written, it goes as the template it is
    ("drafts", "template", "TEXT NOT NULL DEFAULT ''"),
    ("drafts", "fields", "TEXT NOT NULL DEFAULT '{}'"),
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def stamp(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_stamp(s: str) -> datetime:
    return datetime.fromisoformat(s)


T = TypeVar("T")


def written(found: T | None, what: str) -> T:
    """A row just written, read back under the same lock: it is there."""
    if found is None:
        raise LookupError(f"{what} was written and is not there")
    return found


@dataclass
class Contact:
    id: int
    channel: str
    address: str
    name: str | None = None
    registration: dict = field(default_factory=dict)
    disclosed: bool = False
    # asked not to receive the messages the desk starts; what they write is still answered
    opted_out: bool = False


@dataclass
class Conversation:
    id: int
    contact_id: int
    prefix: str
    subject: str | None
    outcome: str | None
    started_at: datetime
    last_at: datetime
    size: int = 0


@dataclass
class Handoff:
    id: int
    contact_id: int
    subject: str | None
    reason: str
    urgent: bool
    opened_at: datetime
    # the last message on the channel when the person took over: what came after is theirs
    after_message: int = 0


@dataclass
class Draft:
    id: int
    contact_id: int
    subject: str | None
    text: str
    status: str
    sent_text: str | None = None
    # reply: the agent wrote it in a turn. outreach: a message the desk starts, waiting for the team
    origin: str = "reply"
    # for an outreach draft: what the agent is told it was about, once it is sent
    about: str = ""
    # for a reply: the conversation it was written in, and the last message on the channel before it
    conversation_id: int | None = None
    after_message: int = 0
    # why the team dropped it, or rewrote it
    reason: str = ""
    at: datetime | None = None
    # for an outreach draft: the message it fills in, and the fields it filled it with
    template: str = ""
    fields: dict = field(default_factory=dict)


class _Done:
    """A statement run to the end: its rows, and what it changed."""

    __slots__ = ("rows", "rowcount", "lastrowid")

    def __init__(self, cursor: sqlite3.Cursor):
        self.rows: list[sqlite3.Row] = cursor.fetchall()
        self.rowcount: int = cursor.rowcount
        # an INSERT's row: never 0 in a table of ours
        self.lastrowid: int = cursor.lastrowid or 0

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list:
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class Base:
    """The connection, its lock, and a few keys kept by name."""

    def __init__(self, path: str | Path, clock: Callable[[], datetime] = utcnow):
        self.clock = clock
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # one connection, one lock: a turn is a handful of small writes, and a webhook's threads take turns
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        for table, column, kind in ADDED:
            if column not in {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        for table in NEVER_REUSED:
            self._never_reuse(table)
        self._one_form()

    def _one_form(self) -> None:
        """Put the addresses of a file from an earlier version in the one form people are looked up by
        (addresses.canonical): a WhatsApp number was kept as it came, with whatever was typed around it.
        Someone the file has twice, under the number and under another writing of it, is the first from here
        on; the other row keeps what else it has, and a "stop" said under it becomes theirs. It moves, and is not
        copied: at the next start it would undo what they decided since."""
        self._db.create_function("canonical", 2, canonical, deterministic=True)
        old = "SELECT id, channel, address, opted_out_at FROM contacts WHERE canonical(channel, address) != address ORDER BY id"
        for row in self._db.execute(old).fetchall():
            who = (row["channel"], canonical(row["channel"], row["address"]))
            moved = self._db.execute("UPDATE OR IGNORE contacts SET address = ? WHERE id = ?", (who[1], row["id"])).rowcount
            if not moved and row["opted_out_at"]:
                self._db.execute(
                    "UPDATE contacts SET opted_out_at = ? WHERE channel = ? AND address = ? AND opted_out_at IS NULL",
                    (row["opted_out_at"], *who),
                )
                self._db.execute("UPDATE contacts SET opted_out_at = NULL WHERE id = ?", (row["id"],))
        self._db.execute("UPDATE agenda_seen SET address = canonical(channel, address) WHERE canonical(channel, address) != address")

    def _never_reuse(self, table: str) -> None:
        """Give a table from an earlier version AUTOINCREMENT ids: without it SQLite gives a deleted one's
        number to the next row."""
        sql = self._db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()["sql"]
        if "AUTOINCREMENT" in sql.upper():
            return
        new = re.sub(r"\bid INTEGER PRIMARY KEY\b", "id INTEGER PRIMARY KEY AUTOINCREMENT", sql, count=1)
        new = re.sub(rf'^CREATE TABLE\s+"?{table}"?', f"CREATE TABLE {table}_rebuilt", new)
        self._db.execute("PRAGMA foreign_keys=OFF")
        try:
            self._db.execute("BEGIN")
            self._db.execute(new)
            self._db.execute(f"INSERT INTO {table}_rebuilt SELECT * FROM {table}")
            self._db.execute(f"DROP TABLE {table}")
            self._db.execute(f"ALTER TABLE {table}_rebuilt RENAME TO {table}")
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        finally:
            self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _now(self) -> str:
        return stamp(self.clock())

    def _run(self, sql: str, *args) -> "_Done":
        # read to the end under the lock: a cursor read after it is released shares its statement with
        # whichever thread runs the same query next, and comes back empty
        with self._lock:
            return _Done(self._db.execute(sql, args))

    def _one(self, sql: str, *args):
        return self._run(sql, *args).fetchone()

    def last_message(self, contact_id: int) -> int:
        return self._one("SELECT COALESCE(MAX(id), 0) AS n FROM messages WHERE contact_id = ?", contact_id)["n"]

    def meta(self, key: str) -> str | None:
        row = self._one("SELECT value FROM meta WHERE key = ?", key)
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._run("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", key, value)

    def touch(self, key: str) -> None:
        """Remember that something happened now."""
        self.set_meta(f"at:{key}", self._now())

    def touched(self, key: str) -> datetime | None:
        """When it last happened, if it ever did."""
        at = self.meta(f"at:{key}")
        return parse_stamp(at) if at else None
