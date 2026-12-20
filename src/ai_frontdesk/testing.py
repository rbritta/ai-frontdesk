"""Models that call no one: for testing a deployment, or this harness, without paying for a model.

`ScriptedModel` says what a test tells it to:

    model = ScriptedModel(
        [call("route", subject="information"), call("search_info", query="opening hours")],
        [say("We open at 8:00.")],
    )

Each step is one reply: a list of blocks, a `ModelReply`, an exception to raise, or a function of the request
that returns any of those. The requests the harness made are kept in `requests`, to assert on what it sent.

`RecordedModel` replays what a real model answered: recorded once, by request, into a file you commit."""

from __future__ import annotations

import copy
import hashlib
import itertools
import json
import os
from pathlib import Path

from .config import Prices
from .model import PRICES, Model, ModelReply, Unanswered, Usage

_ids = itertools.count(1)


def say(text: str) -> dict:
    return {"type": "text", "text": text}


def call(name: str, **input) -> dict:
    return {"type": "tool_use", "id": f"toolu_{next(_ids):04d}", "name": name, "input": input}


def thought(signature: str = "sig") -> dict:
    """A reasoning block as the API returns it by default: no text, and a signature to send back untouched."""
    return {"type": "thinking", "thinking": "", "signature": signature}


class ScriptedModel:
    name = "scripted"

    def __init__(self, *steps, usage: Usage | None = None, prices: Prices | None = None):
        self.steps = list(steps)
        self.requests: list[dict] = []
        self.usage = usage or Usage(input=100, output=20)
        self._prices = prices

    def prices(self, model: str | None = None) -> Prices | None:
        return self._prices

    def respond(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelReply:
        request = {"system": system, "tools": copy.deepcopy(tools), "messages": copy.deepcopy(messages)}
        self.requests.append(request)
        well_formed(messages)
        if not self.steps:
            raise ScriptOver("the script is over: the harness asked the model for one more reply than the test wrote")
        step = self.steps.pop(0)
        if callable(step):
            step = step(request)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, ModelReply):
            return step
        blocks = [step] if isinstance(step, dict) else list(step)
        stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
        return ModelReply(content=blocks, stop_reason=stop, usage=copy.copy(self.usage), model=self.name)


class Malformed(Unanswered, AssertionError):
    """The harness sent a sequence of messages the API refuses."""


def well_formed(messages: list[dict]) -> None:
    """Raise `Malformed` for a request the Messages API would refuse: it opens with the person's message; a
    system message follows a user message and is the last, or followed by a reply; a reply follows a user or
    system message; every tool call is answered by the next message, and nothing else is."""
    if not messages or messages[0]["role"] != "user":
        raise Malformed("a request opens with a user message")
    for i, m in enumerate(messages):
        role, before = m["role"], messages[i - 1]["role"] if i else None
        after = messages[i + 1]["role"] if i + 1 < len(messages) else None
        if role == "system" and (before != "user" or after not in (None, "assistant")):
            raise Malformed(f"message {i}: a system message after {before} and before {after}")
        if role == "assistant" and before not in ("user", "system"):
            raise Malformed(f"message {i}: a reply after {before}")
        if role == "user" and before == "user":
            raise Malformed(f"message {i}: two user messages in a row")
        content = m["content"] if isinstance(m["content"], list) else []
        called = {b["id"] for b in content if b.get("type") == "tool_use"}
        if role == "assistant" and called:
            nxt = messages[i + 1] if after else None
            answered = {b.get("tool_use_id") for b in (nxt["content"] if nxt and isinstance(nxt["content"], list) else [])}
            if after is not None and (nxt is None or nxt["role"] != "user" or not called <= answered):
                raise Malformed(f"message {i}: a tool call not answered by the next message")
        if role == "user" and any(b.get("type") == "tool_result" for b in content):
            prev = messages[i - 1]
            asked = {b["id"] for b in (prev["content"] if isinstance(prev["content"], list) else []) if b.get("type") == "tool_use"}
            if prev["role"] != "assistant" or not {b["tool_use_id"] for b in content if b.get("type") == "tool_result"} <= asked:
                raise Malformed(f"message {i}: a tool result with no call before it")


class ScriptOver(Unanswered, AssertionError):
    """The harness asked a scripted model for more replies than the test wrote."""


class NotRecorded(Unanswered, LookupError):
    """Replay was asked for a request the recording does not hold: the case is new, or what the agent sends
    the model changed since (its prompt, its tools, what a search returned). Record again."""


class RecordedModel:
    """A real model's replies, recorded once and replayed by request.

    Given a model, a request the file does not hold is sent to it and its reply saved; given none, such a
    request raises `NotRecorded`. A reply is kept under a hash of everything the model was sent, so the
    whole harness runs for real on every replay, and a change that sends the model the same requests (a
    refactor, a new guard) keeps the recording, while one that sends it anything else voids it.

    `salt` tells apart attempts at the same request, to record how often a model gets a case right."""

    def __init__(
        self,
        cassette: str | os.PathLike,
        model: Model | None = None,
        *,
        name: str | None = None,
        salt: str = "",
        prices: Prices | None = None,
    ):
        if model is None and not name:
            raise ValueError("a replay needs the name of the model that was recorded")
        self.path = Path(cassette)
        self.inner = model
        # what the recorded model's tokens cost on the path the recording took: a replay has no model to ask
        self.listed = prices
        self.name: str = model.name if model is not None else (name or "")
        self.salt = salt
        self.replies = self._read()
        self.recorded = 0

    def prices(self, model: str | None = None) -> Prices | None:
        if self.inner is not None:
            return self.inner.prices(model)
        return self.listed if self.listed is not None and model in (None, self.name) else PRICES.get(model or self.name)

    def key(self, system: str, tools: list[dict], messages: list[dict]) -> str:
        asked = {"model": self.name, "salt": self.salt, "system": system, "tools": tools, "messages": messages}
        return hashlib.sha256(json.dumps(asked, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:32]

    def respond(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelReply:
        key = self.key(system, tools, messages)
        entry = self.replies.get(key)
        if entry is None:
            if self.inner is None:
                raise NotRecorded(f"{self.path.name} holds no reply of {self.name} to this request ({key}): {_asked(messages)!r}")
            reply = self.inner.respond(system=system, tools=tools, messages=messages)
            entry = {
                # for whoever reads the diff: the hash is the key, this is only what it was about
                "asked": _asked(messages),
                "content": reply.content,
                "stop_reason": reply.stop_reason,
                "model": reply.model,
                "usage": [reply.usage.input, reply.usage.output, reply.usage.cache_read, reply.usage.cache_write],
            }
            # as the file will hold it, keys in order: the run that records gets the reply a replay gets, so
            # what a tool makes of it, and the request after, are the same both times
            entry = json.loads(json.dumps(entry, sort_keys=True))
            self._save(key, entry)
        return ModelReply(
            content=copy.deepcopy(entry["content"]), stop_reason=entry["stop_reason"], usage=Usage(*entry["usage"]), model=entry["model"]
        )

    def _read(self) -> dict:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))["replies"]

    def _save(self, key: str, entry: dict) -> None:
        # read again before writing, so two recordings into one file keep each other's replies
        self.replies = {**self._read(), **self.replies, key: entry}
        self.recorded += 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        # sorted, one reply per key, ASCII only: a new recording reads as a diff, on any machine
        temp.write_text(json.dumps({"replies": self.replies}, sort_keys=True, indent=1) + "\n", encoding="utf-8", newline="\n")
        os.replace(temp, self.path)


def _asked(messages: list[dict]) -> str:
    """The last thing a person or a tool said in a request, shortened."""
    for message in reversed(messages):
        if message["role"] != "user":
            continue
        content = message["content"]
        if isinstance(content, str):
            return content[:100]
        texts = [b.get("text") or str(b.get("content", "")) for b in content]
        return " | ".join(texts)[:100]
    return ""
