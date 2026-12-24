"""The Anthropic adapter against a stub of the Messages API on 127.0.0.1: the real SDK, no model."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic
import pytest

from ai_frontdesk import AnthropicModel, ModelError, ModelReply, Usage
from ai_frontdesk.config import ModelConfig, Prices
from ai_frontdesk.model import FALLBACK_BETA, PRICES, echoable

THINKING = {"type": "thinking", "thinking": "", "signature": "c2lnbmF0dXJl"}
TOOL_USE = {"type": "tool_use", "id": "toolu_01", "name": "route", "input": {"subject": "information"}}
TEXT = {"type": "text", "text": "We open at 8:00."}


def message(content: list[dict], stop_reason: str = "end_turn", model: str = "claude-opus-5-6", **usage) -> dict:
    return {
        "id": "msg_01",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 12, "output_tokens": 7, **usage},
    }


class Api:
    """What the stub answers next, and what it was sent."""

    def __init__(self):
        self.answers: list[tuple[int, dict]] = []
        self.requests: list[dict] = []

    def answer(self, body: dict, status: int = 200) -> None:
        self.answers.append((status, body))


@pytest.fixture
def api():
    state = Api()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            state.requests.append({"path": self.path, "beta": self.headers.get("anthropic-beta"), "body": body})
            status, answer = state.answers.pop(0)
            data = json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    client = anthropic.Anthropic(api_key="test-key", base_url=f"http://127.0.0.1:{server.server_address[1]}", max_retries=0)
    state.client = client
    yield state
    client.close()
    server.shutdown()
    server.server_close()
    thread.join()


TOOLS = [
    {
        "name": "route",
        "description": "d",
        "strict": True,
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    }
]
MESSAGES = [{"role": "user", "content": [{"type": "text", "text": "hours?"}]}, {"role": "system", "content": "Now: Monday."}]


def test_the_request_the_harness_sends(api):
    api.answer(message([THINKING, TOOL_USE], "tool_use", cache_read_input_tokens=300, cache_creation_input_tokens=40))
    model = AnthropicModel(ModelConfig(effort="low", max_tokens=1024), client=api.client)
    reply = model.respond(system="You are the front desk.", tools=TOOLS, messages=MESSAGES)

    (request,) = api.requests
    body = request["body"]
    assert request["path"].startswith("/v1/messages")
    assert body["model"] == "claude-opus-5-6" and body["max_tokens"] == 1024
    assert body["system"] == [{"type": "text", "text": "You are the front desk.", "cache_control": {"type": "ephemeral"}}]
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["output_config"] == {"effort": "low"}
    assert body["tools"] == TOOLS and body["messages"] == MESSAGES
    assert "thinking" not in body and "tool_choice" not in body and "temperature" not in body
    assert FALLBACK_BETA in request["beta"] and body["fallbacks"] == "default"

    assert reply.content == [THINKING, TOOL_USE], "blocks come back as they arrived, to go back unchanged"
    assert reply.stop_reason == "tool_use" and reply.model == "claude-opus-5-6"
    assert reply.usage == Usage(input=12, output=7, cache_read=300, cache_write=40)
    assert reply.calls == [TOOL_USE] and reply.text == ""


@pytest.mark.parametrize("name", ["claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"])
def test_the_models_that_can_decline_are_asked_for_with_a_fallback_and_have_a_price(api, name):
    api.answer(message([TEXT], model=name))
    model = AnthropicModel(ModelConfig(name=name), client=api.client)
    model.respond(system="s", tools=TOOLS, messages=MESSAGES)
    (request,) = api.requests
    assert request["body"]["model"] == name and request["body"]["fallbacks"] == "default" and FALLBACK_BETA in request["beta"]
    assert model.prices() is not None


@pytest.mark.parametrize("config", [ModelConfig(name="claude-haiku-5-5"), ModelConfig(fallbacks=False)])
def test_no_fallback_is_asked_of_a_model_without_one_or_when_turned_off(api, config):
    api.answer(message([TEXT], model=config.name))
    reply = AnthropicModel(config, client=api.client).respond(system="s", tools=TOOLS, messages=MESSAGES)
    (request,) = api.requests
    assert "fallbacks" not in request["body"] and FALLBACK_BETA not in (request["beta"] or "")
    assert reply.text == "We open at 8:00." and reply.usage == Usage(input=12, output=7)


def test_a_reply_another_model_served_names_that_model(api):
    fallback = {"type": "fallback", "from": {"model": "claude-opus-5-6"}, "to": {"model": "claude-opus-4-8"}}
    api.answer(message([THINKING, fallback, TEXT], model="claude-opus-4-8"))
    model = AnthropicModel(client=api.client)
    reply = model.respond(system="s", tools=TOOLS, messages=MESSAGES)
    assert reply.model == "claude-opus-4-8"
    assert [b["type"] for b in reply.content] == ["fallback", "text"], "reasoning from before the handover is not sent back"
    assert model.prices(reply.model) == PRICES["claude-opus-4-8"]


def test_a_declined_request_is_a_reply_not_an_error(api):
    api.answer(message([], "refusal"))
    reply = AnthropicModel(client=api.client).respond(system="s", tools=TOOLS, messages=MESSAGES)
    assert reply.stop_reason == "refusal" and reply.content == [] and reply.text == ""


def test_a_model_request_is_a_span_of_the_sdks_under_the_turns_and_carries_no_content(api):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    spans = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(spans))
    api.answer(message([{"type": "text", "text": "We open at 8:00."}]))
    model = AnthropicModel(client=api.client.with_options(open_telemetry={"tracer_provider": provider}))
    with provider.get_tracer("test").start_as_current_span("frontdesk.turn"):
        model.respond(system="Be brief about the opening times.", tools=TOOLS, messages=MESSAGES)
    request, turn = spans.get_finished_spans()
    assert request.name == "anthropic.messages.create" and request.parent.span_id == turn.context.span_id
    assert request.attributes["gen_ai.usage.input_tokens"] == 12 and request.attributes["gen_ai.request.model"] == "claude-opus-5-6"
    said = json.dumps(dict(request.attributes), default=str)
    assert "hours?" not in said and "opening times" not in said and "8:00" not in said, (
        "metadata only, unless the application asks for more"
    )


def test_an_api_error_is_a_model_error(api):
    api.answer({"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}, status=429)
    with pytest.raises(ModelError, match="RateLimitError.*slow down"):
        AnthropicModel(client=api.client).respond(system="s", tools=TOOLS, messages=MESSAGES)


def test_an_unreachable_api_is_a_model_error(hangup):
    with anthropic.Anthropic(api_key="test-key", base_url=hangup, max_retries=0, timeout=2) as client:
        with pytest.raises(ModelError, match="APIConnectionError|APITimeoutError"):
            AnthropicModel(client=client).respond(system="s", tools=TOOLS, messages=MESSAGES)


def test_what_is_sent_back_after_a_handover():
    before = [THINKING, TOOL_USE, {"type": "text", "text": "partial"}]
    handover = {"type": "fallback"}
    assert echoable([THINKING, TOOL_USE, TEXT]) == [THINKING, TOOL_USE, TEXT]
    assert echoable([*before, handover, THINKING, TEXT]) == [{"type": "text", "text": "partial"}, handover, THINKING, TEXT]
    assert echoable([]) == []


def test_prices_are_the_list_ones_unless_the_deployment_sets_its_own():
    assert AnthropicModel(client=object()).prices() == PRICES["claude-opus-5-6"]
    assert AnthropicModel(ModelConfig(name="claude-haiku-5-5"), client=object()).prices() == PRICES["claude-haiku-5-5"]
    assert AnthropicModel(ModelConfig(name="some-future-model"), client=object()).prices() is None
    own = Prices(input=1, output=2, cache_read=3, cache_write=4)
    model = AnthropicModel(ModelConfig(prices=own), client=object())
    assert model.prices() == own and model.prices("claude-opus-5-6") == own
    assert model.prices("claude-opus-4-8") == PRICES["claude-opus-4-8"], "a fallback's turn is costed at that model's price"


def test_usage_adds_up_and_costs():
    usage = Usage(input=1_000_000, output=100_000)
    usage.add(Usage(input=0, output=0, cache_read=2_000_000, cache_write=10_000))
    assert usage == Usage(input=1_000_000, output=100_000, cache_read=2_000_000, cache_write=10_000)
    assert usage.cost(PRICES["claude-opus-5-6"]) == pytest.approx(4.0 + 2.0 + 0.4 + 0.05)
    assert usage.cost(PRICES["claude-sonnet-5-6"]) == pytest.approx(2.0 + 1.0 + 0.2 + 0.025)
    assert usage.cost(None) == 0.0


def test_a_replys_text_skips_what_is_not_text():
    reply = ModelReply(
        content=[THINKING, {"type": "text", "text": " "}, {"type": "text", "text": "One."}, TOOL_USE, {"type": "text", "text": "Two. "}]
    )
    assert reply.text == "One.\nTwo."


def test_the_client_waits_and_retries_as_configured(monkeypatch):
    made = {}
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: made.update(kwargs) or object())
    AnthropicModel(ModelConfig(timeout=20.0, retries=0))
    assert made == {"timeout": 20.0, "max_retries": 0}
