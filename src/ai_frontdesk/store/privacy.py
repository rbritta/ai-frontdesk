"""Everything the store keeps about one person: all of it out, as data, or all of it gone."""

from __future__ import annotations

import json

from .base import FILES_PAST, OUTREACH_WAITING, Base

# the tables whose rows are one person's, by their `contact_id`
OWN = (
    "messages",
    "handoffs",
    "drafts",
    "notices",
    "notes",
    "turns",
    "proposals",
    "agenda_changes",
    "outreach",
    "files",
    "document_requests",
    "held",
)
# columns that hold JSON
DECODED = ("registration", "args", "about", "fields")


def _row(row) -> dict:
    out = dict(row)
    for key in DECODED:
        if isinstance(out.get(key), str) and out[key][:1] in "[{":
            try:
                out[key] = json.loads(out[key])
            except ValueError:
                pass  # text that only starts like JSON
    return out


class Privacy(Base):
    def everything_about(self, contact_id: int) -> dict:
        """Every row about a person, by table: their record, what was said, what the model was sent, what the
        team did, the files they sent (where they are, not their bytes) and what their turns cost."""
        with self._lock:
            contact = self._one("SELECT * FROM contacts WHERE id = ?", contact_id)
            if contact is None:
                raise LookupError(f"no contact {contact_id}")
            out: dict = {"contact": _row(contact)}
            for table in OWN:
                out[table] = [_row(r) for r in self._run(f"SELECT * FROM {table} WHERE contact_id = ? ORDER BY rowid", contact_id)]
            out["conversations"] = [
                {
                    **_row(c),
                    "transcript": [
                        json.loads(r["message"])
                        for r in self._run("SELECT message FROM transcript WHERE conversation_id = ? ORDER BY seq", c["id"])
                    ],
                    "offers": [_row(r) for r in self._run("SELECT * FROM offers WHERE conversation_id = ?", c["id"])],
                }
                for c in self._run("SELECT * FROM conversations WHERE contact_id = ? ORDER BY id", contact_id)
            ]
            who = (contact["channel"], contact["address"])
            out["agenda_seen"] = [_row(r) for r in self._run("SELECT * FROM agenda_seen WHERE channel = ? AND address = ?", *who)]
            out["inbox"] = [_row(r) for r in self._run("SELECT * FROM inbox WHERE channel = ? AND sender = ?", *who)]
            return out

    def forget(self, contact_id: int) -> tuple[dict[str, int], list[str]]:
        """Delete every row about a person, in one transaction. Returns how many rows went from each table,
        and the paths of the files they sent, for the caller to delete: the store keeps where they are, not
        the files. Guidance the team wrote from one of their drafts stays, no longer pointing at it."""
        with self._lock:
            contact = self._one("SELECT * FROM contacts WHERE id = ?", contact_id)
            if contact is None:
                raise LookupError(f"no contact {contact_id}")
            paths = [r["path"] for r in self._run("SELECT path FROM files WHERE contact_id = ? AND path != ''", contact_id)]
            gone: dict[str, int] = {}
            self._run("BEGIN")
            try:
                for what, table in (("draft", "drafts"), ("handoff", "handoffs")):
                    self._run(f"DELETE FROM late WHERE what = ? AND ref IN (SELECT id FROM {table} WHERE contact_id = ?)", what, contact_id)
                self._run("UPDATE guidance SET draft_id = NULL WHERE draft_id IN (SELECT id FROM drafts WHERE contact_id = ?)", contact_id)
                mine = "SELECT id FROM conversations WHERE contact_id = ?"
                gone["transcript"] = self._run(f"DELETE FROM transcript WHERE conversation_id IN ({mine})", contact_id).rowcount
                self._run(f"DELETE FROM offers WHERE conversation_id IN ({mine})", contact_id)
                for table in OWN:
                    gone[table] = self._run(f"DELETE FROM {table} WHERE contact_id = ?", contact_id).rowcount
                gone["conversations"] = self._run("DELETE FROM conversations WHERE contact_id = ?", contact_id).rowcount
                who = (contact["channel"], contact["address"])
                # what the desk saw in the agenda stays, without who it was for: the next pass must not take
                # their appointments for new ones the team just booked, and announce them
                gone["agenda_seen"] = self._run(
                    "UPDATE agenda_seen SET channel = '', address = '', name = NULL, service = '' WHERE channel = ? AND address = ?", *who
                ).rowcount
                waiting = json.loads(self.meta(OUTREACH_WAITING) or "[]")
                kept = [w for w in waiting if (w["person"]["channel"], w["person"]["address"]) != who]
                if len(kept) != len(waiting):
                    self.set_meta(OUTREACH_WAITING, json.dumps(kept))
                    gone["outreach_waiting"] = len(waiting) - len(kept)
                self._run("DELETE FROM meta WHERE key = ?", FILES_PAST.format(contact_id))
                gone["inbox"] = self._run("DELETE FROM inbox WHERE channel = ? AND sender = ?", *who).rowcount
                gone["contacts"] = self._run("DELETE FROM contacts WHERE id = ?", contact_id).rowcount
                self._run("COMMIT")
            except BaseException:
                self._run("ROLLBACK")
                raise
            return {k: v for k, v in gone.items() if v}, paths
