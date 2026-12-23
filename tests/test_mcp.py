"""The MCP client, against the reference agenda as a child process and against a stub on 127.0.0.1."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ai_frontdesk import AgendaError, McpAgenda, children, open_agenda
from ai_frontdesk.agenda import Appointment, Booked, Person, Reopening, Service, Slot, Unreadable
from ai_frontdesk.config import AgendaConfig
from ai_frontdesk.mcp import HttpTransport, McpClient, McpError, StdioTransport, ToolResult, _events

from conftest import CLINIC

PYTHON = sys.executable
ADA = Person("whatsapp", "+1", "Ada Byron")


def served(tmp_path) -> list[str]:
    return [PYTHON, "-m", "ai_frontdesk.agenda_server", str(CLINIC / "agenda.toml"), str(tmp_path / "agenda.db")]


def test_the_agenda_over_a_child_process(tmp_path):
    """The whole path a deployment uses: the client, the protocol, the reference server, its SQLite file."""
    agenda = McpAgenda(McpClient.stdio(served(tmp_path)))
    try:
        assert agenda.client.server["name"] == "ai-frontdesk-agenda"
        assert [s.name for s in agenda.services()] == ["First visit", "Check-up and cleaning", "Follow-up", "Tooth extraction"]
        with pytest.raises(AgendaError, match="that time has passed"):
            agenda.book(ADA, "First visit", "2020-01-01", "09:00", "Dr. Mara Quinn")
        with pytest.raises(AgendaError, match="no service called 'Whitening'"):
            agenda.slots("Whitening", "2020-01-01", "2020-01-02")
        assert agenda.slots("First visit", "2020-01-01", "2020-01-02", after="13:00") == []
        assert agenda.appointments(ADA) == [] and agenda.appointments(ADA, since="2020-01-01") == []
        assert agenda.lists and agenda.between("2020-01-01", "2099-01-01") == []
        with pytest.raises(AgendaError, match="this person has no appointment A001"):
            agenda.cancel(ADA, "A001")
        for refused in (lambda: agenda.confirm(ADA, "A001"), lambda: agenda.move(ADA, "A001", "2030-01-01", "09:00", "Dr. Mara Quinn")):
            with pytest.raises(AgendaError):
                refused()
    finally:
        agenda.close()
    assert (tmp_path / "agenda.db").is_file()


def test_a_configured_agenda_is_opened_with_this_python(tmp_path):
    config = AgendaConfig(command=("{python}", "-m", "ai_frontdesk.agenda_server", "agenda.toml", str(tmp_path / "agenda.db")))
    agenda = open_agenda(config, CLINIC)
    try:
        assert len(agenda.services()) == 4
    finally:
        agenda.close()


def test_a_server_is_started_at_the_head_of_a_group_of_its_own(tmp_path, monkeypatch):
    """Stopping a server reaches what it started through its group, so it is started with one."""
    import os
    import subprocess

    started = []
    popen = subprocess.Popen

    def noting(*args, **options):
        started.append(options)
        return popen(*args, **options)

    monkeypatch.setattr(subprocess, "Popen", noting)
    transport = StdioTransport(served(tmp_path))
    try:
        pid = transport._process.pid
        if sys.platform == "win32":
            # nothing there tells a process's group: what the server was started with does
            assert started[0].get("creationflags", 0) & subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            assert os.getpgid(pid) == pid
    finally:
        transport.close()


# an agenda server that offers the contract's tools and, as more tools, the names of the variables it was
# started with
SEES = (
    "import sys, json, os\n"
    f"names = {list(McpAgenda.TOOLS)!r} + ['env ' + name.upper() for name in os.environ]\n"
    "for line in sys.stdin:\n"
    "    m = json.loads(line)\n"
    "    if 'id' not in m: continue\n"
    "    r = {'tools': [{'name': name} for name in names]} if m['method'] == 'tools/list' else {}\n"
    "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': r}), flush=True)\n"
)
# what the environment of a desk holds that no program it starts is to see: its channel's secrets, the keys of
# the models, another service's, and two names that only begin as one that is passed on does
SECRETS = (
    "WHATSAPP_TOKEN",
    "WHATSAPP_APP_SECRET",
    "WHATSAPP_VERIFY_TOKEN",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "AWS_SECRET_ACCESS_KEY",
    "LANGSMITH_API_KEY",
    "HOMEPAGE_TOKEN",
)


def given(client: McpClient) -> set[str]:
    """The variables a server started from `SEES` has, by name in capitals."""
    return {t["name"].removeprefix("env ") for t in client.tools() if t["name"].startswith("env ")}


def test_a_server_started_as_a_command_gets_what_a_program_needs_and_none_of_the_desks_secrets(monkeypatch, tmp_path):
    """The agenda's server is someone else's program, and the desk's environment holds its token for WhatsApp,
    the app secret and the model's key: the server is given a list of names, and what [agenda] env adds."""
    for name in (*SECRETS, "CLINIC_AGENDA_KEY"):
        monkeypatch.setenv(name, "s3cret")
    for name in ("LC_TIME", "HTTPS_PROXY", "XDG_CONFIG_HOME", "PYTHONUTF8"):
        monkeypatch.setenv(name, "1")
    monkeypatch.delenv("CLINIC_NOT_SET", raising=False)
    client = McpClient.stdio([PYTHON, "-c", SEES], env={"SET_BY_THE_CALLER": "1"})
    try:
        seen = given(client)
    finally:
        client.close()
    assert seen.isdisjoint(SECRETS) and "CLINIC_AGENDA_KEY" not in seen
    assert {"PATH", "LC_TIME", "HTTPS_PROXY", "XDG_CONFIG_HOME", "PYTHONUTF8", "SET_BY_THE_CALLER"} <= seen
    # what a process does not start without on Windows, or starts without a network; and whose it is anywhere
    needed = ("SYSTEMROOT", "TEMP", "USERPROFILE", "APPDATA") if sys.platform == "win32" else ("HOME",)
    assert {name for name in needed if name in os.environ} <= seen

    agenda = open_agenda(AgendaConfig(command=("{python}", "-c", SEES), env=("CLINIC_AGENDA_KEY", "CLINIC_NOT_SET")), tmp_path)
    try:
        assert given(agenda.client) == (seen - {"SET_BY_THE_CALLER"}) | {"CLINIC_AGENDA_KEY"}, (
            "what the configuration names, when it is set"
        )
    finally:
        agenda.close()


def test_what_a_child_is_given_is_a_list_of_names_whatever_their_case(monkeypatch):
    passed = {
        "Path": "/bin",
        "http_proxy": "p",
        "no_proxy": "n",
        "LC_ALL": "C",
        "ProgramFiles(x86)": "x",
        "PYTHONPATH": "src",
        "TMPDIR": "/t",
    }
    held = {"PATHOLOGY": "1", "TEMPLATE": "1", "LANGUAGES": "1", "LC": "1", "USERS": "1", "WHATSAPP_TOKEN": "1", "NOT_PYTHONPATH": "1"}
    monkeypatch.setattr(os, "environ", {**passed, **held, "CODEX_API_KEY": "k", "CODEX_HOME": "someone's own", "OPENAI_BASE_URL": "u"})
    assert children.environment() == passed
    # what a caller names besides, by a whole name or by how it begins; and what it sets itself, last
    own = children.environment(("CODEX_*", "openai_base_url"), {"CODEX_HOME": "the desk's"})
    assert own == {**passed, "CODEX_API_KEY": "k", "OPENAI_BASE_URL": "u", "CODEX_HOME": "the desk's"}
    assert children.environment(("WHATSAPP", "OPENAI")) == passed, "a name is the whole name"


# what docs/OPERATING.md says a child is given of the desk's environment, in the page's words, and the variables
# each of them is: where the list names how a variable begins, one that begins so
GIVEN = {
    "the path": ("PATH", "PATHEXT", "COMSPEC", "SHELL", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH"),
    "the system's": (
        *("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "OS", "COMPUTERNAME", "NUMBER_OF_PROCESSORS"),
        *("PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROGRAMDATA", "ALLUSERSPROFILE", "PUBLIC"),
        *("PROGRAMFILES", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMW6432"),
    ),
    "the user's folders": (
        *("HOME", "USER", "LOGNAME", "USERNAME", "USERDOMAIN", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA"),
        "XDG_CACHE_HOME",
    ),
    "the temporary folder": ("TMPDIR", "TEMP", "TMP"),
    "the language and the time zone": ("LANG", "LANGUAGE", "LC_MESSAGES", "TZ"),
    "a proxy and its certificates": (
        *("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"),
        *("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"),
    ),
    "Python's own variables": ("PYTHONHOME", "PYTHONIOENCODING", "VIRTUAL_ENV"),
}


@pytest.mark.parametrize("what", GIVEN)
def test_a_child_is_given_every_variable_the_operating_page_says_it_is(monkeypatch, what):
    """The tests held the secrets out and a few names in. The rest of the list could go with none of them failing:
    a child behind a proxy with no certificates, with no time zone, or with no PATHEXT to find `npx.cmd` by."""
    page = (CLINIC.parent.parent / "docs" / "OPERATING.md").read_text(encoding="utf-8")
    assert what in next(line for line in page.splitlines() if "children.py" in line), "the page still says so"
    given = dict.fromkeys(GIVEN[what], "as the desk has it")
    monkeypatch.setattr(os, "environ", {**given, "WHATSAPP_TOKEN": "s3cret", "NODE_OPTIONS": "--require ./x.js"})
    assert children.environment() == given


def test_a_server_that_cannot_start_or_dies_or_is_silent(tmp_path):
    with pytest.raises(McpError, match="could not start the server"):
        McpClient.stdio(["no-such-program-anywhere"])
    with pytest.raises(McpError, match="stopped before answering initialize"):
        McpClient.stdio([PYTHON, "-c", "print('hello')"])
    with pytest.raises(McpError, match="did not answer initialize in 0.5 s"):
        McpClient.stdio([PYTHON, "-c", "import time; time.sleep(30)"], timeout=0.5)


def test_what_is_not_the_answer_is_skipped(tmp_path):
    """A server may log to stdout by mistake, send notifications, or ask something itself before it answers."""
    script = (
        "import sys, json\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if 'id' not in m: continue\n"
        "    print('starting up...'); print(json.dumps({'jsonrpc': '2.0', 'method': 'notifications/message'}))\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'method': 'roots/list'}))\n"
        "    r = {'tools': [{'name': 'echo'}]} if m['method'] == 'tools/list' else {'content': [{'type': 'text', 'text': 'plain words'}]} if m['method'] == 'tools/call' else {}\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': r}), flush=True)\n"
    )
    client = McpClient.stdio([PYTHON, "-c", script])
    try:
        assert client.server == {} and client.tools() == [{"name": "echo"}]
        result = client.call("echo")
        assert (result.data, result.text, result.is_error) == (None, "plain words", False), "text that is not JSON stays text"
        with pytest.raises(AgendaError, match="does not offer list_services, find_slots"):
            McpAgenda(client)
    finally:
        client.close()


# a server that answers `initialize` and then only talks: `tools/list` gets a line that is not the answer
# every tenth of a second, for five seconds
TALKER = (
    "import sys, json, time\n"
    "for line in sys.stdin:\n"
    "    msg = json.loads(line)\n"
    "    if msg.get('method') == 'initialize':\n"
    "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {}}), flush=True)\n"
    "    elif 'id' in msg:\n"
    "        for _ in range(50):\n"
    "            print('still starting...', flush=True); time.sleep(0.1)\n"
)


def test_a_server_that_talks_without_answering_has_the_same_time(tmp_path):
    client = McpClient.stdio([PYTHON, "-c", TALKER], timeout=0.5)
    start = time.monotonic()
    try:
        with pytest.raises(McpError, match="did not answer tools/list in 0.5 s"):
            client.tools()
        assert time.monotonic() - start < 3
    finally:
        client.close()


# a launcher whose child holds the server's stdout after the server is gone: it ticks a file while it lives
LAUNCHED = (
    "import subprocess, sys, json\n"
    "subprocess.Popen([sys.executable, '-c', 'import sys, time\\nfor _ in range(100):\\n    open(sys.argv[1], \"a\").write(\".\")\\n    time.sleep(0.1)', sys.argv[1]])\n"
    "for line in sys.stdin:\n"
    "    msg = json.loads(line)\n"
    "    if 'id' in msg:\n"
    "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {}}), flush=True)\n"
)


def test_closing_a_server_whose_child_holds_its_pipe_does_not_wait_for_the_child(tmp_path):
    ticks = tmp_path / "ticks"
    client = McpClient.stdio([PYTHON, "-c", LAUNCHED, str(ticks)])
    start = time.monotonic()
    client.close()
    assert time.monotonic() - start < 5
    if sys.platform != "win32":
        # on Windows the child is reached through the server, which is gone by then
        before = ticks.stat().st_size
        time.sleep(0.5)
        assert ticks.stat().st_size == before, "the server's child is stopped with it"


def test_closing_asks_again_for_the_stop_when_the_servers_pipe_is_still_held(tmp_path, monkeypatch):
    """The server leaves when its stdin closes; what it started may still hold its stdout, and is stopped then
    through the server's group. Where that reaches nothing (Windows, see `children.stop`), it was still asked."""
    from ai_frontdesk import children

    asked = []
    stop = children.stop
    monkeypatch.setattr(children, "stop", lambda process, *wait: asked.append(process.poll()) or stop(process, *wait))
    client = McpClient.stdio([PYTHON, "-c", LAUNCHED, str(tmp_path / "ticks")])
    client.close()
    assert [left is not None for left in asked][-1:] == [True], "asked once the server itself had left"


def test_a_server_gone_after_starting(tmp_path):
    client = McpClient.stdio(served(tmp_path))
    client.transport._process.kill()
    client.transport._process.wait()
    with pytest.raises(McpError, match="the server is gone|stopped before answering"):
        client.tools()
    client.close()


# --- over HTTP


class Stub:
    def __init__(self):
        self.requests: list[dict] = []
        self.mode = "json"
        self.status = 200


@pytest.fixture
def http():
    stub = Stub()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers["content-length"])))
            stub.requests.append({"message": message, "headers": {k.lower(): v for k, v in self.headers.items()}})
            if stub.status != 200:
                self.send_response(stub.status)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            if "id" not in message:
                self.send_response(202)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            results = {
                "initialize": {"protocolVersion": "2025-06-18", "serverInfo": {"name": "stub"}, "capabilities": {}},
                "tools/list": {"tools": [{"name": "list_services"}]},
                "tools/call": {
                    "content": [{"type": "text", "text": '{"services": [{"name": "Cut", "minutes": 30}]}'}],
                    "isError": message.get("params", {}).get("name") == "fail",
                },
            }
            answer = {"jsonrpc": "2.0", "id": message["id"]}
            if message["method"] in results:
                answer["result"] = results[message["method"]]
            else:
                answer["error"] = {"code": -32601, "message": "method not found"}
            if stub.mode == "drip":
                data = json.dumps(answer).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                try:
                    for i in range(len(data)):  # a byte every twentieth of a second
                        self.wfile.write(data[i : i + 1])
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass
                return
            if stub.mode == "sse":
                other = json.dumps({"jsonrpc": "2.0", "method": "notifications/progress"})
                data = f"event: message\ndata: {other}\n\nevent: message\ndata: {json.dumps(answer)}\n\n".encode()
                kind = "text/event-stream"
            elif stub.mode == "wrong":
                data, kind = json.dumps({"jsonrpc": "2.0", "id": 999, "result": {}}).encode(), "application/json"
            else:
                data, kind = json.dumps(answer).encode(), "application/json"
            self.send_response(200)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(data)))
            self.send_header("mcp-session-id", "session-7")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    stub.url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    yield stub
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.mark.parametrize("mode", ["json", "sse"])
def test_a_server_at_a_url_answering_json_or_an_event_stream(http, mode):
    http.mode = mode
    client = McpClient.http(http.url, headers={"Authorization": "Bearer t0ken"})
    assert client.server == {"name": "stub"}
    result = client.call("list_services")
    assert result.data == {"services": [{"name": "Cut", "minutes": 30}]} and result.is_error is False
    assert client.call("fail").is_error is True
    with pytest.raises(McpError, match=r"resources/list: method not found \(-32601\)"):
        client._request("resources/list")
    client.close()

    first, notified, called = http.requests[0], http.requests[1], http.requests[2]
    assert first["message"]["method"] == "initialize" and first["message"]["params"]["clientInfo"]["name"] == "ai-frontdesk"
    assert first["headers"]["authorization"] == "Bearer t0ken" and "text/event-stream" in first["headers"]["accept"]
    assert "mcp-session-id" not in first["headers"]
    assert notified["message"] == {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert (called["headers"]["mcp-session-id"], called["headers"]["mcp-protocol-version"]) == ("session-7", "2025-06-18")
    assert called["message"]["params"] == {"name": "list_services", "arguments": {}}


def test_http_failures_are_mcp_errors(http, hangup):
    http.mode = "wrong"
    with pytest.raises(McpError, match="was not the one asked for"):
        McpClient.http(http.url)
    http.mode, http.status = "json", 503
    with pytest.raises(McpError, match="answered initialize with HTTP 503"):
        McpClient.http(http.url)
    with pytest.raises(McpError, match=f"could not reach the server at {hangup}/mcp"):
        McpClient.http(f"{hangup}/mcp", timeout=2)


def test_a_configured_agenda_at_a_url_sends_the_token(http, monkeypatch):
    monkeypatch.setenv("AGENDA_TOKEN", "s3cret")
    with pytest.raises(AgendaError, match="does not offer find_slots"):
        open_agenda(AgendaConfig(url=http.url, token_env="AGENDA_TOKEN"), ".")
    assert http.requests[0]["headers"]["authorization"] == "Bearer s3cret"
    monkeypatch.delenv("AGENDA_TOKEN")
    with pytest.raises(AgendaError):
        open_agenda(AgendaConfig(url=http.url, token_env="AGENDA_TOKEN"), ".")
    assert "authorization" not in http.requests[-3]["headers"]


def test_an_agenda_that_answers_nonsense_is_refused(http):
    client = McpClient.http(http.url)
    agenda = McpAgenda.__new__(McpAgenda)
    agenda.client = client
    http.mode = "json"
    assert [s.name for s in agenda.services()] == ["Cut"]

    class Odd:
        def call(self, name, arguments):
            from ai_frontdesk.mcp import ToolResult

            return ToolResult(data=[1, 2], text="[1, 2]") if name == "list_services" else ToolResult(data=None, text="", is_error=True)

    agenda.client = Odd()
    agenda.lists = False
    with pytest.raises(AgendaError, match="does not offer list_agenda, which the messages the desk starts need"):
        agenda.between("2026-01-01", "2026-01-02")
    with pytest.raises(Unreadable, match="answered list_services in another shape than the contract's: the answer is not an object"):
        agenda.services()
    with pytest.raises(AgendaError, match="refused, and did not say why"):
        agenda.appointments(ADA)


# --- answers in another shape than the contract's

MARA = "Dr. Mara Quinn"
GOOD = {"id": "A1", "date": "2026-03-03", "time": "09:30", "professional": MARA, "service": "Follow-up", "minutes": 30}


def answering(**answers) -> McpAgenda:
    """An agenda whose server answers each tool with what the test gives it."""

    class Answers:
        def call(self, name, arguments):
            return ToolResult(data=answers[name], text=json.dumps(answers[name]))

    agenda = McpAgenda.__new__(McpAgenda)
    agenda.client, agenda.lists = Answers(), True
    return agenda


@pytest.mark.parametrize(
    "answer, wrong",
    [
        ({"ok": True, "id": 18}, "the answer has no `appointment`"),
        ([GOOD], "the answer is not an object"),
        ({"appointment": "A1"}, "appointment is not an object"),
        ({"appointment": {**GOOD, "id": None}}, "appointment has no `id`"),
        ({"appointment": {**GOOD, "id": ""}}, "appointment has no `id`"),
        ({"appointment": {**GOOD, "id": {"n": 1}}}, "appointment: `id` is {'n': 1}, not text"),
        ({"appointment": {**GOOD, "id": True}}, "appointment: `id` is True, not text"),
        ({"appointment": {**GOOD, "id": False}}, "appointment: `id` is False, not text"),
        ({"appointment": {**GOOD, "time": "9:30"}}, "appointment: `time` is '9:30', not HH:MM"),
        ({"appointment": {**GOOD, "time": "24:30"}}, "appointment: `time` is '24:30', not HH:MM"),
        ({"appointment": {**GOOD, "date": "2026-02-30"}}, "appointment: `date` is '2026-02-30', not YYYY-MM-DD"),
        ({"appointment": {**GOOD, "date": 20260303}}, "appointment: `date` is 20260303, not YYYY-MM-DD"),
        ({"appointment": {**GOOD, "minutes": "half an hour"}}, "appointment: `minutes` is 'half an hour', not a whole number"),
        ({"appointment": {**GOOD, "minutes": True}}, "appointment: `minutes` is True, not a whole number"),
        ({"appointment": {**GOOD, "minutes": "\u00b2"}}, "not a whole number"),
        ({"appointment": {**GOOD, "minutes": "9" * 5000}}, "not a whole number"),
        ({"appointment": {**GOOD, "minutes": 40.5}}, "appointment: `minutes` is 40.5, not a whole number"),
        ({"appointment": {**GOOD, "minutes": -40.0}}, "appointment: `minutes` is -40.0, not a whole number"),
        ({"appointment": {**GOOD, "minutes": 1e12}}, "appointment: `minutes` is 1000000000000.0, not a whole number"),
        ({"appointment": {**GOOD, "minutes": float("inf")}}, "appointment: `minutes` is inf, not a whole number"),
        ({"appointment": {**GOOD, "minutes": "40.0"}}, "appointment: `minutes` is '40.0', not a whole number"),
        ({"appointment": {**GOOD, "professional": None}}, "appointment has no `professional`"),
        ({"appointment": {**GOOD, "service": 7}}, "appointment: `service` is 7, not text"),
        ({"appointment": {**GOOD, "status": 3}}, "appointment: `status` is 3, not text"),
    ],
)
def test_a_change_answered_in_another_shape_is_no_answer_and_no_refusal(answer, wrong):
    """Not a KeyError, which ends as a tool that failed, and not an AgendaError, which the agent would tell the
    person as the agenda's no: the change may be on record. It is the error of an agenda that did not answer."""
    agenda = answering(book_appointment=answer, move_appointment=answer, cancel_appointment=answer, confirm_appointment=answer)
    changes = {
        "book_appointment": lambda: agenda.book(ADA, "Follow-up", "2026-03-03", "09:30", MARA),
        "move_appointment": lambda: agenda.move(ADA, "A1", "2026-03-03", "09:30", MARA),
        "cancel_appointment": lambda: agenda.cancel(ADA, "A1"),
        "confirm_appointment": lambda: agenda.confirm(ADA, "A1"),
    }
    for tool, change in changes.items():
        with pytest.raises(Unreadable) as raised:
            change()
        assert not isinstance(raised.value, AgendaError) and isinstance(raised.value, McpError)
        assert str(raised.value).startswith(f"the agenda server answered {tool} in another shape than the contract's: ")
        assert wrong in str(raised.value) and str(raised.value).endswith(" (docs/AGENDA.md)")


def test_an_answer_in_the_contracts_shape_is_read_whatever_else_it_carries():
    more = {"appointment": {**GOOD, "id": 18, "minutes": "30", "room": 3, "status": None}, "ok": True}
    agenda = answering(
        book_appointment=more,
        confirm_appointment={"appointment": {**GOOD, "status": "confirmed"}},
        list_appointments={"appointments": [GOOD], "next": None},
        list_services={"services": [{"name": "Follow-up", "minutes": "30", "price": 60}]},
        find_slots={"slots": [{"date": "2026-03-03", "time": "00:00", "professional": MARA, "minutes": 30, "room": 3}]},
    )
    assert agenda.book(ADA, "Follow-up", "2026-03-03", "09:30", MARA) == Appointment("18", "2026-03-03", "09:30", MARA, "Follow-up", 30)
    assert agenda.confirm(ADA, "A1").status == "confirmed"
    assert agenda.appointments(ADA) == [Appointment("A1", "2026-03-03", "09:30", MARA, "Follow-up", 30, "booked")]
    assert agenda.services() == [Service("Follow-up", 30)]
    assert agenda.slots("Follow-up", "2026-03-03", "2026-03-03") == [Slot("2026-03-03", "00:00", MARA, 30)]


def test_a_whole_number_a_server_keeps_as_a_float_is_that_number_of_minutes():
    """Python and Ruby write a float that is a whole number as `40.0`: a server that had been read for as long
    as `int` took its minutes became one that did not answer, in every conversation."""
    agenda = answering(
        list_services={"services": [{"name": "First visit", "minutes": 40.0}]},
        find_slots={"slots": [{"date": "2026-03-03", "time": "09:30", "professional": MARA, "minutes": 40.0}]},
        list_appointments={"appointments": [{**GOOD, "minutes": 30.0}]},
        list_agenda={"appointments": [{**GOOD, "minutes": 30.0, "person": {"channel": "console", "address": "+1"}}]},
    )
    assert agenda.services() == [Service("First visit", 40)] and type(agenda.services()[0].minutes) is int
    assert agenda.slots("First visit", "2026-03-03", "2026-03-03") == [Slot("2026-03-03", "09:30", MARA, 40)]
    assert [a.minutes for a in agenda.appointments(ADA)] == [30]
    assert [b.appointment.minutes for b in agenda.between("2026-03-01", "2026-03-31")] == [30] and agenda.unread == ()


@pytest.mark.parametrize(
    "tool, answer, wrong",
    [
        ("list_services", {"services": [{"name": "Cut"}]}, "services[0] has no `minutes`"),
        ("list_services", {"services": {"Cut": 30}}, "the answer has no list `services`"),
        ("find_slots", {"slots": [GOOD, {**GOOD, "time": "9:00"}]}, "slots[1]: `time` is '9:00', not HH:MM"),
        ("find_slots", {"times": []}, "the answer has no list `slots`"),
        ("list_appointments", {"appointments": [GOOD, {**GOOD, "minutes": None}]}, "appointments[1] has no `minutes`"),
        ("list_appointments", {"appointments": [None]}, "appointments[0] is not an object"),
        ("list_appointments", {"appointment": GOOD}, "the answer has no list `appointments`"),
    ],
)
def test_a_list_answered_in_another_shape_is_not_read_in_part(tool, answer, wrong):
    """One item the desk cannot read, and the list is not shown short of it as if it were whole."""
    agenda = answering(**{tool: answer})
    reads = {
        "list_services": agenda.services,
        "find_slots": lambda: agenda.slots("Follow-up", "2026-03-03", "2026-03-03"),
        "list_appointments": lambda: agenda.appointments(ADA),
    }
    with pytest.raises(Unreadable) as raised:
        reads[tool]()
    assert str(raised.value) == f"the agenda server answered {tool} in another shape than the contract's: {wrong} (docs/AGENDA.md)"


def test_what_cannot_be_read_in_the_whole_agenda_is_left_out_of_the_list_and_kept_apart():
    """The list the desk's own messages come from is read item by item: one of them in another shape is not
    every other person's reminder."""
    ada = {"channel": "whatsapp", "address": "12075550100", "name": "Ada"}
    listed = [
        {**GOOD, "person": ada},
        {**GOOD, "id": "A2", "time": "9:30", "person": ada},
        "A3",
        {**GOOD, "id": 4, "person": {"channel": "whatsapp"}},
        {**GOOD, "id": None, "person": ada},
    ]
    agenda = answering(list_agenda={"appointments": listed})
    (read,) = agenda.between("2026-03-01", "2026-03-31")
    assert read == Booked(Person("whatsapp", "12075550100", "Ada"), Appointment("A1", "2026-03-03", "09:30", MARA, "Follow-up", 30))
    assert [(u.id, u.wrong) for u in agenda.unread] == [
        ("A2", "appointment A2: `time` is '9:30', not HH:MM"),
        (None, "appointments[2] is not an object"),
        ("4", "appointment 4.person has no `address`"),
        (None, "appointments[4] has no `id`"),
    ]
    behind = Reopening(lambda: agenda)
    assert behind.unread == (), "nothing was read yet"
    behind.between("2026-03-01", "2026-03-31")
    assert [u.id for u in behind.unread] == ["A2", None, "4", None]
    whole = answering(list_agenda={"appointments": [{**GOOD, "person": ada}]})
    assert len(whole.between("2026-03-01", "2026-03-31")) == 1 and whole.unread == ()
    with pytest.raises(Unreadable, match="list_agenda in another shape than the contract's: the answer has no list `appointments`"):
        answering(list_agenda={"rows": listed}).between("2026-03-01", "2026-03-31")


def test_event_streams_are_read_event_by_event():
    assert _events('event: message\ndata: {"a":\ndata: 1}\n\n: comment\n\ndata: second') == ['{"a":\n1}', "second"]
    assert _events("") == []


def test_transports_close_quietly(tmp_path):
    transport = StdioTransport(served(tmp_path))
    transport.close()
    transport.close()
    HttpTransport("http://127.0.0.1:9").close()


def test_a_server_at_a_url_that_answers_a_byte_at_a_time_has_the_same_time(http):
    client = McpClient.http(http.url, timeout=0.5)
    http.mode = "drip"
    start = time.monotonic()
    with pytest.raises(McpError, match="did not answer tools/list in 0.5 s"):
        client.tools()
    assert time.monotonic() - start < 3


def test_check_says_a_whatsapp_number_the_server_writes_as_it_was_typed():
    """The desk reads the number in it. What it sends is the digits, which a server that matches the phone
    as typed does not find: that shows here before it shows as a person with no appointments."""
    people = [("whatsapp", "+1 (207) 555-0100"), ("whatsapp", "12075550100"), ("console", "+1 (207)"), ("whatsapp", "ada")]
    listed = [{**GOOD, "person": {"channel": channel, "address": address}} for channel, address in people]
    agenda = answering(
        list_services={"services": [{"name": "Cut", "minutes": 30}]}, find_slots={"slots": []}, list_agenda={"appointments": listed}
    )
    assert agenda.conformance(date(2026, 3, 2)) == [
        "list_agenda: appointments[0].person: `address` is '+1 (207) 555-0100', not the number's digits (12075550100)",
        "list_agenda: appointments[3].person: `address` is 'ada', not the number's digits",
    ]
    assert [b.person.address for b in agenda.between("2026-03-02", "2026-03-06")] == ["12075550100", "12075550100", "+1 (207)", "ada"]
    assert agenda.unread == (), "none of them is an appointment the desk cannot read"
