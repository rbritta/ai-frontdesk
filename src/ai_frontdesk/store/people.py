"""Who wrote, what was said on the channel, and what the model is sent."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from ..addresses import canonical
from .base import Base, Contact, Conversation, parse_stamp, written


class People(Base):
    def contact(self, channel: str, address: str, name: str | None = None) -> Contact:
        """The person behind an address, created the first time they write."""
        address = canonical(channel, address)
        with self._lock:
            # looked up first: an insert that meets the address would still use up a number
            if self._one("SELECT id FROM contacts WHERE channel = ? AND address = ?", channel, address) is None:
                self._run(
                    "INSERT INTO contacts (channel, address, name, created_at) VALUES (?, ?, ?, ?)", channel, address, name, self._now()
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
        """The people whose name, address or a value in their record has this text in it, oldest first: the
        record's values, not the names of its fields or how it is written down."""
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = self._run(
            "SELECT * FROM contacts WHERE name LIKE ? ESCAPE '\\' "
            "OR EXISTS (SELECT 1 FROM json_each(contacts.registration) WHERE json_each.value LIKE ? ESCAPE '\\') "
            "OR address LIKE ? ESCAPE '\\' ORDER BY id LIMIT ?",
            like,
            like,
            like,
            limit,
        )
        return [self._contact(r) for r in rows.fetchall()]

    def first_wrote_since(self, since: str | None = None) -> list[Contact]:
        """Everyone whose first message came on or after `since`: people who wrote, not people the desk only
        wrote to (a reminder) or saw in the agenda."""
        rows = self._run(
            "SELECT c.* FROM contacts c JOIN (SELECT contact_id, MIN(at) AS first FROM messages WHERE direction = 'in' "
            "GROUP BY contact_id) m ON m.contact_id = c.id WHERE m.first >= ? ORDER BY c.id",
            since or "",
        )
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

    def set_opted_out(self, contact_id: int, out: bool) -> None:
        self._run("UPDATE contacts SET opted_out_at = ? WHERE id = ?", self._now() if out else None, contact_id)

    def stopped(self, channel: str, address: str) -> bool:
        """Whether someone kept under this address asked for no messages. Nobody is created by asking."""
        found = "SELECT 1 FROM contacts WHERE channel = ? AND address = ? AND opted_out_at IS NOT NULL"
        return self._one(found, channel, canonical(channel, address)) is not None

    def log(self, contact_id: int, direction: str, text: str, channel_id: str | None = None, origin: str = "") -> bool:
        """Record a message people saw. False when the channel already delivered this one (a webhook retry).
        A message from the person stays unsettled until the turn that read it ends (`settle`)."""
        try:
            self._run(
                "INSERT INTO messages (contact_id, direction, text, channel_id, at, settled, origin) VALUES (?, ?, ?, ?, ?, ?, ?)",
                contact_id,
                direction,
                text,
                channel_id,
                self._now(),
                0 if direction == "in" else 1,
                origin,
            )
            return True
        except sqlite3.IntegrityError:
            return False

    def unsettled(self, contact_id: int, channel_id: str) -> int | None:
        """The row of a message the channel delivered before whose turn never ended (the process stopped in
        the middle of it), or None: a message whose turn ended is not read twice."""
        row = self._one(
            "SELECT id FROM messages WHERE contact_id = ? AND channel_id = ? AND direction = 'in' AND settled = 0",
            contact_id,
            channel_id,
        )
        return row["id"] if row else None

    def settle(self, contact_id: int) -> None:
        """The turn that read the person's messages ended: none of them is read again."""
        self._run("UPDATE messages SET settled = 1 WHERE contact_id = ? AND direction = 'in' AND settled = 0", contact_id)

    def last_from(self, contact_id: int) -> datetime | None:
        """When the person last wrote."""
        at = self._one("SELECT MAX(at) AS at FROM messages WHERE contact_id = ? AND direction = 'in'", contact_id)["at"]
        return parse_stamp(at) if at else None

    def wrote(self, contact_id: int) -> tuple[datetime | None, datetime | None]:
        """When the person first wrote, and when they last did."""
        row = self._one("SELECT MIN(at) AS first, MAX(at) AS last FROM messages WHERE contact_id = ? AND direction = 'in'", contact_id)
        return (parse_stamp(row["first"]), parse_stamp(row["last"])) if row["first"] else (None, None)

    def messages(self, contact_id: int, since_id: int = 0) -> list[dict]:
        rows = self._run("SELECT * FROM messages WHERE contact_id = ? AND id > ? ORDER BY id", contact_id, since_id).fetchall()
        return [dict(r) for r in rows]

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
            return written(self.conversation(contact_id), "the conversation")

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
