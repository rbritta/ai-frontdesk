"""The agenda as the desk saw it: the times shown, what waits for a yes, and the messages it started."""

from __future__ import annotations

import json
from datetime import datetime

from ..addresses import canonical
from .base import Base, parse_stamp


class Agenda(Base):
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

    def seen(self) -> dict[str, dict]:
        """Every appointment as the agenda last showed it, by id."""
        return {row["appointment"]: dict(row) for row in self._run("SELECT * FROM agenda_seen").fetchall()}

    def see(self, channel: str, address: str, name: str | None, appointment) -> None:
        """Remember an appointment as it is now: a later difference is something that happened to it."""
        a = appointment
        address = canonical(channel, address)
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

    def taken_back(self, appointment: str, occasion: str, key: str) -> None:
        """What was said of an appointment no longer holds, and may have to be said again: its record stays, under
        a key with when that was seen, and the occasion is no longer one that was handled."""
        self._run(
            "UPDATE outreach SET key = key || ? WHERE appointment = ? AND occasion = ? AND key = ?",
            f", taken back {self._now()}",
            appointment,
            occasion,
            key,
        )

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
