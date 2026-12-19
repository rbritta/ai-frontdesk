"""A model that says what a test tells it to: for testing a deployment, or this harness, without calling one.

    model = ScriptedModel(
        [call("route", subject="information"), call("search_info", query="opening hours")],
        [say("We open at 8:00.")],
    )

Each step is one reply: a list of blocks, a `ModelReply`, an exception to raise, or a function of the request
that returns any of those. The requests the harness made are kept in `requests`, to assert on what it sent."""

from __future__ import annotations

import copy
import itertools

from .config import Prices
from .model import ModelReply, Usage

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
        if not self.steps:
            raise AssertionError("the script is over: the harness asked the model for one more reply than the test wrote")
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
