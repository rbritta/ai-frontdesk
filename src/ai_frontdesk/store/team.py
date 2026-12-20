"""What waits on the team: who was handed over, the drafts, the guidance, the notices."""

from __future__ import annotations

import json
from datetime import datetime

from .base import Base, Draft, Handoff, parse_stamp, stamp, written


class Team(Base):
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
            return written(self.handoff(contact_id), "the handoff")

    def make_urgent(self, handoff_id: int, reason: str) -> None:
        """A handoff that became urgent while the team had it: it goes to the top of the queue."""
        self._run("UPDATE handoffs SET urgent = 1, reason = ? WHERE id = ?", reason, handoff_id)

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
        return [h for r in rows if (h := self.handoff(r["contact_id"]))]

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

    def add_draft(
        self,
        contact_id: int,
        subject: str | None,
        text: str,
        origin: str = "reply",
        about: str = "",
        conversation_id: int | None = None,
        template: str = "",
        fields: dict | None = None,
    ) -> Draft:
        cur = self._run(
            "INSERT INTO drafts (contact_id, subject, text, origin, about, conversation_id, after_message, created_at, template, fields)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            contact_id,
            subject,
            text,
            origin,
            about,
            conversation_id,
            self.last_message(contact_id),
            self._now(),
            template,
            json.dumps(fields or {}, ensure_ascii=False),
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
            row["template"],
            json.loads(row["fields"]),
        )

    def pending_drafts(self, contact_id: int | None = None, origin: str | None = None) -> list[Draft]:
        args: list[object]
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
        args: list[object]
        if draft_id is not None:
            where, args = "draft_id = ?", [draft_id]
        else:
            marks = ", ".join("?" for _ in kinds)
            where, args = f"contact_id IS ? AND kind IN ({marks})", [contact_id, *kinds]
        return self._run(f"UPDATE notices SET closed_at = ? WHERE closed_at IS NULL AND {where}", self._now(), *args).rowcount
