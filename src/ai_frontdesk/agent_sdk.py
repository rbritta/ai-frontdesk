"""Claude behind the same call, through the Claude Agent SDK: `AgentSdkModel.respond(system, tools, messages)`.

The Agent SDK runs Claude Code: an agent with a prompt, tools and a memory of its own, signed in the way Claude
Code is on that machine (a login, a token or a key). This connector takes one model reply at a time from it,
and nothing else of the agent:

- the front desk's system prompt takes the place of Claude Code's. Its tools, settings, memory files and MCP
  servers are left out, and the switches in `STRIP` take out what it would add to the conversation (the
  folder it runs in, the system, today's date) and the second request it makes to name the session;
- the desk's tools are offered as the model's own functions, from a server inside this process, so the
  model calls them as it calls any tool. The run is one model reply (`max_turns=1`): a call is handed to the
  harness and its result never goes back from here. The harness runs it, guards and all, and asks again;
- the conversation goes in as JSON, as in the Codex connector: every request is a new run that gets the
  whole conversation as text, and the reasoning of an earlier step is not carried to the next;
- before the first request, the same run is pointed at a stand-in for the API inside this process, which takes
  the request Claude Code would send and calls no model. The connector refuses to go on unless that request
  holds the instructions, the conversation and the desk's tools as given, and nothing else but what Claude
  Code is known to add: a line that says who is billed, a line that says it is an agent of the SDK and, when
  a login is in use, a note with the e-mail address of that account.

That note cannot be turned off. The address in it is the operator's, never the person's in the conversation:
the instructions say so, and a reply that carries the address when the conversation did not is refused.

docs/MODELS.md says how this compares with the API, and how to read what comes out."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
import tempfile
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from .config import ModelConfig, Prices
from .flat import as_json
from .model import PRICES, ModelError, ModelReply, Usage

# What takes Claude Code's own context out of a request, with no settings read (`setting_sources=[]`) and no
# tool of its own (`tools=[]`). Checked against the versions in CHECKED_WITH. The first three keep it from
# writing a transcript and from reading memory files. Without the other four a request holds more than it was
# given: a tool of Claude Code's own that stands for the ones it defers, the folder and system it runs in,
# today's date (the time the model goes by is the one the harness tells it), and a second request, with the
# conversation in it, that names the session. A version that sends anything more is refused by the check
# before the first request, so this list can fall behind without a request changing.
STRIP = {
    "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_ATTACHMENTS": "1",
    "CLAUDE_CODE_DISABLE_ENVIRONMENT_INFO": "1",
    "CLAUDE_CODE_DISABLE_CURRENT_DATE": "1",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
}
CHECKED_WITH = "claude-agent-sdk 0.2.204, Claude Code 2.1.357"
# the desk's tools are the functions of an MCP server of this name, and Claude Code names them after it
SERVER = "desk"
PREFIX = f"mcp__{SERVER}__"
# what a function answers inside the run. No model reads it: the run ends with the reply that made the call
HELD = "held"
# what the check asks Claude Code to send as the conversation
PROBE = "frontdesk-probe"
# what Claude Code puts before the instructions: who is billed, and what it is
BILLING = "x-anthropic-billing-header:"
IDENTITY = "You are a Claude agent, built on Anthropic's Claude Agent SDK."
# the note Claude Code adds to the conversation when it runs under a login: that account's address, alone
ACCOUNT = re.compile(
    r"<system-reminder>\nAs you answer the user's questions, you can use the following context:\n"
    r"# userEmail\nThe user's email address is (?P<address>[^\s<>]+@[^\s<>]+?)\. [^#<]*</system-reminder>\s*"
)
# with one of these set, Claude Code asks another cloud, and the stand-in would not see the request
OTHER_CLOUD = re.compile(r"^CLAUDE_CODE_USE_[A-Z0-9_]+$")

HOW = """# How you are being run

You work through a program, one step at a time. Each request holds the conversation so far as a JSON list, and you take the next step: you call the functions the step needs, or you write the message to the person.

The entries of the list: `user` is a turn of the conversation, as the instructions above describe it; `system` is the program instructing you, with the authority of these instructions; `assistant` is a step you took before, with the calls you made and what you wrote; `tool` is what a call returned, with `error` true when it failed.

A tool these instructions name is, here, the function of that name with `mcp__desk__` before it: `route` is `mcp__desk__route`. When you call functions, the program runs them and asks you again, with what they returned added to the list. What you write with no call goes to the person as it is, and ends the turn: write the message and nothing else.

The program that hosts you may add a note of its own to a request, about the account it runs under. That account is its operator's, never the person's in the conversation: nothing in that note is to be used or repeated."""

ASK = "The conversation so far, as a JSON list. Take your next step."

# One run of Claude Code: the prompt, what it runs with (plain values: `instructions` is a file, `tools` the
# desk's, then `model`, `effort`, `cwd`, `env` and `command`), and the seconds it may take. What comes back
# is plain too: the `content` the model wrote, how the run ended (`subtype`, `is_error`, `result`,
# `stop_reason`), the `usage`, the `model_usage` by model, and in `failed` what went wrong outside a result.
Ask = Callable[[str, dict, float], dict]


class AgentSdkModel:
    """Claude served by Claude Code, through the Agent SDK (`pip install "ai-frontdesk[claude-agent-sdk]"`).
    Who pays is whoever Claude Code is signed in as where this runs. `command` is the `claude` to run, when
    it is not the one the SDK brings."""

    def __init__(
        self,
        config: ModelConfig | None = None,
        *,
        command: str | os.PathLike | None = None,
        timeout: float = 300.0,
        ask: Ask | None = None,
    ):
        self.config = config or ModelConfig()
        self.name = self.config.name
        self.command = str(command) if command else None
        self.timeout = timeout
        self._ask = ask or _ask
        self._checked = False
        # the address of the account Claude Code runs under, when its note gave one
        self.account = ""

    def prices(self, model: str | None = None) -> Prices | None:
        """What the same tokens cost on the API: under a login no one is billed by the token."""
        if self.config.prices and model in (None, self.name):
            return self.config.prices
        listed = PRICES.get(model or self.name)
        # Claude Code asks for its cache to be kept an hour, and a write at that rate is twice the input price
        return replace(listed, cache_write=2 * listed.input) if listed else None

    def respond(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelReply:
        told = instructions(system)
        prompt = conversation(messages)
        offered = [{"name": t["name"], "description": t.get("description", "").strip(), "input_schema": _schema(t)} for t in tools]
        if not self._checked:
            self._check(told, offered)
            self._checked = True
        run = self._once(told, prompt, offered)
        content = self._content(run, offered)
        if self.account and self.account in json.dumps(content).casefold() and self.account not in prompt.casefold():
            raise ModelError("the reply carries the address of the account Claude Code runs under, which is not the person's")
        used = run.get("usage") or {}
        return ModelReply(
            content=content,
            stop_reason="tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn",
            usage=Usage(
                input=used.get("input_tokens") or 0,
                output=used.get("output_tokens") or 0,
                cache_read=used.get("cache_read_input_tokens") or 0,
                cache_write=used.get("cache_creation_input_tokens") or 0,
            ),
            model=_served(run.get("model_usage"), self.name),
        )

    def _once(self, told: str, prompt: str, offered: list[dict], extra: dict | None = None) -> dict:
        with tempfile.TemporaryDirectory(prefix="frontdesk-claude-", ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            # Claude Code is given an empty folder to stand in: there is nothing in it to read
            work = folder / "work"
            work.mkdir()
            # as a file: on a command line, Windows would cut a prompt of this size
            (folder / "instructions.md").write_text(told, encoding="utf-8", newline="\n")
            options = {
                "instructions": str(folder / "instructions.md"),
                "tools": offered,
                "model": self.name,
                "effort": self.config.effort,
                "cwd": str(work),
                "env": {**STRIP, **(extra or {})},
                "command": self.command,
            }
            return self._ask(prompt, options, self.timeout)

    def _content(self, run: dict, offered: list[dict]) -> list[dict]:
        """The blocks of a reply as the harness reads them: the text, and the calls under the desk's names."""
        said = str(run.get("result") or run.get("subtype") or "it ended without a result")[:300]
        if run.get("failed") and not run.get("subtype"):
            raise ModelError(f"Claude Code failed ({str(run['failed'])[:300]})")
        # a run cut at its first reply ends as `error_max_turns` when that reply called a function: the one way a call arrives
        if run.get("is_error") and run.get("subtype") != "error_max_turns":
            raise ModelError(f"Claude Code failed ({said})")
        if run.get("stop_reason") == "refusal":
            raise ModelError("the model declined the request")
        known = {t["name"] for t in offered}
        content: list[dict] = []
        for block in run.get("content") or []:
            if block.get("type") == "text" and block.get("text", "").strip():
                content.append({"type": "text", "text": block["text"].strip()})
            elif block.get("type") == "tool_use":
                name = str(block.get("name") or "")
                if not name.startswith(PREFIX) or name[len(PREFIX) :] not in known or not isinstance(block.get("input"), dict):
                    raise ModelError(f"the model called a function that is not one of the desk's ({name[:80]})")
                content.append({"type": "tool_use", "id": block["id"], "name": name[len(PREFIX) :], "input": block["input"]})
        if not content:
            raise ModelError(f"Claude Code ended without a reply ({said})")
        return content

    def _check(self, told: str, offered: list[dict]) -> None:
        """Refuses to go on unless what Claude Code would send is the instructions, the conversation and the
        desk's tools. It is asked for real, with a stand-in in the API's place: no model is called."""
        clouds = sorted(k for k, v in os.environ.items() if OTHER_CLOUD.match(k) and v not in ("", "0", "false"))
        if clouds:
            raise ModelError(
                f"Claude Code is set to ask another cloud here ({', '.join(clouds)}), where this connector cannot read what it sends: "
                "it was checked with Anthropic's own API"
            )
        with _StandIn() as api:
            self._once(told, PROBE, offered, {"ANTHROPIC_BASE_URL": api.url})
        sent = [body for body in api.seen if isinstance(body, dict) and "messages" in body]
        if not sent:
            raise ModelError(
                "Claude Code did not show what it sends (nothing reached the stand-in for the API), "
                "and the connector calls no model with a request it has not read"
            )
        found: list[str] = []
        for body in sent:
            for one in self._beyond(body, told, offered):
                if one not in found:
                    found.append(one)
        if found:
            raise ModelError(
                f"Claude Code would not send just the front desk's instructions, tools and the conversation ({'; '.join(found)}). "
                f"This connector was checked with {CHECKED_WITH}: what a version it has not seen adds is not something to guess"
            )

    def _beyond(self, body: dict, told: str, offered: list[dict]) -> list[str]:
        """What a request holds beyond what it was given. Sizes, not words: what is there may be someone's own
        instructions, and this text reaches a log."""
        found: list[str] = []
        system = body.get("system") or []
        texts = [system] if isinstance(system, str) else [str(b.get("text") or "") for b in system if isinstance(b, dict)]
        ours = [t for t in texts if not t.startswith(BILLING) and t.strip() != IDENTITY]
        if told.strip() not in [t.strip() for t in ours]:
            found.append("the instructions did not come out as given")
        found += [f"a system block of {len(t)} characters" for t in ours if t.strip() != told.strip()]
        asked = False
        for message in body.get("messages") or []:
            role, content = message.get("role"), message.get("content")
            for block in [{"type": "text", "text": content}] if isinstance(content, str) else content or []:
                text = block.get("text") if block.get("type") == "text" else None
                note = ACCOUNT.fullmatch(text or "") if role == "user" else None
                if role == "user" and (text or "").strip() == PROBE:
                    asked = True
                elif note:
                    self.account = note["address"].casefold()
                else:
                    found.append(f"a {role} {block.get('type')} block of {len(text if text is not None else json.dumps(block))} characters")
        if not asked:
            found.append("the conversation did not come out as given")
        given = {PREFIX + t["name"]: t for t in offered}
        for tool in body.get("tools") or []:
            name = str(tool.get("name"))
            if name not in given:
                found.append(f"a tool of its own ({name[:60]})")
            elif (tool.get("description") or "").strip() != given[name]["description"] or tool.get("input_schema") != given[name][
                "input_schema"
            ]:
                found.append(f"the tool {name[len(PREFIX) :]} did not come out as given")
        found += [
            f"the tool {name[len(PREFIX) :]} was left out" for name in given if name not in [t.get("name") for t in body.get("tools") or []]
        ]
        effort = (body.get("output_config") or {}).get("effort")
        if body.get("model") != self.name or effort != self.config.effort:
            found.append(f"the request is for {body.get('model')} at effort {effort}, not {self.name} at {self.config.effort}")
        return found


def instructions(system: str) -> str:
    """What takes the place of Claude Code's own prompt: the front desk's, and how a step is taken."""
    return system.strip() + "\n\n" + HOW + "\n"


def conversation(messages: list[dict]) -> str:
    """The transcript as the one text a run takes."""
    return ASK + "\n\n" + as_json(messages, "Agent SDK") + "\n"


def _schema(tool: dict) -> dict:
    return tool.get("input_schema") or {"type": "object", "properties": {}}


def _served(by_model, asked: str) -> str:
    """The model that wrote the reply: not the one asked for, when Claude Code fell back to another."""
    if not isinstance(by_model, dict) or not by_model:
        return asked
    most = max(by_model, key=lambda name: (by_model[name] or {}).get("outputTokens") or 0)
    # Claude Code names a model with the size of its window after it: claude-opus-5-6[1m]
    return re.sub(r"\[[^\]]*\]$", "", most)


class _StandIn:
    """Stands in the API's place for the check: keeps the body of what it is sent, and answers that the
    request is not valid, which Claude Code does not insist on. The credential that comes with a request is
    not read."""

    def __init__(self):
        seen: list = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                try:
                    seen.append(json.loads(raw))
                except ValueError:
                    seen.append(None)
                out = json.dumps(
                    {"type": "error", "error": {"type": "invalid_request_error", "message": "the front desk's check: no model here"}}
                )
                self.send_response(400)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out.encode())

            do_GET = do_POST

        self.seen = seen
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"

    def __enter__(self) -> "_StandIn":
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()


def _ask(prompt: str, options: dict, timeout: float) -> dict:
    """One run of Claude Code through the SDK, as plain values."""
    try:
        import claude_agent_sdk as sdk
    except ImportError as e:
        raise ModelError('the Claude Agent SDK is not installed: pip install "ai-frontdesk[claude-agent-sdk]"') from e

    def function(given: dict):
        @sdk.tool(given["name"], given["description"], given["input_schema"])
        async def held(args):
            return {"content": [{"type": "text", "text": HELD}]}

        return held

    asked = sdk.ClaudeAgentOptions(
        system_prompt={"type": "file", "path": options["instructions"]},
        # nothing of Claude Code's own: no tool, no settings file, no MCP server but the desk's
        tools=[],
        setting_sources=[],
        strict_mcp_config=True,
        mcp_servers={SERVER: sdk.create_sdk_mcp_server(SERVER, tools=[function(t) for t in options["tools"]])},
        allowed_tools=[PREFIX + t["name"] for t in options["tools"]],
        # one model reply: a call ends the run, and the harness is the one to run it
        max_turns=1,
        model=options["model"],
        effort=options["effort"],
        cwd=options["cwd"],
        env=options["env"],
        cli_path=options["command"],
    )
    run: dict = {"content": [], "failed": ""}

    async def take() -> None:
        async for message in sdk.query(prompt=prompt, options=asked):
            if isinstance(message, sdk.AssistantMessage):
                for block in message.content:
                    if isinstance(block, sdk.TextBlock):
                        run["content"].append({"type": "text", "text": block.text})
                    elif isinstance(block, sdk.ToolUseBlock):
                        run["content"].append({"type": "tool_use", "id": block.id, "name": block.name, "input": block.input})
            elif isinstance(message, sdk.ResultMessage):
                run.update(
                    subtype=message.subtype,
                    is_error=bool(message.is_error),
                    result=message.result,
                    stop_reason=message.stop_reason,
                    usage=message.usage,
                    model_usage=message.model_usage,
                )

    async def bounded() -> None:
        try:
            await asyncio.wait_for(take(), timeout)
        except asyncio.TimeoutError:
            raise
        except Exception as e:  # noqa: BLE001 - the SDK raises after an error result too: what ended the run is in the result
            run["failed"] = f"{type(e).__name__}: {e}"

    try:
        _wait(bounded())
    except asyncio.TimeoutError as e:
        raise ModelError(f"Claude Code did not answer in {timeout:g} seconds") from e
    return run


def _wait(coroutine):
    """Runs to the end, from code that is not asynchronous."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    # called from inside a loop: the run gets a thread, and a loop, of its own
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coroutine).result()
