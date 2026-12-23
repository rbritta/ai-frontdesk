"""Programs the desk starts: a Codex run, an agenda server. Each is started as the head of a group of its own,
so that stopping it stops what it started too: a launcher (`npx`, `uv run`, a `.cmd` shim) whose own child
holds the pipes would otherwise keep the desk waiting for as long as that child lives. And each is started
with a list of the environment's variables, not with the environment: the desk's own holds the WhatsApp
token, the app secret and the model's key, and a child is someone else's program."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
from collections.abc import Iterable, Mapping

# on Windows, no console window for a child
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# What any child is given of the desk's environment, by name: a whole name, or how it begins and `*`. Names are
# compared without case: Windows keeps none, and a proxy is `http_proxy` as often as `HTTP_PROXY`.
PASSED = (
    # where programs and their libraries are found, and what runs a command
    *("PATH", "PATHEXT", "COMSPEC", "SHELL", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH"),
    # the system itself: without these a Windows process does not start, or starts with no network
    *("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "OS", "COMPUTERNAME", "NUMBER_OF_PROCESSORS", "PROCESSOR_*"),
    *("PROGRAMDATA", "ALLUSERSPROFILE", "PUBLIC", "PROGRAMFILES*", "PROGRAMW6432", "COMMONPROGRAM*"),
    # whose it runs as, and where their files and its temporary ones are
    *("HOME", "USER", "LOGNAME", "USERNAME", "USERDOMAIN", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA"),
    *("XDG_*", "TMPDIR", "TEMP", "TMP"),
    # the language, the encoding and the time zone
    *("LANG", "LANGUAGE", "LC_*", "TZ"),
    # the way out to the network: a proxy, and the authorities it trusts
    *("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"),
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"),
    # the Python a child of this package's own runs on: where it finds the package, and how it reads text
    *("PYTHON*", "VIRTUAL_ENV"),
)


def environment(also: Iterable[str] = (), extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a child is started with: of the desk's own, the variables in `PASSED` and those `also`
    names, as `PASSED` names them; then `extra`, which the caller sets itself. Nothing else gets through:
    a variable a child needs and this does not know is one for its caller to name."""
    names = [name.upper() for name in (*PASSED, *also)]

    def passed(variable: str) -> bool:
        variable = variable.upper()
        return any(variable.startswith(name[:-1]) if name.endswith("*") else variable == name for name in names)

    return {**{variable: text for variable, text in os.environ.items() if passed(variable)}, **(extra or {})}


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
