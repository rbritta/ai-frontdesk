"""Programs the desk starts: a Codex run, an agenda server. Each is started as the head of a group of its own,
so that stopping it stops what it started too: a launcher (`npx`, `uv run`, a `.cmd` shim) whose own child
holds the pipes would otherwise keep the desk waiting for as long as that child lives."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys

# on Windows, no console window for a child
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def alone(window: bool = True) -> dict:
    """What `subprocess.Popen` is given so that the child heads a group of its own. On Windows, `window`
    False gives it no console either: for a child whose three streams are pipes."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | (0 if window else NO_WINDOW)}
    return {"start_new_session": True}


def stop(process: subprocess.Popen, wait: float = 5.0) -> None:
    """Kill a child started with `alone()` and what it started, then wait a moment for the child: never for
    its pipes, which something it started may still hold. On Windows what it started is reached through
    the child, so a child already gone leaves its own children where they are."""
    if sys.platform == "win32":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
                timeout=10,
            )
    else:
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        process.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(wait)
