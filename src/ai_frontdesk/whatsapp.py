"""The front desk on WhatsApp, through Meta's Cloud API.

What people write arrives on a webhook, and what the desk answers goes out through the Graph API. The
messages one person sends close together are one turn, and each is kept in the store before Meta is
answered, so that a process that stops before the turn still answers it when it starts again.

WhatsApp delivers a plain message only to someone who wrote in the last day; to anyone else, only a template
Meta approved. So a message the desk starts goes out as its template then; a reply the team sends later
waits in the store, and the person gets a template saying there is an answer (`reply_waiting`); and a notice
for a team's number that has not written goes as a template saying something waits (`team_notice`). The
numbers listed as the team's are not people being served: what they write is a command (team.py).

Only the standard library is used: urllib to call, http.server to listen. Meta calls an https address only,
so this sits behind something that speaks TLS (a reverse proxy, a tunnel)."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import io
import json
import logging
import mimetypes
import queue
import socket
import string
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import files as filing
from .agent import Frontdesk, Inbound, Outbound
from .config import WhatsAppConfig, digits
from .files import Attachment
from .numerals import whole
from .operator import Notice
from .team import TeamDesk, announce

log = logging.getLogger(__name__)

CHANNEL = "whatsapp"
PATH = "/webhook"
# for whatever watches the process
HEALTH = "/health"
# the longest text message the API takes
TEXT_LIMIT = 4096
# how long after a person's last message anything but a template still reaches them
WINDOW = timedelta(hours=24)
# how many people are answered at the same time
TURNS = 4
# a webhook body larger than this is refused unread
BODY_LIMIT = 5 * 1_048_576
# a connection that sends nothing for this many seconds is closed, and so is one whose request is not all in
# after REQUEST_SECONDS: a client that writes slowly, on purpose or not, cannot hold a thread
READ_SECONDS = 10
REQUEST_SECONDS = 30
# connections served at once; past these, a new one is closed unanswered
CONNECTIONS = 32
# how many message ids are remembered: to tell which message a late failure is about, and a delivery repeated
REMEMBERED = 2000

# what people send that is neither words nor a file the desk keeps
UNREAD = {
    "audio": "an audio file",
    "video": "a video",
    "sticker": "a sticker",
    "location": "a location",
    "contacts": "a contact card",
}
UNREAD_OTHER = "a kind of message this channel does not read"
# Meta's error codes that are worth more words than Meta's own
OUT_OF_WINDOW = 131047
REASONS = {OUT_OF_WINDOW: "more than 24 hours have passed since the person last wrote, and WhatsApp then takes only an approved template"}
# the approved messages this channel sends as templates of its own: the keys in [messages] and [whatsapp.templates]
TEAM_NOTICE = "team_notice"
REPLY_WAITING = "reply_waiting"
# what the team is told of a line a process before this one began and did not finish, and how much of the line
CUT_SHORT = (
    "The desk started again in the middle of this line, and cannot tell how far it got. It is not done again on its own: check what was "
    "done, and write it again if it was not: {line}"
)
MOST_LINE = 80
# where the store keeps, by the id WhatsApp gave a `reply_waiting` template, the row of the answer it told of
TOLD_OF = "whatsapp:told_of:"


class WhatsAppError(Exception):
    """A call to the Cloud API that did not go through. `code` is Meta's error code, when it sent one."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Media:
    id: str
    media_type: str
    name: str


@dataclass(frozen=True)
class Received:
    """One message from the webhook, read."""

    sender: str
    id: str | None = None
    name: str | None = None
    text: str = ""
    media: tuple[Media, ...] = ()
    unread: tuple[str, ...] = ()


@dataclass(frozen=True)
class Sent:
    """A message that went out, remembered by WhatsApp's id: to tell what a failure reported later was about."""

    address: str
    text: str
    # a reply to a person: when WhatsApp says the day passed, it can wait for them instead
    reply: bool = False
    # for a notice to the team: what it is about, in one line
    what: str = ""
    # for the template that says an answer waits: the store's row for that answer
    held: int = 0


@dataclass(frozen=True)
class Failed:
    """A message WhatsApp accepted and later reported it did not deliver."""

    recipient: str
    id: str
    code: int | None
    why: str


# --- what goes out


def parts(text: str, limit: int = TEXT_LIMIT) -> list[str]:
    """A text as the messages it takes to send it: cut at a paragraph, else at a line, else at a space."""
    out, text = [], text.strip()
    while len(text) > limit:
        cut = next((at for at in (text.rfind(sep, 0, limit) for sep in ("\n\n", "\n", " ")) if at > 0), limit)
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return [*out, text] if text else out


def fields_of(text: str) -> list[str]:
    """The fields an approved message has, in the order it uses them."""
    return list(dict.fromkeys(name for _, name, _, _ in string.Formatter().parse(text) if name))


def explain(code: int | None, why: str) -> str:
    known = REASONS.get(code) if code is not None else None
    return (f"{known}; WhatsApp said: {why}" if why else known) if known else why or "WhatsApp gave no reason"


class Cloud:
    """The calls this channel makes to the Cloud API."""

    def __init__(self, config: WhatsAppConfig, token: str, timeout: float = 30.0):
        self.config = config
        self._token = token
        self.timeout = timeout

    def text(self, to: str, body: str) -> list[str]:
        """A written message, in as many parts as its length takes. Returns the ids WhatsApp gave them."""
        return [self._message(to, {"type": "text", "text": {"preview_url": False, "body": part}}) for part in parts(body)]

    def template(self, to: str, name: str, fields: dict[str, str]) -> list[str]:
        """An approved template, its fields given by name. A field's value goes on one line: a template takes no line breaks."""
        template: dict = {"name": name, "language": {"code": self.config.language}}
        if fields:
            parameters = [{"type": "text", "parameter_name": k, "text": " ".join(str(v).split())} for k, v in fields.items()]
            template["components"] = [{"type": "body", "parameters": parameters}]
        return [self._message(to, {"type": "template", "template": template})]

    def media(self, media_id: str, limit: int) -> bytes:
        """What a person sent, as bytes: at most `limit` of them and one more, which says it was larger.
        Two requests, as the API has it: where the file is, then the file."""
        where = _json(self._fetch(f"{self.config.api}/{urllib.parse.quote(media_id, safe='')}"))
        if not where.get("url"):
            raise WhatsAppError("WhatsApp did not say where the file is")
        return self._fetch(str(where["url"]), limit=limit + 1)

    def _message(self, to: str, content: dict) -> str:
        body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, **content}
        sent = _json(self._fetch(f"{self.config.api}/{self.config.phone_number_id}/messages", body)).get("messages")
        return str(sent[0].get("id", "")) if isinstance(sent, list) and sent and isinstance(sent[0], dict) else ""

    def _fetch(self, url: str, body: dict | None = None, limit: int | None = None) -> bytes:
        """One request with the token, read to its end (or to `limit` bytes). Whatever goes wrong is a WhatsAppError."""
        headers = {"Authorization": f"Bearer {self._token}"}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=self.timeout) as reply:
                return reply.read(limit)
        except urllib.error.HTTPError as e:
            with e:
                error = _json(e.read()).get("error")
            error = error if isinstance(error, dict) else {}
            details = error.get("error_data", {}).get("details") if isinstance(error.get("error_data"), dict) else None
            code = error.get("code")
            raise WhatsAppError(str(details or error.get("message") or f"HTTP {e.code}"), code if isinstance(code, int) else None) from None
        except (OSError, ValueError, http.client.HTTPException) as e:  # URLError and a timeout are both OSError
            raise WhatsAppError(f"the Cloud API was not reached: {e}") from None


def _json(raw: bytes) -> dict:
    try:
        found = json.loads(raw)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


# --- what comes in


def signed(secret: str, body: bytes, header: str | None) -> bool:
    """Whether Meta sent these bytes: X-Hub-Signature-256 is their HMAC-SHA256, keyed with the app's secret."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    mine = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(mine.encode(), header[7:].strip().lower().encode())


def _d(x) -> dict:
    return x if isinstance(x, dict) else {}


def _l(x) -> list:
    return x if isinstance(x, list) else []


def read(payload, phone_number_id: str) -> tuple[list[Received], list[Failed]]:
    """A webhook delivery as the messages people sent this number, and the messages of ours that failed."""
    received: list[Received] = []
    failed: list[Failed] = []
    if _d(payload).get("object") != "whatsapp_business_account":
        return received, failed
    for entry in _l(payload.get("entry")):
        for change in _l(_d(entry).get("changes")):
            value = _d(_d(change).get("value"))
            if _d(change).get("field") != "messages" or _d(value.get("metadata")).get("phone_number_id") != phone_number_id:
                continue  # another number of the same app, or something that is not a message
            names = {digits(str(_d(c).get("wa_id", ""))): _d(_d(c).get("profile")).get("name") for c in _l(value.get("contacts"))}
            for m in _l(value.get("messages")):
                message = _received(_d(m), names)
                if message:
                    received.append(message)
            for s in _l(value.get("statuses")):
                s = _d(s)
                if s.get("status") == "failed" and s.get("id") and s.get("recipient_id"):
                    error = _d((_l(s.get("errors")) or [None])[0])
                    code = error.get("code")
                    why = _d(error.get("error_data")).get("details") or error.get("message") or error.get("title") or ""
                    failed.append(Failed(digits(str(s["recipient_id"])), str(s["id"]), code if isinstance(code, int) else None, str(why)))
    return received, failed


def _received(m: dict, names: dict) -> Received | None:
    sender, kind = digits(str(m.get("from", ""))), str(m.get("type", ""))
    if not sender or kind in ("reaction", "system"):
        return None  # a reaction is not something to answer, and `system` is WhatsApp's own news (a number changed)
    part = _d(m.get(kind))
    text = ""
    media: tuple[Media, ...] = ()
    unread: tuple[str, ...] = ()
    if kind == "text":
        text = str(part.get("body") or "")
    elif kind in ("image", "document"):
        media_type = str(part.get("mime_type") or "").split(";")[0].strip().lower()
        name = str(part.get("filename") or "") or "photo" + (mimetypes.guess_extension(media_type) or "")
        text = str(part.get("caption") or "")
        if part.get("id"):
            media = (Media(str(part["id"]), media_type, name),)
        else:
            unread = (UNREAD_OTHER,)
    elif kind == "button":  # the button of a template
        text = str(part.get("text") or "")
    elif kind == "interactive":  # the answer to a list or to reply buttons
        text = str(_d(part.get(str(part.get("type")))).get("title") or "")
    elif kind == "audio":
        unread = ("a voice message" if part.get("voice") else UNREAD["audio"],)
    else:
        unread = (UNREAD.get(kind, UNREAD_OTHER),)
    if not text and not media and not unread:
        unread = (UNREAD_OTHER,)
    profile = names.get(sender)
    return Received(sender, str(m["id"]) if m.get("id") else None, str(profile) if profile else None, text, media, unread)


# --- the channel


class WhatsApp:
    """A front desk on the Cloud API. It makes itself the desk's operator: the notices go to the team's numbers.

    `webhook` takes what Meta delivers; `start` begins the passes over the agenda; `close` finishes what is
    in flight. With `wait_seconds` at 0 a message is answered inside the call that delivered it, which is
    for tests: Meta wants its answer sooner than a turn takes."""

    def __init__(self, desk: Frontdesk, cloud: Cloud, *, secret: str, verify: str):
        if desk.config.whatsapp is None:
            raise ValueError("the configuration has no [whatsapp]")
        self.desk = desk
        self.cloud = cloud
        self.config = desk.config.whatsapp
        self.team = TeamDesk(desk)
        self._secret = secret
        self._verify = verify
        self._lock = threading.Condition()
        self._waiting: dict[str, list[Received]] = {}
        # the rows of the store's inbox that hold what waits, by sender
        self._kept: dict[str, list[int]] = {}
        self._timers: dict[str, threading.Timer] = {}
        # the senders with a turn queued or running: one each, so a person who keeps writing holds one thread,
        # and what they write meanwhile is one more turn after it
        self._running: set[str] = set()
        self._busy = 0
        # the turns run on a few threads of their own, started on the first turn; daemons, so that a
        # turn that never ends cannot keep the process from leaving
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._workers: list[threading.Thread] = []
        # the last messages that went out, by WhatsApp's id
        self._sent: dict[str, Sent] = {}
        # the failures already told to the team (a line of the team's is remembered in the store: `_first_ever`)
        self._seen: dict[str, None] = {}
        self._stop = threading.Event()
        self._ticker: threading.Thread | None = None
        desk.operator = self

    # --- from Meta

    def challenge(self, query: dict[str, str]) -> str | None:
        """Meta checking the webhook's address: what to answer with, or None when the token is not the one set."""
        given = query.get("hub.verify_token", "")
        if query.get("hub.mode") == "subscribe" and self._verify and hmac.compare_digest(given.encode(), self._verify.encode()):
            return query.get("hub.challenge", "")
        return None

    def webhook(self, body: bytes, signature: str | None) -> int:
        """One delivery from Meta. Returns the HTTP status to answer it with."""
        if not signed(self._secret, body, signature):
            return 401
        try:
            payload = json.loads(body)
        except ValueError:
            return 400
        received, failed = read(payload, self.config.phone_number_id)
        for failure in failed:
            self._undelivered(failure)
        for message in received:
            self._arrived(message)
        return 200

    def _arrived(self, message: Received) -> None:
        if message.sender in self.config.team:
            # for the next day, a plain message reaches this number
            self.desk.store.touch(f"{CHANNEL}:team:{message.sender}")
            if message.id is None or self._first_ever(message.id):
                self._do(self._command, message)
            elif self._cut_short(message.id):
                line = " ".join(message.text.split())
                self._do(self._tell, message.sender, CUT_SHORT.format(line=line if len(line) <= MOST_LINE else line[:MOST_LINE] + "..."))
            return
        if self.config.wait_seconds <= 0:
            self._do(self._turn, [message])
            return
        with self._lock:
            waiting = self._waiting.setdefault(message.sender, [])
            if message.id is not None and any(m.id == message.id for m in waiting):
                return  # delivered twice while it waited
            # kept before Meta is answered: Meta does not deliver it again, and the process may stop before the turn
            self._kept.setdefault(message.sender, []).append(self.desk.store.inbox_add(CHANNEL, message.sender, _stored(message)))
            waiting.append(message)
            timer = self._timers.pop(message.sender, None)
            if timer:
                timer.cancel()
            # they may still be writing: the turn starts when they have been quiet for a moment
            timer = self._timers[message.sender] = threading.Timer(self.config.wait_seconds, self._quiet, [message.sender])
            timer.daemon = True
            timer.start()

    def _quiet(self, sender: str) -> None:
        with self._lock:
            self._timers.pop(sender, None)
            if sender in self._running:
                return  # their turn that is running takes these when it ends
            messages = self._waiting.pop(sender, [])
            kept = self._kept.pop(sender, [])
            if not messages:
                return
            self._running.add(sender)
            self._busy += 1
        self._start(self._turn, messages, kept)

    def _do(self, work, *args) -> None:
        with self._lock:
            self._busy += 1
        self._start(work, *args)

    def _start(self, work, *args) -> None:
        """Run a turn or a command: on the pool, or right here when nothing waits (`wait_seconds` at 0)."""
        if self.config.wait_seconds <= 0:
            self._guarded(work, *args)
            return
        with self._lock:
            if not self._workers:
                self._workers = [threading.Thread(target=self._work, daemon=True, name=f"frontdesk-turn-{i}") for i in range(TURNS)]
                for worker in self._workers:
                    worker.start()
        self._jobs.put((work, args))

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            work, args = job
            self._guarded(work, *args)

    def _guarded(self, work, *args) -> None:
        try:
            work(*args)
        except Exception as e:  # nothing a turn raises may take the channel down with it
            log.exception("the channel failed while handling a message")
            try:
                self.desk.notify(
                    Notice("alert", None, reason=f"the WhatsApp channel failed while handling a message ({type(e).__name__}: {e})")
                )
            except Exception:
                log.exception("and the team could not be told")
        finally:
            with self._lock:
                self._busy -= 1
                self._lock.notify_all()

    def _turn(self, messages: list[Received], kept: list[int] | tuple = ()) -> None:
        sender = messages[0].sender
        try:
            self._answer(messages, kept)
        finally:
            with self._lock:
                self._running.discard(sender)
                # what they wrote while it ran, if they have stopped writing: the timer still running starts it otherwise
                again = sender in self._waiting and sender not in self._timers
            if again:
                self._quiet(sender)

    def _answer(self, messages: list[Received], kept: list[int] | tuple) -> None:
        sender = messages[0].sender
        try:
            self._give_held(sender)
            inbound = [
                Inbound(address=m.sender, text=m.text, channel=CHANNEL, id=m.id, name=m.name, files=self._files(m), unread=m.unread)
                for m in messages
            ]
            out = self.desk.receive(*inbound)
        finally:
            # taken: a turn that failed was told to the team, and is not run again
            self.desk.store.inbox_done(kept)
        log.info("%d message(s) from the number ending in %s: %d sent back", len(messages), sender[-4:], len(out))
        self.deliver(out)

    def _give_held(self, sender: str) -> None:
        """They wrote, so a plain message reaches them again: what waited for them goes first."""
        for text in self.desk.store.take_held(self.desk.store.contact(CHANNEL, sender).id):
            try:
                self._remember(self.cloud.text(digits(sender), text), Sent(sender, text))
            except WhatsAppError as e:
                self._lost(CHANNEL, sender, text, explain(e.code, str(e)))

    def _files(self, message: Received) -> tuple[Attachment, ...]:
        documents = self.desk.config.documents
        files = []
        for media in message.media:
            if documents is None or media.media_type not in documents.types:
                # refused for what it is: the bytes are not fetched
                files.append(Attachment(media.name, media.media_type, b""))
                continue
            if filing.past(documents, self.desk.store, self.desk.store.contact(CHANNEL, message.sender)):
                # nor from someone at what the business keeps from one person in a day: the desk refuses it without them
                files.append(Attachment(media.name, media.media_type, b""))
                continue
            try:
                files.append(Attachment(media.name, media.media_type, self.cloud.media(media.id, int(documents.max_mb * 1_048_576))))
            except WhatsAppError as e:
                files.append(Attachment(media.name, media.media_type, b"", lost=f"could not be fetched from WhatsApp: {e}"))
        return tuple(files)

    def _command(self, message: Received) -> None:
        lines, out = self.team.handle(message.text)
        log.info("a line from the team's number ending in %s: %d sent to people", message.sender[-4:], len(out))
        for line in lines:
            self._tell(message.sender, line)
        self.deliver(out)
        if message.id is not None:
            # on record that it ended: delivered again to a later process, it is no line cut short
            self.desk.store.touch(f"{CHANNEL}:done:{message.id}")

    def _first(self, key: str) -> bool:
        """False when this id was acted on before. Remembers the last few thousand."""
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = None
            while len(self._seen) > REMEMBERED:
                del self._seen[next(iter(self._seen))]
            return True

    def _first_ever(self, line: str) -> bool:
        """False when this line of the team's was acted on before, by this process or by one before it. Meta
        delivers again what it is not sure arrived, and a process going down is when it is not sure: so the
        id is kept in the store, as a person's message is, and a `say` or a `guide` is done once."""
        key = f"{CHANNEL}:line:{line}"
        with self._lock:
            if self.desk.store.touched(key) is not None:
                return False
            self.desk.store.touch(key)
            self._first(key)
            return True

    def _cut_short(self, line: str) -> bool:
        """Whether a line of the team's that was acted on before was begun by a process before this one, with
        nothing on record of its end: that process went down in the middle of it. True once, whichever
        process is asked: the team is told, and what to do about it is theirs."""
        with self._lock:
            # one this process began is running still, or ended with the team told how
            if self.desk.store.touched(f"{CHANNEL}:done:{line}") is not None or not self._first(f"{CHANNEL}:line:{line}"):
                return False
            self.desk.store.touch(f"{CHANNEL}:done:{line}")
            return True

    # --- to people

    def deliver(self, out: list[Outbound]) -> None:
        """Send what the desk returned. One that does not go out becomes a note for the team, with the reason."""
        for message in out:
            try:
                self._deliver(message)
            except WhatsAppError as e:
                self._lost(message.channel, message.address, message.text, explain(e.code, str(e)))

    def _deliver(self, message: Outbound) -> None:
        if message.channel != CHANNEL:
            raise WhatsAppError(f"it is for someone on another channel, `{message.channel}`")
        to = digits(message.address)
        template = self.config.templates.get(message.template) if message.template else None
        if template and not self._writes(message.address):
            fields = {name: str(message.fields.get(name, "")) for name in fields_of(self.desk.config.message(message.template))}
            empty = [name for name, value in fields.items() if not value.strip()]
            if empty:
                # a template takes no empty field, and outside the day after they wrote nothing else reaches them
                raise WhatsAppError(f"the template `{template}` needs {', '.join(empty)}, and there is nothing to fill it with")
            ids = self.cloud.template(to, template, fields)
        elif not message.template and self.config.templates.get(REPLY_WAITING) and not self._writes(message.address):
            # an answer the team sent after the day passed: it waits for them, and they are told there is one
            self._hold(message.address, message.text)
            return
        else:
            ids = self.cloud.text(to, message.text)
        self._remember(ids, Sent(message.address, message.text, reply=not message.template))

    def _hold(self, address: str, text: str) -> None:
        held = self.desk.store.hold(self.desk.store.contact(CHANNEL, address).id, text)
        try:
            ids = self.cloud.template(digits(address), self.config.templates[REPLY_WAITING], {})
        except WhatsAppError:
            # nobody told them an answer waits, and the team is told to pass it on: it must not go out on
            # its own as well, whenever they next write
            self.desk.store.unhold(held)
            raise
        self._remember(ids, Sent(address, text, held=held))

    def _remember(self, ids: list[str], sent: Sent) -> None:
        with self._lock:
            for i in filter(None, ids):
                self._sent[i] = sent
                if sent.held:
                    # in the store too: the template's failure may be reported to a process started since
                    self.desk.store.set_meta(TOLD_OF + i, str(sent.held))
            while len(self._sent) > REMEMBERED:
                del self._sent[next(iter(self._sent))]

    def _writes(self, address: str) -> bool:
        """Whether the person wrote within the last day, as far as the store knows: a plain message reaches them."""
        last = self.desk.store.last_from(self.desk.store.contact(CHANNEL, address).id)
        return last is not None and self.desk.clock() - last < WINDOW

    def _lost(self, channel: str, address: str, text: str, why: str) -> None:
        contact = self.desk.store.contact(channel, address)
        self.desk.notify(
            Notice("alert", contact, text=text, reason=f"a message did not go out on WhatsApp ({why}): it is the team's to pass on")
        )

    def _undelivered(self, failure: Failed) -> None:
        if not self._first(f"failed:{failure.id}"):
            return
        with self._lock:
            sent = self._sent.get(failure.id) or self._sent_before(failure)
        late = failure.code == OUT_OF_WINDOW
        if failure.recipient in self.config.team:
            if late and sent.what and self.config.templates.get(TEAM_NOTICE):
                self._tell(failure.recipient, "", sent.what, template=True)
                return
            log.warning("a message to the team's number ending in %s was not delivered: %s", failure.recipient[-4:], failure.why)
            return
        why = explain(failure.code, failure.why)
        if late and sent.reply and sent.text and self.config.templates.get(REPLY_WAITING):
            try:
                self._hold(sent.address, sent.text)
                return
            except WhatsAppError as e:
                why = f"{why}; and the template that says an answer waits did not go out either: {explain(e.code, str(e))}"
        if sent.held and not self.desk.store.unhold(sent.held):
            return  # the template that failed told of an answer that went since, when they wrote: nothing to pass on
        self._lost(CHANNEL, sent.address, sent.text, why)

    def _sent_before(self, failure: Failed) -> Sent:
        """What a failure is about when this process did not send the message: nothing it can quote, unless
        it was the template that told of an answer waiting, whose row the store kept."""
        held = int(self.desk.store.meta(TOLD_OF + failure.id) or 0)
        return Sent(failure.recipient, self.desk.store.held(held) or "", held=held)

    # --- to the team

    def notify(self, notice: Notice) -> None:
        """The desk's operator: a notice goes to each of the team's numbers. The desk recorded it first, so
        one that does not arrive still waits in the queue."""
        text = announce(notice, self.desk.config.team)
        what = " ".join(text.splitlines()[0].split()).rstrip(":")
        for number in self.config.team:
            self._tell(number, text, what)

    def _tell(self, number: str, text: str, what: str = "", template: bool = False) -> None:
        """A line to a team's number. A notice (`what` says what it is about) goes as the `team_notice`
        template when the number has not written in the last day: the notice itself waits in the queue."""
        named = self.config.templates.get(TEAM_NOTICE)
        try:
            if what and named and (template or not self._team_writes(number)):
                self.cloud.template(number, named, {"what": what})
                return
            ids = self.cloud.text(number, text)
            if what and named:
                # should WhatsApp say later that the day had passed, the notice goes again as the template
                self._remember(ids, Sent(number, text, what=what))
        except WhatsAppError as e:
            log.warning("a message to the team's number ending in %s did not go out: %s", number[-4:], e)

    def _team_writes(self, number: str) -> bool:
        last = self.desk.store.touched(f"{CHANNEL}:team:{number}")
        return last is not None and self.desk.clock() - last < WINDOW

    # --- the clock

    def start(self) -> None:
        """Answer what arrived before the process last stopped, and begin the passes over the agenda for the
        messages the desk starts, one every `tick_minutes`."""
        self._replay()

        def loop() -> None:
            while not self._stop.wait(self.config.tick_minutes * 60):
                self.tick()

        self._ticker = threading.Thread(target=loop, daemon=True, name="frontdesk-tick")
        self._ticker.start()

    def tick(self) -> None:
        try:
            out = self.desk.tick()
            if out:
                log.info("the desk started %d message(s)", len(out))
            self.deliver(out)
        except Exception:
            log.exception("a pass over the agenda failed")

    def _replay(self) -> None:
        taken: dict[str, tuple[list[Received], list[int]]] = {}
        for row, sender, body in self.desk.store.inbox(CHANNEL):
            try:
                message = _loaded(body)
            except (ValueError, TypeError, KeyError):
                log.warning("a message kept in the inbox could not be read, and is dropped")
                self.desk.store.inbox_done([row])
                continue
            messages, rows = taken.setdefault(sender, ([], []))
            messages.append(message)
            rows.append(row)
        if taken:
            log.info("answering %d message(s) that arrived before the process last stopped", sum(len(m) for m, _ in taken.values()))
        for sender, (messages, rows) in taken.items():
            with self._lock:
                self._running.add(sender)
            self._do(self._turn, messages, rows)

    def health(self) -> tuple[int, dict]:
        """For whatever watches the process: 200 and what is in flight, or 503 once it is closing."""
        with self._lock:
            state = {"waiting": sum(len(m) for m in self._waiting.values()), "running": self._busy, "closing": self._stop.is_set()}
        return (503 if state["closing"] else 200), state

    def idle(self, timeout: float | None = None) -> bool:
        """Wait until no message waits and no turn runs. False when `timeout` seconds were not enough."""
        with self._lock:
            return self._lock.wait_for(lambda: not self._waiting and not self._busy, timeout)

    def close(self, timeout: float = 60.0) -> bool:
        """Stop the clock and answer what already arrived (Meta was told those messages were received),
        waiting at most `timeout` seconds. A turn still running then is left to end with the process: its
        messages stay in the store's inbox, taken again at the next start. False when time ran out. Closing
        again waits for nothing."""
        if self._stop.is_set():
            return self.idle(0)
        self._stop.set()
        with self._lock:
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
            senders = list(self._waiting)
        for sender in senders:
            self._quiet(sender)
        done = self.idle(timeout)
        if not done:
            with self._lock:
                running = self._busy
            log.warning(
                "closing with %d turn(s) unfinished after %g seconds: their messages are taken again at the next start", running, timeout
            )
        for _ in self._workers:
            self._jobs.put(None)
        if self._ticker:
            self._ticker.join(timeout=5)
        return done


def _stored(message: Received) -> str:
    return json.dumps(asdict(message))


def _loaded(body: str) -> Received:
    d = json.loads(body)
    media = tuple(Media(id=str(m["id"]), media_type=str(m["media_type"]), name=str(m["name"])) for m in d.get("media", []))
    return Received(
        sender=str(d["sender"]),
        id=d.get("id"),
        name=d.get("name"),
        text=str(d.get("text", "")),
        media=media,
        unread=tuple(d.get("unread", [])),
    )


class _Within(io.RawIOBase):
    """A connection read against a deadline: past it, or after `READ_SECONDS` with nothing, the read times out."""

    def __init__(self, connection: socket.socket, seconds: float):
        self._connection = connection
        self._end = time.monotonic() + seconds

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        left = self._end - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request was not all in within the time a request has")
        self._connection.settimeout(min(left, READ_SECONDS))
        return self._connection.recv_into(buffer)


class _Server(ThreadingHTTPServer):
    """One thread for each connection, up to `CONNECTIONS` at once."""

    # http.server asks for SO_REUSEADDR, which is what lets a restart take the port at once. On Windows it
    # also lets a second process listen on a port that has a listener, and each then gets some of the calls
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, address: tuple[str, int], handler, connections: int):
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(connections)
        self._connections = connections
        self._told = float("-inf")

    def server_bind(self) -> None:
        if sys.platform == "win32":
            # the port is this process's alone on every address it listens on: without this, Windows gives a
            # later socket one address of a port that is held on all of them (`--host 0.0.0.0`), and its calls
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            if time.monotonic() - self._told > 60:  # once a minute at most: whoever does this does it a lot
                self._told = time.monotonic()
                log.warning("connections to the webhook are closed unanswered: %d are being served already", self._connections)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def server(channel: WhatsApp, host: str = "127.0.0.1", port: int = 8090) -> ThreadingHTTPServer:
    """The webhook as an HTTP server: Meta's check of the address on GET, its deliveries on POST; and `/health`.
    A connection gets `READ_SECONDS` of silence and `REQUEST_SECONDS` in all, and `CONNECTIONS` are served at once."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "ai-frontdesk"
        sys_version = ""
        timeout = READ_SECONDS

        def setup(self) -> None:
            super().setup()
            self.rfile.close()  # an open one would keep the connection open after it is closed
            self.rfile = io.BufferedReader(_Within(self.connection, REQUEST_SECONDS))

        def do_GET(self) -> None:
            url = urllib.parse.urlsplit(self.path)
            if url.path == HEALTH:
                status, state = channel.health()
                return self._answer(status, json.dumps(state), "application/json")
            if url.path != PATH:
                return self._answer(404)
            challenge = channel.challenge(dict(urllib.parse.parse_qsl(url.query)))
            return self._answer(403) if challenge is None else self._answer(200, challenge)

        def do_POST(self) -> None:
            stated = self.headers.get("Content-Length", "")
            if not stated.isdecimal():
                return self._answer(411)
            length = whole(stated)
            if length is None or length > BODY_LIMIT:  # None: a number of more digits than any length has
                return self._answer(413)
            signature = self.headers.get("X-Hub-Signature-256")
            mine = urllib.parse.urlsplit(self.path).path == PATH
            # read before any answer: a body left unread resets the connection under the client's feet; one that
            # cannot be a delivery is read and not kept
            body = self._body(length, keep=mine and signature is not None)
            if not mine:
                return self._answer(404)
            if signature is None:
                return self._answer(401)
            try:
                status = channel.webhook(body, signature)
            except Exception:
                log.exception("a delivery from Meta could not be read")
                status = 500
            return self._answer(status)

        def _body(self, length: int, keep: bool) -> bytes:
            if keep:
                return self.rfile.read(length)
            while length > 0 and (chunk := self.rfile.read(min(length, 65536))):
                length -= len(chunk)
            return b""

        def _answer(self, status: int, text: str = "", kind: str = "text/plain") -> None:
            data = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:
            # never the query string: Meta's check of the address carries the verify token in it
            log.debug("%s %s", getattr(self, "command", "?"), urllib.parse.urlsplit(getattr(self, "path", "")).path)

    return _Server((host, port), Handler, CONNECTIONS)
