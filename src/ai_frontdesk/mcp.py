"""A small MCP client: enough to call the tools of a server the business runs.

It speaks JSON-RPC over the two standard transports, a child process's stdin and stdout, or HTTP (the
streamable transport: every message is a POST, answered with JSON or with a short event stream). It is
synchronous, like the rest of the harness, and takes no dependency: the protocol it needs is three calls."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import __version__, children

PROTOCOL = "2025-06-18"


class McpError(RuntimeError):
    """The server could not be reached, did not answer in time, or answered with a protocol error."""


@dataclass(frozen=True)
class ToolResult:
    # the structured result when the server gave one, else the text parsed as JSON when it is JSON
    data: object
    text: str
    is_error: bool = False


class StdioTransport:
    """A server started as a child process: one JSON message per line, each way. `env` is what it is given
    besides what any program needs to start: nothing else of this process's environment reaches it."""

    def __init__(self, command: list[str], *, cwd: str | os.PathLike | None = None, env: dict | None = None, timeout: float = 30.0):
        self.timeout = timeout
        try:
            self._process = subprocess.Popen(
                command,
                cwd=cwd,
                # the server is someone else's program: not the desk's token, its app secret or its model's key
                env=children.environment(extra=env),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                # the server's log is the server's: it goes where this process's errors go
                stderr=None,
                # a group of its own: a launcher's child that holds the pipes is stopped with it
                **children.alone(),
            )
        except OSError as e:
            raise McpError(f"could not start the server ({' '.join(command)}): {e}") from e
        if self._process.stdin is None or self._process.stdout is None:  # both were asked for as pipes
            raise McpError("the server was started without its pipes")
        self._stdin, self._stdout = self._process.stdin, self._process.stdout
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        # the pipe is closed here, when it ends, and not by `close`, which would wait for this read to end
        with self._stdout:
            for line in self._stdout:
                self._lines.put(line)
        self._lines.put(None)

    def send(self, message: dict) -> dict | None:
        try:
            self._stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
            self._stdin.flush()
        except OSError as e:
            raise McpError(f"the server is gone: {e}") from e
        if "id" not in message:
            return None
        # one time for the answer, however many other lines come first
        end = time.monotonic() + self.timeout
        while True:
            try:
                line = self._lines.get(timeout=max(0.0, end - time.monotonic()))
            except queue.Empty:
                raise McpError(f"the server did not answer {message['method']} in {self.timeout:g} s") from None
            if line is None:
                raise McpError(f"the server stopped before answering {message['method']}")
            try:
                answer = json.loads(line)
            except ValueError:
                continue  # not protocol: a server that prints to stdout by mistake
            # anything else on the line is a notification or a request of the server's own: not what was asked
            if isinstance(answer, dict) and answer.get("id") == message["id"] and ("result" in answer or "error" in answer):
                return answer

    def close(self) -> None:
        """Close the server's stdin, which is how a stdio server is told to stop, and wait for it to."""
        process = self._process
        try:
            self._stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=min(self.timeout, 2.0))
        except subprocess.TimeoutExpired:
            children.stop(process)
        # the reader ends when the server's stdout does; something the server started may still hold it, and
        # is stopped too where it can be reached. Whatever still holds it then, this does not wait for
        self._reader.join(timeout=1)
        if self._reader.is_alive():
            children.stop(process)
            self._reader.join(timeout=1)


class HttpTransport:
    """A server at a URL (streamable HTTP)."""

    def __init__(self, url: str, *, headers: dict | None = None, timeout: float = 30.0):
        self.url = url
        self.timeout = timeout
        self.headers = dict(headers or {})
        self._session: str | None = None
        self.protocol: str | None = None

    def send(self, message: dict) -> dict | None:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **self.headers}
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        if self.protocol:
            headers["MCP-Protocol-Version"] = self.protocol
        request = urllib.request.Request(self.url, data=json.dumps(message).encode("utf-8"), headers=headers, method="POST")
        end = time.monotonic() + self.timeout
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310 (the URL is the deployment's own)
                self._session = response.headers.get("Mcp-Session-Id") or self._session
                if "id" not in message:
                    return None
                # read as it comes, against one time for the whole answer: a server that sends a little now
                # and then is no answer
                chunks = []
                while chunk := response.read1(65536):
                    chunks.append(chunk)
                    if time.monotonic() > end:
                        raise McpError(f"the server did not answer {message['method']} in {self.timeout:g} s")
                body = b"".join(chunks).decode("utf-8", "replace")
                kind = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            # the error is the response, with its body open: closed here, not whenever it is collected
            e.close()
            raise McpError(f"the server answered {message.get('method')} with HTTP {e.code}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise McpError(f"could not reach the server at {self.url}: {getattr(e, 'reason', e)}") from e
        answers = _events(body) if "text/event-stream" in kind else [body]
        for raw in answers:
            try:
                answer = json.loads(raw)
            except ValueError:
                continue
            if isinstance(answer, dict) and answer.get("id") == message["id"] and ("result" in answer or "error" in answer):
                return answer
        raise McpError(f"the server's answer to {message['method']} was not the one asked for")

    def close(self) -> None:
        pass


def _events(body: str) -> list[str]:
    """The data of each event in a stream, with its lines joined."""
    events, lines = [], []
    for line in body.splitlines():
        if line.startswith("data:"):
            lines.append(line[5:].lstrip())
        elif not line.strip() and lines:
            events.append("\n".join(lines))
            lines = []
    if lines:
        events.append("\n".join(lines))
    return events


class McpClient:
    def __init__(self, transport):
        self.transport = transport
        self._id = 0
        self._lock = threading.Lock()
        self.server: dict = {}
        try:
            started = self._request(
                "initialize",
                {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "ai-frontdesk", "version": __version__}},
            )
            self.server = started.get("serverInfo") or {}
            if isinstance(transport, HttpTransport):
                transport.protocol = started.get("protocolVersion") or PROTOCOL
            self.transport.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except McpError:
            self.transport.close()
            raise

    @classmethod
    def stdio(cls, command: list[str], **options) -> "McpClient":
        return cls(StdioTransport(command, **options))

    @classmethod
    def http(cls, url: str, **options) -> "McpClient":
        return cls(HttpTransport(url, **options))

    def _request(self, method: str, params: dict | None = None) -> dict:
        # one request at a time: an answer is matched to the question that is waiting for it
        with self._lock:
            self._id += 1
            answer = self.transport.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        if "error" in answer:
            error = answer["error"] or {}
            raise McpError(f"{method}: {error.get('message', 'error')} ({error.get('code')})")
        result = answer["result"]
        if not isinstance(result, dict):
            raise McpError(f"{method}: the result is not an object")
        return result

    def tools(self) -> list[dict]:
        return self._request("tools/list").get("tools") or []

    def call(self, name: str, arguments: dict | None = None) -> ToolResult:
        result = self._request("tools/call", {"name": name, "arguments": arguments or {}})
        text = "\n".join(c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict) and c.get("type") == "text")
        data = result.get("structuredContent")
        if data is None:
            try:
                data = json.loads(text)
            except ValueError:
                data = None
        return ToolResult(data=data, text=text, is_error=bool(result.get("isError")))

    def close(self) -> None:
        self.transport.close()
