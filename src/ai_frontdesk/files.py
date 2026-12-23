"""Files a person sends: kept for the team, outside the conversation, never opened by the model.

A photo of an insurance card, an X-ray, a referral. The channel hands over the bytes; this module decides
whether the business takes that kind of file, and that much from one person, writes it under the deployment's
folder, and records whose it is. The model is told only that a file arrived, its number, what sort of file it
is and how big: not its name, which the sender chose, and nothing of what is in it. What the file shows is for
a person to say."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from .config import DocumentsConfig
from .store import Contact, Store
from .store.base import FILES_PAST, parse_stamp, stamp

# what a file of each type starts with: a declared type that its first bytes contradict is not taken.
# A type the business lists that is not here is taken on the channel's word.
SIGNATURES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "application/pdf": (b"%PDF-",),
}
SORTS = {"image/jpeg": "a photo", "image/png": "an image", "application/pdf": "a PDF"}
NAMES = {"image/jpeg": "JPEG", "image/png": "PNG", "application/pdf": "PDF"}
# the day of what one person may have kept: the last 24 hours, not the date
DAY = timedelta(hours=24)


@dataclass(frozen=True)
class Attachment:
    """A file as the channel hands it over: the bytes themselves, never a link for anyone to follow."""

    name: str
    media_type: str
    data: bytes
    # set by a channel that could not get the bytes: why, as the team is told ("could not be fetched from ...")
    lost: str = ""


def size(n: int) -> str:
    return f"{n / 1_048_576:.1f} MB" if n >= 1_048_576 else f"{max(1, round(n / 1024))} KB"


def safe_name(name: str) -> str:
    """A name that is only a name: no folders, nothing a file system reads as more than letters."""
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name.replace("\\", "/")).name).strip("._")
    return base[-80:] or "file"


def takes(config: DocumentsConfig) -> str:
    """The files the business receives, in words: "JPEG, PNG and PDF files up to 20 MB"."""
    names = [NAMES.get(t, t) for t in config.types]
    listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return f"{listed} files up to {config.max_mb:g} MB"


FAULT = (
    "The person sent {sort}, and the system failed to keep it: a fault on the business's side, not theirs. Tell them it did not "
    "arrive and that the team was told; they can send it again later."
)


def refusal(config: DocumentsConfig, file: Attachment) -> str | None:
    """Why the business does not take this file, or None."""
    if file.media_type not in config.types:
        return "not a kind of file the business receives here"
    if not file.data:
        return "it arrived empty"
    if len(file.data) > config.max_mb * 1_048_576:
        return f"larger than {config.max_mb:g} MB"
    starts = SIGNATURES.get(file.media_type)
    if starts and not file.data.startswith(starts):
        return "not the kind of file it says it is"
    return None


def past(config: DocumentsConfig, store: Store, contact: Contact, more: int = 0) -> str | None:
    """Why the business keeps no more from this person for now, or None: what it kept from them in the last 24
    hours is at its limit, or a file of `more` bytes would take it past. It needs no file, so a channel can
    ask before it fetches one."""
    if not config.person_files_day and not config.person_mb_day:
        return None
    since = store.clock() - DAY
    recent = [f["size"] for f in store.files(contact.id) if parse_stamp(f["received_at"]) > since]
    if config.person_files_day and len(recent) >= config.person_files_day:
        most = "1 file" if config.person_files_day == 1 else f"{config.person_files_day} files"
        return f"the business keeps up to {most} from one person in 24 hours, and has that many of theirs"
    # a file is a byte at least: with no room for one, there is none worth fetching
    if config.person_mb_day and sum(recent) + max(more, 1) > config.person_mb_day * 1_048_576:
        return f"the business keeps up to {config.person_mb_day:g} MB of files from one person in 24 hours, and this one would go past it"
    return None


def _kept(store: Store, contact: Contact, digest: str) -> int | None:
    """The number of the file with these bytes that the business keeps from this person, if it keeps one. A
    record whose file the deployment has since deleted is not one it keeps."""
    for f in store.files(contact.id):
        if f["sha256"] == digest and f["path"] and Path(f["path"]).is_file():
            return f["id"]
    return None


def _news(store: Store, contact: Contact) -> bool:
    """True once in 24 hours for each person: the team hears that their files are not being kept, not of each."""
    key = FILES_PAST.format(contact.id)
    last = store.meta(key)
    if last and store.clock() - parse_stamp(last) < DAY:
        return False
    store.set_meta(key, stamp(store.clock()))
    return True


def receive(
    config: DocumentsConfig | None, store: Store, contact: Contact, files: list[Attachment]
) -> tuple[list[str], list[int], list[str]]:
    """Keep the files of one turn. Returns what to tell the agent, the ids of the files kept, and, for the
    team, each fault that lost a file the business would have taken, and, once in 24 hours, that the person
    is past what the business keeps from one person.

    Nothing is written before every limit was looked at: the type, what the person had kept in the last 24
    hours, the size and the first bytes, and whether the business already keeps these same bytes from them."""
    if not files:
        return [], [], []
    if config is None:
        return [f"The person sent {len(files)} file(s). This business does not receive files here, and they were not kept: say so."], [], []
    notes, kept, lost = [], [], []
    for file in files:
        sort = SORTS.get(file.media_type, "a file")
        taken = file.media_type in config.types
        if file.lost and taken:
            lost.append(f"a file the person sent {file.lost}")
            notes.append(FAULT.format(sort=sort))
            continue
        # how many the person had kept comes before the bytes do: a channel that asked `past` did not fetch them
        full = past(config, store, contact) if taken else None
        why = full or refusal(config, file)
        if not why:
            digest = hashlib.sha256(file.data).hexdigest()
            same = _kept(store, contact, digest)
            if same:
                notes.append(
                    f"The person sent {sort} ({size(len(file.data))}) that the business already keeps from them, as file {same}: it "
                    "was not kept a second time."
                )
                continue
            # one it already keeps took no room; a new one has to fit in what is left of the day's megabytes
            why = full = past(config, store, contact, len(file.data))
        if why:
            notes.append(f"The person sent {sort} that was not kept: {why}. Tell them so. The business takes {takes(config)}.")
            if full and _news(store, contact):
                lost.append(f"a file the person sent was not kept: {why}. The team is told of it once in 24 hours, however many they send")
            continue
        file_id = store.add_file(contact.id, file.name[:200], file.media_type, len(file.data), digest)
        folder = config.folder / str(contact.id)
        path = folder / f"{file_id}-{safe_name(file.name)}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(file.data)
        except OSError as e:
            # the record goes with the file: a row without a file would be a document nobody can open
            store.drop_file(file_id)
            lost.append(f"a file the person sent could not be written under {folder}: {e}")
            notes.append(FAULT.format(sort=sort))
            continue
        store.place_file(file_id, str(path))
        kept.append(file_id)
        notes.append(
            f"The person sent {sort} ({size(len(file.data))}), kept for the team as file {file_id}. You cannot open it, and the team has "
            "not looked at it yet."
        )
    return notes, kept, lost
