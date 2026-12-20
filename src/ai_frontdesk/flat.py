"""A conversation as one list: for a provider that takes a prompt, not a list of messages.

The connectors that borrow an agent's command line as a model (codex.py, agent_sdk.py) send the whole
transcript as text in every request. Here it becomes a list of entries, to be written as JSON: every word a
person or a tool wrote ends up inside a JSON string, so nothing in it can pass for an entry of its own."""

from __future__ import annotations

import json

from .model import ModelError


def entries(messages: list[dict], who: str) -> list[dict]:
    """The transcript as entries: `user` and `system` with their text, `assistant` with the calls it made and
    what it wrote, `tool` with what a call returned. `who` is the connector, named when a block cannot go."""
    out: list[dict] = []
    names: dict[str, str] = {}
    for message in messages:
        role, content = message["role"], message["content"]
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if role == "assistant":
            calls = [{"id": b["id"], "tool": b["name"], "input": b["input"]} for b in blocks if b.get("type") == "tool_use"]
            names.update((c["id"], c["tool"]) for c in calls)
            text = "\n".join(b["text"] for b in blocks if b.get("type") == "text" and b.get("text", "").strip())
            # reasoning blocks of another provider are left out: they are not text, and not this model's
            out.append({"role": "assistant", "calls": calls, "message": text})
            continue
        said = None
        for block in blocks:
            if block.get("type") == "tool_result":
                returned = block.get("content")
                out.append(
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
                    out.append(said)
                else:
                    said["text"] += "\n" + block["text"]
            else:
                raise ModelError(f"the {who} connector cannot send a {block.get('type')!r} block")
    return out


def as_json(messages: list[dict], who: str) -> str:
    return json.dumps(entries(messages, who), ensure_ascii=False, indent=1)
