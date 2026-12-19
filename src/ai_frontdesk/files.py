"""Files a person sends: kept for the team, outside the conversation, never opened by the model.

A photo of an insurance card, an X-ray, a referral. The channel hands over the bytes; this module decides
whether the business takes that kind of file, writes it under the deployment's folder, and records whose it
is. The model is told only that a file arrived, its number, what sort of file it is and how big: not its
name, which the sender chose, and nothing of what is in it. What the file shows is for a person to say."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .config import DocumentsConfig
from .store import Contact, Store

# what a file of each type starts with: a declared type that its first bytes contradict is not taken.
# A type the business lists that is not here is taken on the channel's word.
SIGNATURES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "application/pdf": (b"%PDF-",),
}
SORTS = {"image/jpeg": "a photo", "image/png": "an image", "application/pdf": "a PDF"}
NAMES = {"image/jpeg": "JPEG", "image/png": "PNG", "application/pdf": "PDF"}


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


def receive(
    config: DocumentsConfig | None, store: Store, contact: Contact, files: list[Attachment]
) -> tuple[list[str], list[int], list[str]]:
    """Keep the files of one turn. Returns what to tell the agent, the ids of the files kept, and, for the
    team, each fault that lost a file the business would have taken."""
    if not files:
        return [], [], []
    if config is None:
        return [f"The person sent {len(files)} file(s). This business does not receive files here, and they were not kept: say so."], [], []
    notes, kept, lost = [], [], []
    for file in files:
        sort = SORTS.get(file.media_type, "a file")
        if file.lost and file.media_type in config.types:
            lost.append(f"a file the person sent {file.lost}")
            notes.append(FAULT.format(sort=sort))
            continue
        why = refusal(config, file)
        if why:
            notes.append(f"The person sent {sort} that was not kept: {why}. Tell them so. The business takes {takes(config)}.")
            continue
        digest = hashlib.sha256(file.data).hexdigest()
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
