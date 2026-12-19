"""A GPT model behind the same call, through the Codex CLI: `CodexModel.respond(system, tools, messages)`.

`codex exec` is a coding agent, not a model endpoint: it brings a prompt and tools of its own, and whatever
the user's Codex folder holds (an AGENTS.md, skills, plugins). This connector uses it as a model and nothing
else:

- Codex runs with a folder of its own (`home`), logged in there, so nothing personal is in the request;
- the front desk's system prompt takes the place of Codex's, and the options in `STRIP` take the rest of
  Codex's own context out, and its tools down to the few in `OFFERED`, which reach nothing;
- the conversation goes in as JSON, and the reply comes back as JSON whose shape a schema sets: the tools to
  call, or the message to the person. The harness runs the tools, as it does for any model;
- before the first request, `codex debug prompt-input` renders what Codex would send, without calling a
  model, and the connector refuses to go on if that holds anything but the instructions and the conversation,
  or offers the model a tool that is not in those lists.

It is not the model's own tool calling. Every request is a new process that gets the whole conversation as
text, and the reasoning of an earlier step is not carried to the next. Codex's `exec` cannot be turned off for
the models that route every tool through it, so a model may run it on its way to an answer: it finds none of
the front desk's tools there. A reply in which anything else of Codex's ran is an error. The connector is
here to run the same cases on another vendor's models; docs/MODELS.md says how to read what comes out."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Callable, Sequence

from .config import ModelConfig, Prices
from .model import ModelError, ModelReply, Usage

# What takes Codex's own context out of a request, in a folder that holds nothing. Checked against Codex CLI
# 0.179: each one changes what `codex debug prompt-input` renders, but for the web search, a tool the service
# runs and the rendering does not show, which its documented setting removes. A version that renders anything
# more is refused by the check before the first request, so this list can fall behind without a request changing.
STRIP = (
    *("-c", "include_permissions_instructions=false"),
    *("-c", "include_environment_context=false"),
    *("-c", "agents.enabled=false"),
    *("-c", "skills.include_instructions=false"),
    *("-c", "skills.bundled.enabled=false"),
    *("-c", 'web_search="disabled"'),
    *("--disable", "shell_tool"),
    *("--disable", "view_image"),
    *("--disable", "sleep_tool"),
    *("--disable", "deferred_tool_world_state"),
    # the clock goes to a list of tools to look up, which the line above no longer sends: the time the
    # model goes by is the one the harness tells it
    *("--enable", "defer_current_time_tool"),
)
# What Codex still offers the model after that: a cell that runs JavaScript, waiting on one, and two ways to
# write to a user who is not there. And what the cell reaches: a patch tool, in a folder that is empty and
# read-only, and the resources of MCP servers, of which there are none.
OFFERED = ("exec", "wait", "request_user_input_async", "send_message_to_user_async")
REACHED = ("apply_patch", "list_mcp_resource_templates", "list_mcp_resources", "read_mcp_resource")
# the ones a model may have run on its way to an answer; a reply in which any other ran is refused
TOLERATED = ("exec", "wait")
# what the check asks Codex to render as the conversation
PROBE = "frontdesk-probe"
# the items of a Codex turn that are a model answering
ANSWERING = ("agent_message", "reasoning")

HOW = """# How you are being run

You answer through a program, one step at a time. Each request holds the conversation so far as a JSON list, and your reply is one JSON object, your next step:

- to call tools, list the calls in `calls`, in the order to run them, and leave `message` empty. The program runs them, and the next request holds what they returned;
- to write to the person, put the text in `message` and leave `calls` empty. That ends the turn.

In the `input` of a call, a property you have no value for is null.

The entries of the list: `user` is a turn of the conversation, as the instructions above describe it; `system` is the program instructing you, with the authority of these instructions; `assistant` is a step you took before; `tool` is what a call returned, with `error` true when it failed.

The tools of this job are the ones below, and listing them in `calls` is the only way to use them: they are not functions, and `exec` cannot reach them. Whatever else you are offered here (`exec`, running code, reading or changing files, a clock, asking a user) belongs to the program that hosts you. Leave it unused: a reply that used any of it is thrown away."""

ASK = "The conversation so far, as a JSON list. Reply with your next step."

# the command, what goes to its stdin, its environment, the folder it runs in, the seconds it may take:
# what it exited with, its stdout, its stderr
Run = Callable[[list, str, dict, str, float], tuple]


class CodexModel:
    """A model served by the Codex CLI. `home` is the folder Codex keeps its login in: one made for this,
    never your own `~/.codex`, whose contents would be sent along. Log in there once
    (`CODEX_HOME=<home> codex login`), or give `CODEX_API_KEY` in the environment."""

    def __init__(
        self,
        config: ModelConfig,
        *,
        home: str | os.PathLike,
        command: str | Sequence[str] = "codex",
        timeout: float = 300.0,
        run: Run | None = None,
    ):
        self.config = config
        self.name = config.name
        self.home = Path(home)
        self.command = [command] if isinstance(command, str) else list(command)
        self.timeout = timeout
        self._run = run or _run
        self._checked = False

    def prices(self, model: str | None = None) -> Prices | None:
        # no list price is assumed: a Codex login is billed by plan, and a key by what [model] prices says
        return self.config.prices if model in (None, self.name) else None

    def respond(self, *, system: str, tools: list[dict], messages: list[dict]) -> ModelReply:
        self.home.mkdir(parents=True, exist_ok=True)
        told = instructions(system, tools)
        with tempfile.TemporaryDirectory(prefix="frontdesk-codex-", ignore_cleanup_errors=True) as tmp:
            folder = Path(tmp)
            # Codex is given an empty folder to stand in: there is nothing in it to read
            work = folder / "work"
            work.mkdir()
            (folder / "instructions.md").write_text(told, encoding="utf-8", newline="\n")
            (folder / "answer.schema.json").write_text(json.dumps(answer_schema(tools)), encoding="utf-8")
            answer = folder / "answer.json"
            options = [
                *("-c", f"model_instructions_file={_quoted(folder / 'instructions.md')}"),
                *("-c", f"model_reasoning_effort={json.dumps(self.config.effort)}"),
                # there is no one to ask, and nothing it is allowed to do
                *("-c", 'approval_policy="never"'),
                *STRIP,
            ]
            if not self._checked:
                self._check(options, work, told)
                self._checked = True
            args = [
                *self.command,
                "exec",
                "--json",
                # nothing of the run is kept in the folder, and nothing in it is read as configuration
                "--ephemeral",
                "--ignore-user-config",
                "--ignore-rules",
                "--skip-git-repo-check",
                *("--sandbox", "read-only"),
                *("--cd", str(work)),
                *("--model", self.name),
                *options,
                *("--output-schema", str(folder / "answer.schema.json")),
                *("--output-last-message", str(answer)),
                "-",
            ]
            code, out, err = self._run(args, conversation(messages), self._env(), str(work), self.timeout)
            written = answer.read_text(encoding="utf-8") if answer.is_file() else ""
        turn = _turn(out)
        if code != 0 or turn["failed"]:
            raise ModelError(f"Codex failed ({turn['failed'] or _last(err) or f'exit {code}'})")
        if turn["other"]:
            raise ModelError(f"the model used what Codex offers ({', '.join(turn['other'])}) instead of answering")
        content = _blocks(written or turn["said"])
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        return ModelReply(content=content, stop_reason=stop, usage=turn["usage"], model=self.name)

    def _env(self) -> dict:
        return {**os.environ, "CODEX_HOME": str(self.home)}

    def _check(self, options: list, work: Path, told: str) -> None:
        """Refuses to go on unless what Codex would send is the instructions and the conversation, and the
        tools it offers are the ones known to reach nothing. Codex renders the request without calling a model."""
        args = [*self.command, "debug", "prompt-input", *("-c", f"model={json.dumps(self.name)}"), *options, PROBE]
        code, out, err = self._run(args, "", self._env(), str(work), self.timeout)
        try:
            items = json.loads(out) if code == 0 else None
        except ValueError:
            items = None
        if not isinstance(items, list):
            raise ModelError(
                f"this Codex CLI could not show what it sends (`codex debug prompt-input`: {_last(err) or f'exit {code}'}), "
                "and the connector calls no model with a request it has not read"
            )
        offered = _offered([item for item in items if isinstance(item, dict) and item.get("type") == "additional_tools"])
        unknown = [name for name in offered if name not in OFFERED and name not in REACHED]
        if unknown:
            raise ModelError(
                f"Codex offers the model tools this connector does not know ({', '.join(unknown)}): "
                "it was checked against Codex CLI 0.179, and what a tool it has not seen reaches is not something to guess"
            )
        sent = [piece for item in items if isinstance(item, dict) and item.get("type") != "additional_tools" for piece in _pieces(item)]
        expected = [("developer", told.strip()), ("user", PROBE)]
        extra = [piece for piece in sent if piece not in expected]
        missing = [role for role, text in expected if (role, text) not in sent]
        if extra or missing:
            # sizes, not words: what is there may be someone's own instructions, and this text reaches a log
            found = "; ".join(f"a {role} message of {len(text)} characters" for role, text in extra)
            what = f" ({found})" if found else f" (the {' and the '.join(missing)} message did not come out as given)"
            raise ModelError(
                f"Codex would not send just the front desk's instructions and the conversation{what}. "
                f"The folder it runs with must hold a login and nothing else: {self.home}"
            )


def instructions(system: str, tools: list[dict]) -> str:
    """What takes the place of Codex's own prompt: the front desk's, how a reply is given, and the tools."""
    parts = [system.strip(), HOW, "# Tools"]
    for tool in tools:
        schema = json.dumps(tool.get("input_schema") or {"type": "object", "properties": {}}, ensure_ascii=False)
        parts.append(f"## {tool['name']}\n\n{tool.get('description', '').strip()}\n\nInput: {schema}")
    return "\n\n".join(parts) + "\n"


def conversation(messages: list[dict]) -> str:
    """The transcript as the one text Codex takes. Every word a person or a tool wrote is inside a JSON
    string, so nothing in it can pass for an entry of its own."""
    entries: list[dict] = []
    names: dict[str, str] = {}
    for message in messages:
        role, content = message["role"], message["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if role == "assistant":
            calls = [{"id": b["id"], "tool": b["name"], "input": b["input"]} for b in blocks if b.get("type") == "tool_use"]
            names.update((c["id"], c["tool"]) for c in calls)
            text = "\n".join(b["text"] for b in blocks if b.get("type") == "text" and b.get("text", "").strip())
            # reasoning blocks of another provider are left out: they are not text, and not this model's
            entries.append({"role": "assistant", "calls": calls, "message": text})
            continue
        said = None
        for block in blocks:
            if block.get("type") == "tool_result":
                returned = block.get("content")
                entries.append(
                    {
                        "role": "tool",
                        "id": block["tool_use_id"],
                        "tool": names.get(block["tool_use_id"], ""),
                        "result": returned if isinstance(returned, str) else json.dumps(returned, ensure_ascii=False),
                        "error": bool(block.get("is_error")),
                    }
                )
                said = None
            elif block.get("type") == "text":
                # the text blocks of one message, side by side, are one entry
                if said is None:
                    said = {"role": role, "text": block["text"]}
                    entries.append(said)
                else:
                    said["text"] += "\n" + block["text"]
            else:
                raise ModelError(f"the Codex connector cannot send a {block.get('type')!r} block")
    return ASK + "\n\n" + json.dumps(entries, ensure_ascii=False, indent=1) + "\n"


def answer_schema(tools: list[dict]) -> dict:
    """The shape of a reply: calls to these tools, or a message. Written for strict structured output, where
    every property is required and one the tool leaves optional may be null."""
    calls = [
        {
            "type": "object",
            "properties": {"tool": {"type": "string", "enum": [tool["name"]]}, "input": _strict(tool.get("input_schema") or {})},
            "required": ["tool", "input"],
            "additionalProperties": False,
        }
        for tool in tools
    ]
    return {
        "type": "object",
        "properties": {
            # with no tool to call, the list is there and stays empty
            "calls": {"type": "array", "items": {"anyOf": calls} if calls else {"type": "string", "enum": []}},
            "message": {"type": "string"},
        },
        "required": ["calls", "message"],
        "additionalProperties": False,
    }


def _strict(schema: dict) -> dict:
    properties, required = schema.get("properties") or {}, schema.get("required") or []
    strict = {}
    for name, given in properties.items():
        one = {k: given[k] for k in ("type", "enum", "description") if k in given}
        if name not in required:
            one["type"] = [one.get("type", "string"), "null"]
            if "enum" in one:
                one["enum"] = [*one["enum"], None]
        strict[name] = one
    return {"type": "object", "properties": strict, "required": list(properties), "additionalProperties": False}


def _blocks(answer: str) -> list[dict]:
    """A reply's JSON as the blocks the harness reads: the text, then the calls."""
    try:
        data = json.loads(answer)
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("calls", []), list) or not isinstance(data.get("message", ""), str):
        raise ModelError(f"Codex's reply is not the JSON asked for: {answer.strip()[:120]!r}")
    blocks: list[dict] = []
    if data.get("message", "").strip():
        blocks.append({"type": "text", "text": data["message"].strip()})
    for call in data.get("calls") or []:
        if not isinstance(call, dict) or not isinstance(call.get("tool"), str) or not isinstance(call.get("input"), dict):
            raise ModelError(f"Codex's reply holds a call that is not one: {json.dumps(call)[:120]}")
        given = {k: v for k, v in call["input"].items() if v is not None}
        blocks.append({"type": "tool_use", "id": f"codex_{uuid.uuid4().hex[:20]}", "name": call["tool"], "input": given})
    return blocks


def _turn(out: str) -> dict:
    """What a run of `codex exec --json` printed: what was said last, what it used, and what failed."""
    turn = {"said": "", "usage": Usage(), "failed": "", "other": []}
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            turn["said"] = item.get("text") or ""
        elif kind in ("item.started", "item.completed") and item.get("type") not in ANSWERING:
            ran = item.get("tool") if item.get("type") == "tool_call" else item.get("type")
            if ran and ran not in TOLERATED and ran not in turn["other"]:
                turn["other"].append(ran)
        elif kind == "turn.completed":
            used = event.get("usage") or {}
            cached = used.get("cached_input_tokens") or 0
            turn["usage"] = Usage(
                input=max((used.get("input_tokens") or 0) - cached, 0), output=used.get("output_tokens") or 0, cache_read=cached
            )
        elif kind in ("turn.failed", "error"):
            error = event.get("error")
            turn["failed"] = str((error.get("message") if isinstance(error, dict) else error) or event.get("message") or kind)[:300]
    return turn


def _offered(lists: list[dict]) -> list[str]:
    """The names of the tools in the request Codex rendered, with the ones its `exec` says it reaches."""
    names: list[str] = []

    def walk(node) -> None:
        if isinstance(node, list):
            for one in node:
                walk(one)
        elif isinstance(node, dict):
            if node.get("type") in ("function", "custom") and isinstance(node.get("name"), str):
                names.append(node["name"])
                names.extend(re.findall(r"^### `([^`]+)`", node.get("description") or "", re.M))
            walk(node.get("tools"))

    walk(lists)
    return list(dict.fromkeys(names))


def _pieces(item: dict) -> list[tuple]:
    """The texts of one item of the request Codex rendered, each with who it is sent as."""
    parts = item.get("content")
    if not isinstance(parts, list):
        return [(item.get("role"), json.dumps(item))]
    return [(item.get("role"), (part.get("text") or "").strip()) for part in parts if isinstance(part, dict)]


def _quoted(path: Path) -> str:
    """A path as a TOML string."""
    return json.dumps(path.as_posix())


def _last(err: str) -> str:
    """The last thing a program said on its way out."""
    lines = [line.strip() for line in (err or "").splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


def _run(args: list, stdin: str, env: dict, cwd: str, timeout: float) -> tuple:
    try:
        done = subprocess.run(
            args,
            # as bytes: in text mode, Windows would turn every line break of the conversation into two characters
            input=stdin.encode("utf-8"),
            env=env,
            cwd=cwd,
            timeout=timeout,
            capture_output=True,
            # on Windows, no console window per request
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as e:
        raise ModelError(f"the Codex CLI was not found ({args[0]}): install it, or say where it is in [model] command") from e
    except subprocess.TimeoutExpired as e:
        raise ModelError(f"Codex did not answer in {timeout:g} seconds") from e
    return done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")
