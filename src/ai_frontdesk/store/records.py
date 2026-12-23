"""What a channel keeps between its own calls, the files people sent, and what each turn cost."""

from __future__ import annotations

import json
from datetime import datetime

from .base import Base, stamp


class Records(Base):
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

    def hold(self, contact_id: int, text: str) -> int:
        """A text that waits for a person to write. Returns the row that keeps it."""
        return self._run("INSERT INTO held (contact_id, text, held_at) VALUES (?, ?, ?)", contact_id, text, self._now()).lastrowid

    def held(self, held_id: int) -> str | None:
        """The text a row keeps while it waits. None once it went, or became the team's to pass on."""
        row = self._one("SELECT text FROM held WHERE id = ? AND sent_at IS NULL", held_id)
        return row["text"] if row else None

    def unhold(self, held_id: int) -> bool:
        """A text that waited is the team's to pass on instead: it will not go out on its own. False when
        it already went."""
        return self._run("DELETE FROM held WHERE id = ? AND sent_at IS NULL", held_id).rowcount == 1

    def take_held(self, contact_id: int) -> list[str]:
        """The texts held for a person, oldest first, taken: each is given once."""
        with self._lock:
            rows = self._run("SELECT id, text FROM held WHERE contact_id = ? AND sent_at IS NULL ORDER BY id", contact_id).fetchall()
            for r in rows:
                self._run("UPDATE held SET sent_at = ? WHERE id = ?", self._now(), r["id"])
            return [r["text"] for r in rows]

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

    def record_turn(self, **turn) -> int:
        turn = {**turn, "at": self._now()}
        for key in ("tools", "held"):
            turn[key] = json.dumps(turn.get(key) or [])
        keys = ", ".join(turn)
        marks = ", ".join("?" for _ in turn)
        return self._run(f"INSERT INTO turns ({keys}) VALUES ({marks})", *turn.values()).lastrowid

    def model_turns(self, contact_id: int, since: datetime) -> int:
        """How many of one person's turns since then asked the model."""
        return self._one("SELECT COUNT(*) AS n FROM turns WHERE contact_id = ? AND model_calls > 0 AND at >= ?", contact_id, stamp(since))[
            "n"
        ]

    def spent(self, since: datetime) -> float:
        """What the model cost the desk since then, in dollars, as far as the turns' prices are known."""
        return self._one("SELECT COALESCE(SUM(cost_usd), 0) AS d FROM turns WHERE at >= ?", stamp(since))["d"]

    def turns(self, contact_id: int | None = None) -> list[dict]:
        where, args = ("WHERE contact_id = ?", (contact_id,)) if contact_id is not None else ("", ())
        rows = self._run(f"SELECT * FROM turns {where} ORDER BY id", *args).fetchall()
        return [{**dict(r), "tools": json.loads(r["tools"]), "held": json.loads(r["held"])} for r in rows]
