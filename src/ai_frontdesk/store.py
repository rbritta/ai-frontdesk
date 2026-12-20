"""Everything the front desk keeps, in one SQLite file: who wrote, what was said on the channel, what the
model was sent, who was called, what each turn cost.

Two records of a conversation live side by side on purpose. `messages` is what people saw: what the person
wrote, what they received, what the team said. `transcript` is what the model is sent, block for block,
and it is only ever appended to: the next request repeats the last one and adds to its end, which is what
keeps the prompt cache warm and what models that sign their reasoning against the conversation require."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY,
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
  id INTEGER PRIMARY KEY,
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
  id INTEGER PRIMARY KEY,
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
  id INTEGER PRIMARY KEY,
  contact_id INTEGER NOT NULL REFERENCES contacts(id),
  text TEXT NOT NULL,
  held_at TEXT NOT NULL,
  sent_at TEXT
);
"""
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
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def stamp(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_stamp(s: str) -> datetime:
    return datetime.fromisoformat(s)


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


class _Done:
    """A statement run to the end: its rows, and what it changed."""

    __slots__ = ("rows", "rowcount", "lastrowid")

    def __init__(self, cursor: sqlite3.Cursor):
        self.rows = cursor.fetchall()
        self.rowcount = cursor.rowcount
        self.lastrowid = cursor.lastrowid

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list:
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class Store:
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

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> "Store":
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

    # --- who

    def contact(self, channel: str, address: str, name: str | None = None) -> Contact:
        """The person behind an address, created the first time they write."""
        with self._lock:
            self._run(
                "INSERT INTO contacts (channel, address, name, created_at) VALUES (?, ?, ?, ?) ON CONFLICT (channel, address) DO NOTHING",
                channel,
                address,
                name,
                self._now(),
            )
            if name:
                self._run("UPDATE contacts SET name = ? WHERE channel = ? AND address = ? AND name IS NULL", name, channel, address)
            return self._contact(self._one("SELECT * FROM contacts WHERE channel = ? AND address = ?", channel, address))

    def contact_by_id(self, contact_id: int) -> Contact:
        row = self._one("SELECT * FROM contacts WHERE id = ?", contact_id)
        if row is None:
            raise LookupError(f"no contact {contact_id}")
        return self._contact(row)

    @staticmethod
    def _contact(row) -> Contact:
        return Contact(
            id=row["id"],
            channel=row["channel"],
            address=row["address"],
            name=row["name"],
            registration=json.loads(row["registration"]),
            disclosed=row["disclosed_at"] is not None,
            opted_out=row["opted_out_at"] is not None,
        )

    def find_contacts(self, text: str, limit: int = 10) -> list[Contact]:
        """The people whose name, record or address has this text in it, oldest first."""
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = self._run(
            "SELECT * FROM contacts WHERE name LIKE ? ESCAPE '\\' OR registration LIKE ? ESCAPE '\\' OR address LIKE ? ESCAPE '\\' "
            "ORDER BY id LIMIT ?",
            like,
            like,
            like,
            limit,
        )
        return [self._contact(r) for r in rows.fetchall()]

    def contacts_since(self, since: str | None = None) -> list[Contact]:
        """Everyone who first wrote on or after `since`."""
        rows = self._run("SELECT * FROM contacts WHERE created_at >= ? ORDER BY id", since or "")
        return [self._contact(r) for r in rows.fetchall()]

    def set_disclosed(self, contact_id: int) -> None:
        self._run("UPDATE contacts SET disclosed_at = ? WHERE id = ? AND disclosed_at IS NULL", self._now(), contact_id)

    def save_registration(self, contact_id: int, fields: dict) -> dict:
        with self._lock:
            merged = {**self.contact_by_id(contact_id).registration, **fields}
            self._run(
                "UPDATE contacts SET registration = ? WHERE id = ?", json.dumps(merged, ensure_ascii=False, sort_keys=True), contact_id
            )
            return merged

    # --- what was said on the channel

    def log(self, contact_id: int, direction: str, text: str, channel_id: str | None = None) -> bool:
        """Record a message people saw. False when the channel already delivered this one (a webhook retry)."""
        try:
            self._run(
                "INSERT INTO messages (contact_id, direction, text, channel_id, at) VALUES (?, ?, ?, ?, ?)",
                contact_id,
                direction,
                text,
                channel_id,
                self._now(),
            )
            return True
        except sqlite3.IntegrityError:
            return False

    def last_message(self, contact_id: int) -> int:
        return self._one("SELECT COALESCE(MAX(id), 0) AS n FROM messages WHERE contact_id = ?", contact_id)["n"]

    def last_from(self, contact_id: int) -> datetime | None:
        """When the person last wrote."""
        at = self._one("SELECT MAX(at) AS at FROM messages WHERE contact_id = ? AND direction = 'in'", contact_id)["at"]
        return parse_stamp(at) if at else None

    # --- what a channel keeps between its own calls

    def inbox_add(self, channel: str, sender: str, body: str) -> int:
        """A message the channel took and has not handed to a turn yet."""
        return self._run(
            "INSERT INTO inbox (channel, sender, body, arrived_at) VALUES (?, ?, ?, ?)", channel, sender, body, self._now()
        ).lastrowid

    def inbox(self, channel: str) -> list[tuple[int, str, str]]:
        """What the channel took and no turn finished: (id, sender, body), oldest first."""
        return [(r["id"], r["sender"], r["body"]) for r in self._run("SELECT * FROM inbox WHERE channel = ? ORDER BY id", channel)]

    def inbox_done(self, ids) -> None:
        with self._lock:
            for i in ids:
                self._run("DELETE FROM inbox WHERE id = ?", i)

    def hold(self, contact_id: int, text: str) -> None:
        self._run("INSERT INTO held (contact_id, text, held_at) VALUES (?, ?, ?)", contact_id, text, self._now())

    def take_held(self, contact_id: int) -> list[str]:
        """The texts held for a person, oldest first, taken: each is given once."""
        with self._lock:
            rows = self._run("SELECT id, text FROM held WHERE contact_id = ? AND sent_at IS NULL ORDER BY id", contact_id).fetchall()
            for r in rows:
                self._run("UPDATE held SET sent_at = ? WHERE id = ?", self._now(), r["id"])
            return [r["text"] for r in rows]

    def touch(self, key: str) -> None:
        """Remember that something happened now."""
        self.set_meta(f"at:{key}", self._now())

    def touched(self, key: str) -> datetime | None:
        """When it last happened, if it ever did."""
        at = self.meta(f"at:{key}")
        return parse_stamp(at) if at else None

    def wrote(self, contact_id: int) -> tuple[datetime | None, datetime | None]:
        """When the person first wrote, and when they last did."""
        row = self._one("SELECT MIN(at) AS first, MAX(at) AS last FROM messages WHERE contact_id = ? AND direction = 'in'", contact_id)
        return (parse_stamp(row["first"]), parse_stamp(row["last"])) if row["first"] else (None, None)

    def messages(self, contact_id: int, since_id: int = 0) -> list[dict]:
        rows = self._run("SELECT * FROM messages WHERE contact_id = ? AND id > ? ORDER BY id", contact_id, since_id).fetchall()
        return [dict(r) for r in rows]

    # --- what the model is sent

    def conversation(self, contact_id: int) -> Conversation | None:
        row = self._one(
            "SELECT c.*, (SELECT COUNT(*) FROM transcript t WHERE t.conversation_id = c.id) AS size"
            " FROM conversations c WHERE contact_id = ? AND closed_at IS NULL ORDER BY id DESC LIMIT 1",
            contact_id,
        )
        return self._conversation(row) if row else None

    def last_closed(self, contact_id: int) -> Conversation | None:
        row = self._one(
            "SELECT c.*, 0 AS size FROM conversations c WHERE contact_id = ? AND closed_at IS NOT NULL ORDER BY id DESC LIMIT 1", contact_id
        )
        return self._conversation(row) if row else None

    @staticmethod
    def _conversation(row) -> Conversation:
        return Conversation(
            id=row["id"],
            contact_id=row["contact_id"],
            prefix=row["prefix"],
            subject=row["subject"],
            outcome=row["outcome"],
            started_at=parse_stamp(row["started_at"]),
            last_at=parse_stamp(row["last_at"]),
            size=row["size"],
        )

    def start_conversation(self, contact_id: int, prefix: str, after_message: int = 0) -> Conversation:
        """`after_message` is the last message on the channel before the conversation's first."""
        with self._lock:
            now = self._now()
            self._run("UPDATE conversations SET closed_at = ? WHERE contact_id = ? AND closed_at IS NULL", now, contact_id)
            self._run(
                "INSERT INTO conversations (contact_id, prefix, started_at, last_at, after_message) VALUES (?, ?, ?, ?, ?)",
                contact_id,
                prefix,
                now,
                now,
                after_message,
            )
            return self.conversation(contact_id)

    def conversation_start(self, conversation_id: int | None) -> int:
        """The last message on the channel before a conversation's first."""
        row = self._one("SELECT after_message FROM conversations WHERE id = ?", conversation_id)
        return row["after_message"] if row else 0

    def append(self, conversation_id: int, *messages: dict) -> None:
        with self._lock:
            row = self._one("SELECT COALESCE(MAX(seq), 0) AS n FROM transcript WHERE conversation_id = ?", conversation_id)
            for i, message in enumerate(messages, row["n"] + 1):
                self._run(
                    "INSERT INTO transcript (conversation_id, seq, message) VALUES (?, ?, ?)",
                    conversation_id,
                    i,
                    json.dumps(message, ensure_ascii=False),
                )
            self._run("UPDATE conversations SET last_at = ? WHERE id = ?", self._now(), conversation_id)

    def conversations(self, contact_id: int) -> list[int]:
        """Every conversation a person had, oldest first."""
        return [r["id"] for r in self._run("SELECT id FROM conversations WHERE contact_id = ? ORDER BY id", contact_id).fetchall()]

    def last_conversation(self, contact_id: int) -> tuple[str | None, str | None] | None:
        """What a person's latest conversation was about and how it ended, open or closed."""
        row = self._one("SELECT subject, outcome FROM conversations WHERE contact_id = ? ORDER BY id DESC LIMIT 1", contact_id)
        return (row["subject"], row["outcome"]) if row else None

    def transcript(self, conversation_id: int) -> list[dict]:
        rows = self._run("SELECT message FROM transcript WHERE conversation_id = ? ORDER BY seq", conversation_id).fetchall()
        return [json.loads(r["message"]) for r in rows]

    def mark(self, conversation_id: int, subject: str | None, outcome: str) -> None:
        self._run("UPDATE conversations SET subject = COALESCE(?, subject), outcome = ? WHERE id = ?", subject, outcome, conversation_id)

    # --- a person takes over

    def open_handoff(self, contact_id: int, subject: str | None, reason: str, urgent: bool = False) -> Handoff:
        with self._lock:
            current = self.handoff(contact_id)
            if current:
                return current
            last = self.last_message(contact_id)
            self._run(
                "INSERT INTO handoffs (contact_id, subject, reason, urgent, after_message, opened_at) VALUES (?, ?, ?, ?, ?, ?)",
                contact_id,
                subject,
                reason,
                int(urgent),
                last,
                self._now(),
            )
            return self.handoff(contact_id)

    def handoff(self, contact_id: int) -> Handoff | None:
        """The handoff still open for this person: while there is one, the agent stays quiet."""
        row = self._one("SELECT * FROM handoffs WHERE contact_id = ? AND released_at IS NULL ORDER BY id DESC LIMIT 1", contact_id)
        if row is None:
            return None
        return Handoff(
            row["id"],
            row["contact_id"],
            row["subject"],
            row["reason"],
            bool(row["urgent"]),
            parse_stamp(row["opened_at"]),
            row["after_message"],
        )

    def release(self, contact_id: int) -> Handoff | None:
        with self._lock:
            current = self.handoff(contact_id)
            if current:
                self._run("UPDATE handoffs SET released_at = ? WHERE id = ?", self._now(), current.id)
            return current

    def open_handoffs(self) -> list[Handoff]:
        """Everyone a person from the team has the conversation of."""
        rows = self._run("SELECT contact_id FROM handoffs WHERE released_at IS NULL ORDER BY id").fetchall()
        return [self.handoff(r["contact_id"]) for r in rows]

    def waiting_since(self, handoff: Handoff) -> datetime | None:
        """Since when the person waits for the team in a handoff: since it opened, or since they first
        wrote after the team's last message. None when the team wrote last."""
        with self._lock:
            last = self._one(
                "SELECT MAX(id) AS id FROM messages WHERE contact_id = ? AND direction = 'team' AND id > ?",
                handoff.contact_id,
                handoff.after_message,
            )["id"]
            if last is None:
                return handoff.opened_at
            at = self._one(
                "SELECT MIN(at) AS at FROM messages WHERE contact_id = ? AND direction = 'in' AND id > ?", handoff.contact_id, last
            )
            return parse_stamp(at["at"]) if at["at"] else None

    def tell_late(self, what: str, ref: int, since: datetime) -> bool:
        """Record that the team was told of a wait past its limit. False when it already was: once per wait."""
        cur = self._run("INSERT OR IGNORE INTO late (what, ref, since, told_at) VALUES (?, ?, ?, ?)", what, ref, stamp(since), self._now())
        return cur.rowcount == 1

    def handoff_answers(self, since: str | None = None) -> list[dict]:
        """Every call for a person, with when the team answered it: its first message to the person, or the
        conversation given back. None while neither has happened."""
        rows = self._run(
            "SELECT h.urgent, h.opened_at, COALESCE((SELECT MIN(m.at) FROM messages m WHERE m.contact_id = h.contact_id "
            "AND m.direction = 'team' AND m.id > h.after_message AND (h.released_at IS NULL OR m.at <= h.released_at)), "
            "h.released_at) AS answered_at FROM handoffs h WHERE h.opened_at >= ? ORDER BY h.id",
            since or "",
        )
        return [dict(r) for r in rows.fetchall()]

    def draft_answers(self, since: str | None = None) -> list[dict]:
        """Every reply the agent wrote for the team, with when it was sent, rewritten or dropped."""
        rows = self._run("SELECT created_at, resolved_at FROM drafts WHERE origin = 'reply' AND created_at >= ? ORDER BY id", since or "")
        return [dict(r) for r in rows.fetchall()]

    # --- what the agent wrote for the team to send

    def add_draft(
        self, contact_id: int, subject: str | None, text: str, origin: str = "reply", about: str = "", conversation_id: int | None = None
    ) -> Draft:
        cur = self._run(
            "INSERT INTO drafts (contact_id, subject, text, origin, about, conversation_id, after_message, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            contact_id,
            subject,
            text,
            origin,
            about,
            conversation_id,
            self.last_message(contact_id),
            self._now(),
        )
        return self.draft(cur.lastrowid)

    def draft(self, draft_id: int) -> Draft:
        row = self._one("SELECT * FROM drafts WHERE id = ?", draft_id)
        if row is None:
            raise LookupError(f"no draft {draft_id}")
        return Draft(
            row["id"],
            row["contact_id"],
            row["subject"],
            row["text"],
            row["status"],
            row["sent_text"],
            row["origin"],
            row["about"],
            row["conversation_id"],
            row["after_message"],
            row["reason"],
            parse_stamp(row["created_at"]),
        )

    def pending_drafts(self, contact_id: int | None = None, origin: str | None = None) -> list[Draft]:
        where, args = ("AND contact_id = ?", [contact_id]) if contact_id is not None else ("", [])
        if origin is not None:
            where, args = where + " AND origin = ?", [*args, origin]
        rows = self._run(f"SELECT id FROM drafts WHERE status = 'pending' {where} ORDER BY id", *args).fetchall()
        return [self.draft(r["id"]) for r in rows]

    def resolve_draft(self, draft_id: int, status: str, sent_text: str | None = None, reason: str = "") -> Draft:
        """Settle a draft that is pending. Two numbers of the team may answer the same notice at once: the
        second finds it settled, and a ValueError says by what."""
        done = self._run(
            "UPDATE drafts SET status = ?, sent_text = ?, reason = ?, resolved_at = ? WHERE id = ? AND status = 'pending'",
            status,
            sent_text,
            reason,
            self._now(),
            draft_id,
        ).rowcount
        draft = self.draft(draft_id)
        if not done:
            raise ValueError(f"draft {draft_id} was already {draft.status}")
        return draft

    def draft_counts(self, since: str | None = None) -> list[dict]:
        """How many replies the agent wrote for the team became what, by subject."""
        rows = self._run(
            "SELECT subject, status, COUNT(*) AS n FROM drafts WHERE origin = 'reply' AND created_at >= ? GROUP BY subject, status",
            since or "",
        )
        return [dict(r) for r in rows.fetchall()]

    def corrections(self, since: str | None = None) -> list[Draft]:
        """The replies the team did not send as written: rewritten, or dropped. `since` is a date, YYYY-MM-DD."""
        rows = self._run(
            "SELECT id FROM drafts WHERE origin = 'reply' AND status IN ('edited', 'discarded') AND resolved_at >= ? ORDER BY id",
            since or "",
        ).fetchall()
        return [self.draft(r["id"]) for r in rows]

    # --- what the team told the agent to do from now on, by subject

    def add_guidance(self, subject: str, text: str, draft_id: int | None = None) -> int:
        return self._run(
            "INSERT INTO guidance (subject, text, draft_id, added_at) VALUES (?, ?, ?, ?)", subject, text, draft_id, self._now()
        ).lastrowid

    def guidance(self, subject: str | None = None) -> list[dict]:
        """The guidance in force, oldest first: of one subject, or of all."""
        where, args = (" AND subject = ?", [subject]) if subject is not None else ("", [])
        rows = self._run(f"SELECT id, subject, text, draft_id, added_at FROM guidance WHERE removed_at IS NULL{where} ORDER BY id", *args)
        return [dict(r) for r in rows.fetchall()]

    def remove_guidance(self, guidance_id: int) -> bool:
        done = self._run("UPDATE guidance SET removed_at = ? WHERE id = ? AND removed_at IS NULL", self._now(), guidance_id)
        return done.rowcount == 1

    # --- what waits on the team

    def add_notice(
        self,
        contact_id: int | None,
        kind: str,
        text: str,
        subject: str | None,
        reason: str,
        urgent: bool,
        draft_id: int | None,
        about: tuple,
    ) -> tuple[int, datetime]:
        now = self._now()
        cur = self._run(
            "INSERT INTO notices (contact_id, kind, text, subject, reason, urgent, draft_id, about, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            contact_id,
            kind,
            text,
            subject,
            reason,
            int(urgent),
            draft_id,
            json.dumps(list(about)),
            now,
        )
        return cur.lastrowid, parse_stamp(now)

    def open_notices(self) -> list[dict]:
        """Every notice the team has not dealt with, oldest first."""
        return [dict(r) for r in self._run("SELECT * FROM notices WHERE closed_at IS NULL ORDER BY id").fetchall()]

    def close_notices(self, *, contact_id: int | None = None, kinds: tuple[str, ...] = (), draft_id: int | None = None) -> int:
        """Close a draft's notice, or the open notices of some kinds for one person (None: about the desk itself)."""
        if draft_id is not None:
            where, args = "draft_id = ?", [draft_id]
        else:
            marks = ", ".join("?" for _ in kinds)
            where, args = f"contact_id IS ? AND kind IN ({marks})", [contact_id, *kinds]
        return self._run(f"UPDATE notices SET closed_at = ? WHERE closed_at IS NULL AND {where}", self._now(), *args).rowcount

    # --- what the model must be told at its next turn about things that happened outside its sight

    def add_note(self, contact_id: int, text: str, said: str = "") -> None:
        """`text` is the system's to say; `said` is what people wrote that goes with it, which the model is
        shown as their words and never as the system's."""
        self._run("INSERT INTO notes (contact_id, text, said, created_at) VALUES (?, ?, ?, ?)", contact_id, text, said, self._now())

    def take_notes(self, contact_id: int) -> tuple[list[str], list[str]]:
        """The notes not yet told, as (what the system says, what people wrote that goes with it)."""
        with self._lock:
            rows = self._run("SELECT id, text, said FROM notes WHERE contact_id = ? AND told_at IS NULL ORDER BY id", contact_id).fetchall()
            self._run("UPDATE notes SET told_at = ? WHERE contact_id = ? AND told_at IS NULL", self._now(), contact_id)
            return [r["text"] for r in rows], [r["said"] for r in rows if r["said"]]

    # --- the agenda: the times the person was shown, and what waits for their yes

    def offer(self, conversation_id: int, service: str, times: list[tuple[str, str, str]]) -> None:
        """Remember the free times a conversation was shown, as (date, time, professional): only these can be booked in it."""
        for day, at, professional in times:
            self._run(
                "INSERT OR IGNORE INTO offers (conversation_id, service, date, time, professional) VALUES (?, ?, ?, ?, ?)",
                conversation_id,
                service,
                day,
                at,
                professional,
            )

    def offered(self, conversation_id: int, service: str, day: str, at: str, professional: str) -> bool:
        row = self._one(
            "SELECT 1 FROM offers WHERE conversation_id = ? AND service = ? AND date = ? AND time = ? AND professional = ?",
            conversation_id,
            service,
            day,
            at,
            professional,
        )
        return row is not None

    def propose(self, contact_id: int, conversation_id: int, action: str, args: dict) -> None:
        """Record what the person is about to be asked to confirm. One at a time: a new proposal replaces the last."""
        with self._lock:
            now = self._now()
            self._run("UPDATE proposals SET closed_at = ? WHERE contact_id = ? AND closed_at IS NULL", now, contact_id)
            self._run(
                "INSERT INTO proposals (contact_id, conversation_id, action, args, message_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                contact_id,
                conversation_id,
                action,
                json.dumps(args, sort_keys=True, ensure_ascii=False),
                # what was on the channel when it was proposed: the yes has to come after this
                self.last_message(contact_id),
                now,
            )

    def proposal(self, contact_id: int, conversation_id: int) -> dict | None:
        """The proposal still waiting for this person's answer in this conversation."""
        row = self._one(
            "SELECT * FROM proposals WHERE contact_id = ? AND conversation_id = ? AND closed_at IS NULL ORDER BY id DESC LIMIT 1",
            contact_id,
            conversation_id,
        )
        return (
            None
            if row is None
            else {"id": row["id"], "action": row["action"], "args": json.loads(row["args"]), "message_id": row["message_id"]}
        )

    def close_proposal(self, proposal_id: int) -> None:
        self._run("UPDATE proposals SET closed_at = ? WHERE id = ?", self._now(), proposal_id)

    # --- the messages the desk starts: what the agenda looked like last time, and what was already said

    def set_opted_out(self, contact_id: int, out: bool) -> None:
        self._run("UPDATE contacts SET opted_out_at = ? WHERE id = ?", self._now() if out else None, contact_id)

    def meta(self, key: str) -> str | None:
        row = self._one("SELECT value FROM meta WHERE key = ?", key)
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._run("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", key, value)

    def seen(self) -> dict[str, dict]:
        """Every appointment as the agenda last showed it, by id."""
        return {row["appointment"]: dict(row) for row in self._run("SELECT * FROM agenda_seen").fetchall()}

    def see(self, channel: str, address: str, name: str | None, appointment) -> None:
        """Remember an appointment as it is now: a later difference is something that happened to it."""
        a = appointment
        self._run(
            "INSERT INTO agenda_seen (appointment, channel, address, name, service, date, time, professional, minutes, status, seen_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (appointment) DO UPDATE SET channel = excluded.channel, "
            "address = excluded.address, name = COALESCE(excluded.name, name), service = excluded.service, date = excluded.date, "
            "time = excluded.time, professional = excluded.professional, minutes = excluded.minutes, status = excluded.status",
            a.id,
            channel,
            address,
            name,
            a.service,
            a.date,
            a.time,
            a.professional,
            a.minutes,
            a.status,
            self._now(),
        )

    def record_change(self, contact_id: int, appointment: str, action: str, hours_before: float | None = None) -> None:
        """Record what the agent did in the agenda for a person: booked, moved, cancelled or confirmed, and how
        many hours before the appointment (for one moved: before where it was)."""
        self._run(
            "INSERT INTO agenda_changes (contact_id, appointment, action, hours_before, at) VALUES (?, ?, ?, ?, ?)",
            contact_id,
            appointment,
            action,
            hours_before,
            self._now(),
        )

    def changes(self, contact_id: int | None = None, since: str | None = None) -> list[dict]:
        """What the agent did in the agenda, oldest first: for one person, or for everyone."""
        where, args = ("AND contact_id = ?", [contact_id]) if contact_id is not None else ("", [])
        rows = self._run(f"SELECT * FROM agenda_changes WHERE at >= ? {where} ORDER BY id", since or "", *args)
        return [dict(r) for r in rows.fetchall()]

    def seen_at(self, appointment: str) -> datetime | None:
        """When the desk first saw an appointment."""
        row = self._one("SELECT seen_at FROM agenda_seen WHERE appointment = ?", appointment)
        return parse_stamp(row["seen_at"]) if row else None

    def record_outreach(self, contact_id: int, appointment: str, occasion: str, key: str, status: str, text: str = "") -> bool:
        """Record what became of one occasion to write. False when it was already recorded: each is handled once."""
        cur = self._run(
            "INSERT OR IGNORE INTO outreach (contact_id, appointment, occasion, key, status, text, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            contact_id,
            appointment,
            occasion,
            key,
            status,
            text,
            self._now(),
        )
        return cur.rowcount == 1

    def reached(self, appointment: str, occasion: str, key: str) -> str | None:
        """What became of an occasion, if it was handled: sent, drafted, team, or why it was skipped."""
        row = self._one("SELECT status FROM outreach WHERE appointment = ? AND occasion = ? AND key = ?", appointment, occasion, key)
        return row["status"] if row else None

    def reached_at(self, appointment: str, occasion: str, key: str) -> datetime | None:
        row = self._one("SELECT at FROM outreach WHERE appointment = ? AND occasion = ? AND key = ?", appointment, occasion, key)
        return parse_stamp(row["at"]) if row else None

    def outreach(self, contact_id: int | None = None) -> list[dict]:
        where, args = ("WHERE contact_id = ?", (contact_id,)) if contact_id is not None else ("", ())
        return [dict(r) for r in self._run(f"SELECT * FROM outreach {where} ORDER BY id", *args).fetchall()]

    # --- files people sent, and the documents the business is waiting for

    def add_file(self, contact_id: int, name: str, media_type: str, size: int, sha256: str) -> int:
        return self._run(
            "INSERT INTO files (contact_id, name, media_type, size, sha256, received_at) VALUES (?, ?, ?, ?, ?, ?)",
            contact_id,
            name,
            media_type,
            size,
            sha256,
            self._now(),
        ).lastrowid

    def drop_file(self, file_id: int) -> None:
        """Forget a file that was never written."""
        self._run("DELETE FROM files WHERE id = ?", file_id)

    def place_file(self, file_id: int, path: str) -> None:
        self._run("UPDATE files SET path = ? WHERE id = ?", path, file_id)

    def files(self, contact_id: int) -> list[dict]:
        return [dict(r) for r in self._run("SELECT * FROM files WHERE contact_id = ? ORDER BY id", contact_id).fetchall()]

    def label_file(self, contact_id: int, file_id: int, kind: str) -> bool:
        """Say which document a file is. Only a file of this person's: False when it is not."""
        with self._lock:
            done = self._run("UPDATE files SET kind = ? WHERE id = ? AND contact_id = ?", kind, file_id, contact_id).rowcount == 1
            if done:
                self._run(
                    "UPDATE document_requests SET received_at = ? WHERE contact_id = ? AND kind = ? AND received_at IS NULL",
                    self._now(),
                    contact_id,
                    kind,
                )
            return done

    def request_document(self, contact_id: int, kind: str) -> None:
        with self._lock:
            if kind not in self.waiting(contact_id):
                self._run("INSERT INTO document_requests (contact_id, kind, asked_at) VALUES (?, ?, ?)", contact_id, kind, self._now())

    def waiting(self, contact_id: int) -> list[str]:
        """The documents the business asked this person for and has not received."""
        rows = self._run("SELECT kind FROM document_requests WHERE contact_id = ? AND received_at IS NULL ORDER BY id", contact_id)
        return [r["kind"] for r in rows.fetchall()]

    # --- what a turn cost

    def record_turn(self, **turn) -> int:
        turn = {**turn, "at": self._now()}
        for key in ("tools", "held"):
            turn[key] = json.dumps(turn.get(key) or [])
        keys = ", ".join(turn)
        marks = ", ".join("?" for _ in turn)
        return self._run(f"INSERT INTO turns ({keys}) VALUES ({marks})", *turn.values()).lastrowid

    def turns(self, contact_id: int | None = None) -> list[dict]:
        where, args = ("WHERE contact_id = ?", (contact_id,)) if contact_id is not None else ("", ())
        rows = self._run(f"SELECT * FROM turns {where} ORDER BY id", *args).fetchall()
        return [{**dict(r), "tools": json.loads(r["tools"]), "held": json.loads(r["held"])} for r in rows]
