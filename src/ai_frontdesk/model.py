"""The model, behind one call: `respond(system, tools, messages)`.

The harness owns the loop, so this is all it needs from a provider. The reply's content blocks come back
as plain dicts and go into the transcript untouched, reasoning blocks included: the next request sends them
back exactly as they arrived."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .config import ModelConfig, Prices

# US dollars per million tokens, cache writes at the five-minute rate. List prices on 2026-12-23; a
# deployment on other terms sets [model] prices.
PRICES = {
    "claude-fable-5-2": Prices(input=8.0, output=40.0, cache_read=0.20, cache_write=10.0),
    "claude-opus-5-6": Prices(input=4.0, output=20.0, cache_read=0.20, cache_write=5.0),
    "claude-opus-5-5": Prices(input=4.0, output=20.0, cache_read=0.20, cache_write=5.0),
    "claude-sonnet-5-6": Prices(input=2.0, output=10.0, cache_read=0.10, cache_write=2.50),
    "claude-sonnet-5-5": Prices(input=2.0, output=10.0, cache_read=0.10, cache_write=2.50),
    # for prompts of up to 100K tokens, which a conversation here never passes
    "claude-haiku-5-5": Prices(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
    # the models a fallback can answer with: a turn they served is still costed
    "claude-opus-5": Prices(input=5.0, output=25.0, cache_read=0.50, cache_write=6.25),
    "claude-opus-4-8": Prices(input=5.0, output=25.0, cache_read=0.50, cache_write=6.25),
    "claude-sonnet-5": Prices(input=2.0, output=10.0, cache_read=0.20, cache_write=2.50),
}
# the models whose declined requests the API can retry on another model within the same call
SERVER_FALLBACK = (
    "claude-opus-5-6",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-6",
    "claude-sonnet-5-5",
    "claude-fable-5-1",
    "claude-fable-5-2",
)
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ModelError(RuntimeError):
    """The provider failed or declined: the turn goes to a person."""


class Unanswered(Exception):
    """An error a turn passes on instead of handing the person to the team: a test double's (a script that
    ran out, a recording without the request), which the test or the eval is there to see."""


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def add(self, other: "Usage") -> None:
        self.input += other.input
        self.output += other.output
        self.cache_read += other.cache_read
        self.cache_write += other.cache_write

    def cost(self, prices: Prices | None) -> float:
        if prices is None:
            return 0.0
        tokens = (
            self.input * prices.input
            + self.output * prices.output
            + self.cache_read * prices.cache_read
            + self.cache_write * prices.cache_write
        )
        return tokens / 1_000_000


@dataclass
class ModelReply:
    content: list[dict]
    stop_reason: str = "end_turn"
    usage: Usage = field(default_factory=Usage)
    # the model that wrote this reply: not the one asked for, when a fallback served it
    model: str = ""

    @property
    def text(self) -> str:
        return "\n".join(b["text"] for b in self.content if b.get("type") == "text" and b.get("text", "").strip()).strip()

    @property
    def calls(self) -> list[dict]:
        return [b for b in self.content if b.get("type") == "tool_use"]


class Model(Protocol):
    name: str

    def respond(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelReply: ...

    def prices(self, model: str | None = None) -> Prices | None: ...


def open_model(config: ModelConfig) -> Model:
    """The model a configuration names, from the provider it names."""
    if config.provider == "codex":
        from .codex import CodexModel

        home = config.home if config.home is not None else ".frontdesk/codex"
        return CodexModel(config, home=home, command=config.command or "codex", timeout=config.timeout)
    if config.provider == "claude-agent-sdk":
        from .agent_sdk import AgentSdkModel

        return AgentSdkModel(config, command=config.command or None, timeout=config.timeout)
    return AnthropicModel(config)


def echoable(content: list[dict]) -> list[dict]:
    """A reply's blocks as the next request must send them back. They go back as they came, with one rule
    the API sets: when a declined attempt handed over to another model mid-reply, the reasoning and tool
    calls from before the last handover are left out, and the handover marker stays in place."""
    last = max((i for i, b in enumerate(content) if b.get("type") == "fallback"), default=-1)
    dropped = ("thinking", "redacted_thinking", "tool_use")
    return [b for i, b in enumerate(content) if i >= last or b.get("type") not in dropped]


class AnthropicModel:
    """Claude through the API, with the official SDK. Credentials come from the environment, as the SDK
    resolves them."""

    def __init__(self, config: ModelConfig | None = None, client=None):
        self.config = config or ModelConfig()
        self.name = self.config.name
        if client is None:
            import anthropic

            client = anthropic.Anthropic(timeout=self.config.timeout, max_retries=self.config.retries)
        self._client = client

    def prices(self, model: str | None = None) -> Prices | None:
        if self.config.prices and model in (None, self.name):
            return self.config.prices
        return PRICES.get(model or self.name)

    def respond(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelReply:
        import anthropic

        request = {
            "model": self.name,
            "max_tokens": self.config.max_tokens,
            # two cache points: the tools and the system prompt, which never change within a conversation, and
            # (the top-level marker) the conversation so far, which the next request extends
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "cache_control": {"type": "ephemeral"},
            "tools": tools,
            "messages": messages,
            # reasoning is on by default on the current models; effort is the one control over how much
            "output_config": {"effort": self.config.effort},
        }
        try:
            if self.config.fallbacks and self.name in SERVER_FALLBACK:
                response = self._client.beta.messages.create(**request, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                response = self._client.messages.create(**request)
        except anthropic.APIError as e:
            raise ModelError(f"{type(e).__name__}: {getattr(e, 'message', e)}") from e
        data = response.to_dict(mode="json")
        usage = data.get("usage") or {}
        return ModelReply(
            content=echoable(data.get("content") or []),
            stop_reason=data.get("stop_reason") or "end_turn",
            usage=Usage(
                input=usage.get("input_tokens") or 0,
                output=usage.get("output_tokens") or 0,
                cache_read=usage.get("cache_read_input_tokens") or 0,
                cache_write=usage.get("cache_creation_input_tokens") or 0,
            ),
            model=data.get("model") or self.name,
        )
