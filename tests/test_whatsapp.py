"""The WhatsApp channel, against a Graph API that lives on 127.0.0.1: nothing here reaches Meta or a model."""

from __future__ import annotations

import ctypes
import dataclasses
import errno
import hashlib
import hmac
import http.client
import itertools
import json
import logging
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ai_frontdesk import ConfigError, Store, parse_config
from ai_frontdesk import whatsapp
from ai_frontdesk.agenda import Person
from ai_frontdesk.cli import main
from ai_frontdesk.config import WhatsAppConfig
from ai_frontdesk.testing import ScriptedModel, call, say
from ai_frontdesk.whatsapp import (
    BODY_LIMIT,
    Cloud,
    Media,
    Received,
    WhatsApp,
    WhatsAppError,
    explain,
    fields_of,
    parts,
    read,
    server,
    signed,
)

from conftest import CLINIC, lookup, with_mode
from test_config import parsed

PHONE = "106540352242922"
TOKEN, SECRET, VERIFY = "token-for-tests", "app-secret-for-tests", "verify-for-tests"
TEAM, ADA, BO = "15550009999", "12075550100", "12075550101"
ANSWER = "We're open Monday to Friday, 8:00 to 18:00, and Saturday 9:00 to 13:00."
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1200
THEO, CLEANING = "Dr. Theo Lund", "Check-up and cleaning"
REMINDER = (
    "Hi Ada! This is Harbor Dental. You have a Check-up and cleaning with Dr. Theo Lund on Wednesday, March 4, at 10:00. "
    "Can you confirm you're coming?"
)
LATE = "Message failed to send because more than 24 hours have passed since the customer last replied to this number."


class Graph:
    """Meta's Graph API as far as the channel uses it. It keeps what it was asked and answers as the
    documentation shows: a message id for a message, an address for a file and then the file, an `error`
    with a code for what it refuses."""

    def __init__(self):
        self.sent: list[dict] = []
        self.asked: list[str] = []
        self.files: dict[str, bytes] = {}
        self.refuse: dict[str, tuple[int, str]] = {}
        graph = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, status: int, body, kind: str = "application/json") -> None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def allowed(self) -> bool:
                if self.headers.get("Authorization") == f"Bearer {TOKEN}":
                    return True
                self.answer(401, {"error": {"message": "Invalid OAuth access token.", "type": "OAuthException", "code": 190}})
                return False

            def do_GET(self) -> None:
                graph.asked.append(self.path)
                name = self.path.rsplit("/", 1)[-1]
                if not self.allowed():
                    return None
                if name == "NOWHERE":
                    return self.answer(200, {"id": name, "messaging_product": "whatsapp"})
                if name not in graph.files:
                    return self.answer(404, {"error": {"message": "Unsupported get request.", "type": "GraphMethodException", "code": 100}})
                if self.path.startswith("/download/"):
                    return self.answer(200, graph.files[name], "application/octet-stream")
                where = {"url": f"{graph.root}/download/{name}", "mime_type": "image/png", "file_size": len(graph.files[name]), "id": name}
                return self.answer(200, {**where, "messaging_product": "whatsapp"})

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                graph.asked.append(self.path)
                if not self.allowed():
                    return None
                graph.sent.append(body)
                if body["to"] in graph.refuse:
                    code, details = graph.refuse[body["to"]]
                    if not code:
                        return self.answer(502, b"<html>Bad Gateway</html>", "text/html")
                    data = {"messaging_product": "whatsapp", "details": details}
                    error = {"message": f"(#{code}) Refused", "type": "OAuthException", "code": code, "error_data": data}
                    return self.answer(400, {"error": error})
                contacts = [{"input": body["to"], "wa_id": body["to"]}]
                reply = {"messaging_product": "whatsapp", "contacts": contacts, "messages": [{"id": f"wamid.out{len(graph.sent)}"}]}
                return self.answer(200, reply)

            def log_message(self, *args) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.root = f"http://127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def texts(self, to: str) -> list[str]:
        return [m["text"]["body"] for m in self.sent if m["to"] == to and m["type"] == "text"]

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def graph():
    made = Graph()
    yield made
    made.close()


def settings(graph: Graph, **changes) -> WhatsAppConfig:
    return WhatsAppConfig(**{"phone_number_id": PHONE, "api": f"{graph.root}/v26.0", "team": (TEAM,), "wait_seconds": 0, **changes})


@pytest.fixture
def channel_of(desk_of, config, graph):
    """A front desk on the fake Graph API, its model following the script: `channel_of(step, step, whatsapp=settings(...))`."""
    made = []
    default = config

    def make(*steps, config=None, whatsapp=None, **options) -> WhatsApp:
        base = dataclasses.replace(config or default, whatsapp=whatsapp or settings(graph))
        channel = WhatsApp(desk_of(*steps, config=base, **options), Cloud(base.whatsapp, TOKEN, timeout=5), secret=SECRET, verify=VERIFY)
        made.append(channel)
        return channel

    yield make
    for channel in made:
        channel.close()


_ids = itertools.count(1)


def sent_as(kind: str, part: dict, sender: str = ADA, id: str | None = None) -> dict:
    return {"from": sender, "id": id or f"wamid.in{next(_ids)}", "timestamp": "1772460000", "type": kind, kind: part}


def wrote(body: str, sender: str = ADA, id: str | None = None) -> dict:
    return sent_as("text", {"body": body}, sender, id)


def not_delivered(id: str, recipient: str = ADA, code: int = 131047, details: str = LATE) -> dict:
    errors = [{"code": code, "title": "Re-engagement message", "message": "Re-engagement message", "error_data": {"details": details}}]
    return {"id": id, "status": "failed", "timestamp": "1772460000", "recipient_id": recipient, "errors": errors}


def delivery(*messages, statuses: tuple = (), number: str = PHONE, names: dict | None = None) -> dict:
    value: dict = {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "12075550142", "phone_number_id": number}}
    if messages:
        known = names or {ADA: "Ada Byron"}
        value["contacts"] = [
            {"profile": {"name": known.get(m.get("from"))}, "wa_id": m.get("from")} for m in messages if isinstance(m, dict)
        ]
        value["messages"] = list(messages)
    if statuses:
        value["statuses"] = list(statuses)
    return {"object": "whatsapp_business_account", "entry": [{"id": "102290129340398", "changes": [{"value": value, "field": "messages"}]}]}


def sign(body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def post(channel: WhatsApp, payload: dict) -> int:
    body = json.dumps(payload).encode()
    return channel.webhook(body, sign(body))


def told(channel: WhatsApp, request: int = 0) -> str:
    """What the system told the model with the person's message."""
    return channel.desk.model.requests[request]["messages"][1]["content"]


# --- the calls


def test_a_text_goes_out_as_the_api_documents_it(graph):
    assert Cloud(settings(graph), TOKEN).text(ADA, " We open at 8:00. ") == ["wamid.out1"]
    assert graph.asked == [f"/v26.0/{PHONE}/messages"]
    assert graph.sent == [
        {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": ADA,
            "type": "text",
            "text": {"preview_url": False, "body": "We open at 8:00."},
        }
    ]


def test_a_long_text_goes_in_parts_cut_where_it_reads_best(graph):
    assert parts("") == [] and parts("  hi  ") == ["hi"]
    assert parts("a" * 3000 + "\n\n" + "b" * 3000) == ["a" * 3000, "b" * 3000], "at a paragraph"
    assert parts("a" * 3000 + "\n" + "b" * 3000) == ["a" * 3000, "b" * 3000], "else at a line"
    words = " ".join(["word"] * 2000)
    cut = parts(words)
    assert all(len(p) <= 4096 for p in cut) and " ".join(cut) == words, "else at a space"
    assert parts("x" * 5000) == ["x" * 4096, "x" * 904], "else where it must"
    assert Cloud(settings(graph), TOKEN).text(ADA, "a" * 3000 + "\n\n" + "b" * 3000) == ["wamid.out1", "wamid.out2"]
    assert [len(m["text"]["body"]) for m in graph.sent] == [3000, 3000]


def test_a_template_names_its_fields_and_keeps_each_on_one_line(graph):
    cloud = Cloud(settings(graph, language="pt_BR"), TOKEN)
    cloud.template(ADA, "appointment_reminder", {"first_name": "Ada", "service": "Check-up\nand   cleaning"})
    assert graph.sent[0]["type"] == "template" and graph.sent[0]["template"] == {
        "name": "appointment_reminder",
        "language": {"code": "pt_BR"},
        "components": [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "parameter_name": "first_name", "text": "Ada"},
                    {"type": "text", "parameter_name": "service", "text": "Check-up and cleaning"},
                ],
            }
        ],
    }
    cloud.template(ADA, "closed_today", {})
    assert graph.sent[1]["template"] == {"name": "closed_today", "language": {"code": "pt_BR"}}
    assert fields_of("Hi {first_name}! {service} on {weekday}. See you, {first_name}.") == ["first_name", "service", "weekday"]
    assert fields_of("No fields here.") == []


def test_a_file_is_fetched_in_two_requests_and_never_past_the_limit(graph):
    graph.files["MEDIA1"] = b"0123456789"
    cloud = Cloud(settings(graph), TOKEN)
    assert cloud.media("MEDIA1", 100) == b"0123456789"
    assert graph.asked == ["/v26.0/MEDIA1", "/download/MEDIA1"], "where it is, then the file, both with the token"
    assert cloud.media("MEDIA1", 4) == b"01234", "one byte past the limit says it was larger"
    with pytest.raises(WhatsAppError, match="did not say where the file is"):
        cloud.media("NOWHERE", 100)
    with pytest.raises(WhatsAppError, match="Unsupported get request"):
        cloud.media("../NOPE", 100)
    assert graph.asked[-1] == "/v26.0/..%2FNOPE", "an id is one part of the path, whatever is in it"


def test_what_the_api_refuses_is_an_error_with_metas_code_and_words(graph):
    graph.refuse[ADA] = (131030, "Recipient phone number not in allowed list")
    with pytest.raises(WhatsAppError, match="Recipient phone number not in allowed list") as refused:
        Cloud(settings(graph), TOKEN).text(ADA, "hi")
    assert refused.value.code == 131030
    with pytest.raises(WhatsAppError, match="Invalid OAuth access token") as denied:
        Cloud(settings(graph), "another token").text(ADA, "hi")
    assert denied.value.code == 190
    graph.refuse[BO] = (0, "")
    with pytest.raises(WhatsAppError, match="^HTTP 502$") as broken:
        Cloud(settings(graph), TOKEN).text(BO, "hi")
    assert broken.value.code is None, "an answer that is not Meta's own is told by its status"
    assert explain(131047, LATE).startswith("more than 24 hours have passed since the person last wrote") and LATE in explain(131047, LATE)
    assert explain(131047, "").endswith("only an approved template")
    assert explain(131030, "not in allowed list") == "not in allowed list" and explain(None, "") == "WhatsApp gave no reason"


def test_an_api_out_of_reach_is_the_same_error(graph, hangup):
    with pytest.raises(WhatsAppError, match="was not reached"):
        Cloud(settings(graph, api="nowhere://graph"), TOKEN).text(ADA, "hi")
    with pytest.raises(WhatsAppError, match="was not reached"):
        Cloud(settings(graph, api=f"{hangup}/v26.0"), TOKEN, timeout=3).text(ADA, "hi")


# --- the webhook, read


def test_only_what_meta_signed_is_read():
    body = b'{"object":"whatsapp_business_account"}'
    assert signed(SECRET, body, sign(body))
    assert signed(SECRET, body, "sha256=" + sign(body)[7:].upper()), "hex is hex in either case"
    assert not signed(SECRET, body + b" ", sign(body)), "one byte more is another body"
    assert not signed(SECRET, body, sign(body, "another secret"))
    assert not signed(SECRET, body, None) and not signed(SECRET, body, "") and not signed(SECRET, body, "sha1=" + "0" * 40)
    assert not signed(SECRET, body, "sha256=n\u00e3o")
    assert not signed("", body, sign(body, "")), "with no secret set, nothing passes"


def test_a_delivery_is_read_into_what_people_sent():
    received, failed = read(
        delivery(
            wrote("What time do you open?", id="wamid.A"),
            sent_as("image", {"mime_type": "image/jpeg", "sha256": "x", "id": "M1", "caption": "my x-ray"}),
            sent_as("document", {"mime_type": "application/pdf", "id": "M2", "filename": "exam.pdf"}),
            sent_as("button", {"text": "Confirm", "payload": "confirm"}),
            sent_as("interactive", {"type": "button_reply", "button_reply": {"id": "1", "title": "Yes"}}),
            sent_as("interactive", {"type": "list_reply", "list_reply": {"id": "2", "title": "Tuesday 10:00"}}),
            sent_as("audio", {"mime_type": "audio/ogg; codecs=opus", "id": "M3", "voice": True}),
            sent_as("audio", {"mime_type": "audio/mpeg", "id": "M4"}),
            sent_as("video", {"mime_type": "video/mp4", "id": "M5"}),
            sent_as("location", {"latitude": 43.66, "longitude": -70.25}),
            sent_as("reaction", {"message_id": "wamid.A", "emoji": "+1"}),
            sent_as("system", {"body": "User A changed from 1 to 2", "type": "user_changed_number"}),
            sent_as("order", {"catalog_id": "1"}),
            sent_as("image", {"mime_type": "image/jpeg"}),
            sent_as("interactive", {"type": "nfm_reply", "nfm_reply": {"response_json": "{}"}}),
        ),
        PHONE,
    )
    assert failed == []
    assert received[0] == Received(ADA, "wamid.A", "Ada Byron", "What time do you open?")
    assert [(m.text, m.media, m.unread) for m in received[1:]] == [
        ("my x-ray", (Media("M1", "image/jpeg", "photo.jpg"),), ()),
        ("", (Media("M2", "application/pdf", "exam.pdf"),), ()),
        ("Confirm", (), ()),
        ("Yes", (), ()),
        ("Tuesday 10:00", (), ()),
        ("", (), ("a voice message",)),
        ("", (), ("an audio file",)),
        ("", (), ("a video",)),
        ("", (), ("a location",)),
        ("", (), ("a kind of message this channel does not read",)),
        ("", (), ("a kind of message this channel does not read",)),
        ("", (), ("a kind of message this channel does not read",)),
    ], "a reaction and WhatsApp's own news are not messages to answer"


def test_what_is_not_for_this_number_or_not_a_message_is_left_alone():
    assert read(delivery(wrote("hi"), number="999"), PHONE) == ([], []), "another number of the same app"
    other = delivery(wrote("hi"))
    other["entry"][0]["changes"][0]["field"] = "message_template_status_update"
    assert read(other, PHONE) == ([], [])
    assert read({"object": "page", "entry": []}, PHONE) == ([], [])
    for shape in (
        None,
        [],
        "x",
        {"object": "whatsapp_business_account"},
        {"object": "whatsapp_business_account", "entry": [1, {"changes": "x"}]},
    ):
        assert read(shape, PHONE) == ([], [])
    odd = delivery({"type": "text", "text": {"body": "no sender"}}, {"from": ADA, "type": "text", "text": "not a table"}, "not a message")
    odd["entry"][0]["changes"][0]["value"]["contacts"] = "not a list"
    (only,), _ = read(odd, PHONE)
    assert (only.sender, only.id, only.name, only.unread) == (ADA, None, None, ("a kind of message this channel does not read",))


def test_a_delivery_tells_which_messages_of_ours_failed():
    statuses = (
        {"id": "wamid.out1", "status": "delivered", "timestamp": "1", "recipient_id": ADA},
        not_delivered("wamid.out2"),
        {"id": "wamid.out3", "status": "failed", "recipient_id": BO, "errors": [{"code": "x", "title": "Message undeliverable"}]},
        {"id": "wamid.out4", "status": "failed", "recipient_id": BO},
        {"status": "failed"},
        "not a status",
    )
    received, failed = read(delivery(statuses=statuses), PHONE)
    assert received == []
    assert [(f.recipient, f.id, f.code, f.why) for f in failed] == [
        (ADA, "wamid.out2", 131047, LATE),
        (BO, "wamid.out3", None, "Message undeliverable"),
        (BO, "wamid.out4", None, ""),
    ]


# --- people


def test_a_message_is_answered_on_whatsapp(channel_of, graph, config):
    channel = channel_of(lookup(), [say(ANSWER)])
    assert post(channel, delivery(wrote("What time do you open?"))) == 200
    assert graph.texts(ADA) == [config.message("disclosure"), ANSWER]
    contact = channel.desk.store.contact("whatsapp", ADA)
    assert contact.name == "Ada Byron", "the name WhatsApp shows for them"
    assert [m["direction"] for m in channel.desk.store.messages(contact.id)] == ["in", "out", "out"]
    assert graph.texts(TEAM) == [], "an answer the agent may give alone is nothing for the team"


def test_what_meta_did_not_sign_or_is_not_json_is_refused(channel_of, graph):
    channel = channel_of()
    body = json.dumps(delivery(wrote("hi"))).encode()
    assert channel.webhook(body, None) == 401 and channel.webhook(body, sign(body, "another secret")) == 401
    assert channel.webhook(b"not json", sign(b"not json")) == 400
    assert graph.sent == [] and channel.desk.model.requests == []
    assert channel.challenge({"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "7"}) == "7"
    assert channel.challenge({"hub.mode": "subscribe", "hub.verify_token": "a guess", "hub.challenge": "7"}) is None


def test_a_delivery_repeated_is_answered_once(channel_of, graph):
    channel = channel_of(lookup(), [say(ANSWER)])
    payload = delivery(wrote("What time do you open?", id="wamid.same"))
    assert post(channel, payload) == 200 and post(channel, payload) == 200
    assert graph.texts(ADA).count(ANSWER) == 1 and len(channel.desk.model.requests) == 2


def test_messages_sent_close_together_are_one_turn(channel_of, graph, config):
    channel = channel_of(lookup(), [say(ANSWER)], whatsapp=settings(graph, wait_seconds=0.3))
    post(channel, delivery(wrote("hi", id="wamid.first")))
    post(channel, delivery(wrote("hi", id="wamid.first")))
    post(channel, delivery(wrote("what time do you open?")))
    assert graph.sent == [], "nothing yet: they may still be writing"
    assert channel.idle(20)
    assert len(channel.desk.model.requests) == 2, "one turn, not two"
    assert channel.desk.model.requests[0]["messages"][0]["content"][-1]["text"] == "hi\nwhat time do you open?"
    assert graph.texts(ADA) == [config.message("disclosure"), ANSWER]


def test_closing_answers_who_was_still_waiting(channel_of, graph):
    channel = channel_of(lookup(), [say(ANSWER)], whatsapp=settings(graph, wait_seconds=60))
    post(channel, delivery(wrote("hours?")))
    assert not channel.idle(0.05) and graph.sent == []
    channel.close()
    assert graph.texts(ADA)[-1] == ANSWER, "Meta was told the message arrived: it is answered before leaving"
    assert channel.idle(0)


def test_a_photo_is_fetched_and_kept_and_the_team_is_told(channel_of, graph, config, tmp_path):
    filing = dataclasses.replace(config, documents=dataclasses.replace(config.documents, folder=tmp_path / "files"))
    graph.files["M1"] = PNG
    channel = channel_of(
        [call("route", subject="other"), call("file_document", file="file 1", document="exam")], [say("Got it!")], config=filing
    )
    post(channel, delivery(sent_as("image", {"mime_type": "image/png", "sha256": "x", "id": "M1", "caption": "my x-ray"})))
    (kept,) = channel.desk.store.files(1)
    assert kept["name"] == "photo.png" and Path(kept["path"]).read_bytes() == PNG
    assert graph.asked[:2] == ["/v26.0/M1", "/download/M1"]
    assert "The person sent an image (1 KB), kept for the team as file 1" in told(channel)
    (notice,) = graph.texts(TEAM)
    assert notice.startswith('#1 Ada Byron sent a file: "photo.png" (image/png, 1 KB): file 1, filed as Exams and X-rays')
    assert notice.endswith("\n> clear #1")
    assert graph.texts(ADA)[-1] == "Got it!"


def test_a_file_the_business_does_not_take_is_never_fetched(channel_of, graph, config):
    channel = channel_of([call("route", subject="other")], [say("We take photos and PDF files here.")])
    post(channel, delivery(sent_as("image", {"mime_type": "image/webp", "id": "M1"})))
    assert [a for a in graph.asked if "M1" in a] == []
    assert "that was not kept: not a kind of file the business receives here" in told(channel)
    nothing = channel_of(
        [call("route", subject="other")], [say("We don't take files here.")], config=dataclasses.replace(config, documents=None)
    )
    post(nothing, delivery(sent_as("document", {"mime_type": "application/pdf", "id": "M2", "filename": "exam.pdf"}, BO)))
    assert [a for a in graph.asked if "M2" in a] == []
    assert "This business does not receive files here" in told(nothing)


def test_a_file_from_someone_at_the_days_limit_is_never_fetched(channel_of, graph, config, tmp_path):
    documents = dataclasses.replace(config.documents, folder=tmp_path / "files", person_files_day=1)
    graph.files.update(M1=PNG, M2=PNG + b"2", M3=PNG + b"3")
    channel = channel_of(
        [call("route", subject="other")],
        [say("Got it!")],
        [call("route", subject="other")],
        [say("We keep one file a day from each person.")],
        [call("route", subject="other")],
        [say("Got it!")],
        config=dataclasses.replace(config, documents=documents),
    )
    post(channel, delivery(sent_as("image", {"mime_type": "image/png", "id": "M1"})))
    post(channel, delivery(sent_as("image", {"mime_type": "image/png", "id": "M2"})))
    assert [a for a in graph.asked if "M" in a] == ["/v26.0/M1", "/download/M1"], "what is not going to be kept stays with WhatsApp"
    why = "the business keeps up to 1 file from one person in 24 hours, and has that many of theirs"
    assert f"The person sent an image that was not kept: {why}. Tell them so." in json.dumps(channel.desk.model.requests[2])
    assert [f["name"] for f in channel.desk.store.files(1)] == ["photo.png"] and len(list((tmp_path / "files").rglob("*.png"))) == 1
    assert [t for t in graph.texts(TEAM) if "note:" in t] == [
        f"#1 Ada Byron, note: a file the person sent was not kept: {why}. The team is told of it once in 24 hours, however many they send"
        "\n> clear #1"
    ]
    # the limit is each person's: someone else's file is fetched and kept
    post(channel, delivery(sent_as("image", {"mime_type": "image/png", "id": "M3"}, BO), names={BO: "Bo"}))
    assert [a for a in graph.asked if "M3" in a] == ["/v26.0/M3", "/download/M3"] and len(channel.desk.store.files(2)) == 1


def test_a_file_that_cannot_be_fetched_is_the_teams_to_know_and_the_person_is_told(channel_of, graph, config, tmp_path):
    filing = dataclasses.replace(config, documents=dataclasses.replace(config.documents, folder=tmp_path / "files"))
    channel = channel_of([call("route", subject="other")], [say("Your file did not arrive; could you send it again?")], config=filing)
    post(channel, delivery(sent_as("document", {"mime_type": "application/pdf", "id": "GONE", "filename": "exam.pdf"})))
    assert channel.desk.store.files(1) == [] and not (tmp_path / "files").exists()
    assert "the system failed to keep it: a fault on the business's side, not theirs" in told(channel)
    (notice,) = graph.texts(TEAM)
    assert notice == "#1 Ada Byron, note: a file the person sent could not be fetched from WhatsApp: Unsupported get request.\n> clear #1"


def test_what_is_neither_words_nor_a_file_is_said_to_the_agent(channel_of, graph):
    channel = channel_of([call("route", subject="other")], [say("I can't listen to voice messages here. Could you write it?")])
    post(channel, delivery(sent_as("audio", {"mime_type": "audio/ogg; codecs=opus", "id": "M3", "voice": True})))
    assert "The person sent a voice message. This channel cannot pass that on to you or to the team" in told(channel)
    assert channel.desk.store.messages(1)[0]["text"] == "[sent a voice message]"
    assert [a for a in graph.asked if "M3" in a] == [], "and it is not fetched"
    assert graph.texts(ADA)[-1] == "I can't listen to voice messages here. Could you write it?"


# --- what does not go out


def test_a_message_the_api_refuses_becomes_a_note_for_the_team(channel_of, graph, config):
    channel = channel_of(lookup(), [say(ANSWER)])
    graph.refuse[ADA] = (131030, "Recipient phone number not in allowed list")
    post(channel, delivery(wrote("What time do you open?")))
    why = "a message did not go out on WhatsApp (Recipient phone number not in allowed list): it is the team's to pass on"
    assert graph.texts(TEAM) == [f"#1 Ada Byron, note: {why}: {text}\n> clear #1" for text in (config.message("disclosure"), ANSWER)]
    assert [n.kind for w in channel.desk.queue() for n in w.items] == ["alert", "alert"], "and it waits in the queue"


def test_a_failure_reported_later_names_the_message_and_says_what_whatsapp_takes(channel_of, graph):
    channel = channel_of(lookup(), [say(ANSWER)])
    post(channel, delivery(wrote("What time do you open?")))
    late = delivery(statuses=(not_delivered("wamid.out2"),))
    assert post(channel, late) == 200 and post(channel, late) == 200
    (notice,) = graph.texts(TEAM)
    assert notice == (
        "#1 Ada Byron, note: a message did not go out on WhatsApp (more than 24 hours have passed since the person last wrote, "
        f"and WhatsApp then takes only an approved template; WhatsApp said: {LATE}): it is the team's to pass on: {ANSWER}\n> clear #1"
    ), "once, however many times it is reported"
    post(channel, delivery(statuses=(not_delivered("wamid.forgotten", BO, 131026, "Message undeliverable"),)))
    assert (
        graph.texts(TEAM)[-1]
        == "#2, note: a message did not go out on WhatsApp (Message undeliverable): it is the team's to pass on\n> clear #2"
    )


def test_only_the_last_messages_are_remembered(channel_of, graph, monkeypatch):
    monkeypatch.setattr("ai_frontdesk.whatsapp.REMEMBERED", 1)
    channel = channel_of(lookup(), [say(ANSWER)])
    post(channel, delivery(wrote("What time do you open?")))
    post(channel, delivery(statuses=(not_delivered("wamid.out1"),)))
    assert graph.texts(TEAM)[-1].endswith("it is the team's to pass on\n> clear #1"), (
        "the disclosure went out before the answer: its words are gone"
    )
    post(channel, delivery(statuses=(not_delivered("wamid.out2"),)))
    assert graph.texts(TEAM)[-1].endswith(f"it is the team's to pass on: {ANSWER}\n> clear #1")
    assert len(channel._sent) == 1 and len(channel._seen) == 1


def test_what_does_not_reach_the_team_is_logged_and_still_waits(channel_of, graph, config, caplog):
    channel = channel_of(lookup(), [say(ANSWER)], config=with_mode(config, "information", "draft"))
    graph.refuse[TEAM] = (131047, LATE)
    with caplog.at_level(logging.WARNING, logger="ai_frontdesk.whatsapp"):
        post(channel, delivery(wrote("What time do you open?")))
        post(channel, delivery(statuses=(not_delivered("wamid.anything", TEAM),)))
    assert [r.getMessage() for r in caplog.records if r.name == "ai_frontdesk.whatsapp"] == [
        f"a message to the team's number ending in 9999 did not go out: {LATE}",
        f"a message to the team's number ending in 9999 was not delivered: {LATE}",
    ]
    assert [n.kind for w in channel.desk.queue() for n in w.items] == ["draft"], "no note about a note; the draft waits in the queue"


def test_a_message_for_another_channel_is_not_sent_as_if_it_were_a_number(channel_of, graph, agenda, clock):
    agenda.book(Person("console", "ada at the counter", "Ada Byron"), CLEANING, "2026-03-04", "10:00", THEO)
    channel = channel_of(agenda=agenda)
    channel.tick()
    clock.advance(hours=25)
    channel.tick()
    assert [m["to"] for m in graph.sent] == [TEAM]
    assert "a message did not go out on WhatsApp (it is for someone on another channel, `console`)" in graph.texts(TEAM)[0]


def test_a_turn_that_breaks_does_not_take_the_channel_with_it(channel_of, graph, monkeypatch, caplog):
    channel = channel_of(lookup(), [say(ANSWER)])
    monkeypatch.setattr(channel.desk, "receive", lambda *inbound: 1 / 0)
    with caplog.at_level(logging.ERROR, logger="ai_frontdesk.whatsapp"):
        assert post(channel, delivery(wrote("hi"))) == 200
    assert "the channel failed while handling a message" in caplog.text
    assert graph.texts(TEAM) == [
        "the desk, note: the WhatsApp channel failed while handling a message (ZeroDivisionError: division by zero)\n> clear"
    ]
    assert channel.idle(0)
    monkeypatch.undo()
    post(channel, delivery(wrote("What time do you open?")))
    assert graph.texts(ADA)[-1] == ANSWER


def templates_of(graph, to: str) -> list[str]:
    return [m["template"]["name"] for m in graph.sent if m["to"] == to and m["type"] == "template"]


def test_an_answer_sent_after_the_day_passed_waits_for_the_person(channel_of, graph, config, clock):
    waiting = settings(graph, templates={"reply_waiting": "answer_waiting"})
    channel = channel_of(
        lookup(), [say(ANSWER)], lookup(), [say("You're welcome!")], config=with_mode(config, "information", "draft"), whatsapp=waiting
    )
    post(channel, delivery(wrote("What time do you open?")))
    clock.advance(hours=30)
    post(channel, delivery(wrote("send 1", TEAM)))
    assert ANSWER not in graph.texts(ADA) and templates_of(graph, ADA) == ["answer_waiting"]
    assert graph.texts(TEAM)[-1] == "Sent to #1 Ada Byron.", "for the team it went: the person has it as soon as they write"
    post(channel, delivery(wrote("thanks")))
    assert graph.texts(ADA) == [config.message("disclosure"), ANSWER], "what waited went as soon as they wrote"
    assert channel.desk.store.pending_drafts()[0].text == "You're welcome!", "and their new message had its turn"
    post(channel, delivery(wrote("bye")))
    assert graph.texts(ADA).count(ANSWER) == 1, "and only once"


def test_without_the_template_an_answer_after_the_day_is_tried_and_its_failure_told(channel_of, graph, config, clock):
    channel = channel_of(lookup(), [say(ANSWER)], config=with_mode(config, "information", "draft"))
    post(channel, delivery(wrote("What time do you open?")))
    clock.advance(hours=30)
    post(channel, delivery(wrote("send 1", TEAM)))
    assert graph.texts(ADA)[-1] == ANSWER, "WhatsApp decides"
    answered = next(i for i, m in enumerate(graph.sent, 1) if m["to"] == ADA and m.get("text", {}).get("body") == ANSWER)
    post(channel, delivery(statuses=(not_delivered(f"wamid.out{answered}"),)))
    assert "more than 24 hours have passed" in graph.texts(TEAM)[-1] and ANSWER in graph.texts(TEAM)[-1]


def test_an_answer_whatsapp_refused_for_the_day_waits_for_the_person(channel_of, graph, config):
    channel = channel_of(lookup(), [say(ANSWER)], whatsapp=settings(graph, templates={"reply_waiting": "answer_waiting"}))
    post(channel, delivery(wrote("What time do you open?")))
    answered = f"wamid.out{len(graph.sent)}"
    post(channel, delivery(statuses=(not_delivered(answered),)))
    assert templates_of(graph, ADA) == ["answer_waiting"] and graph.texts(TEAM) == []
    assert waiting_for(channel) == [ANSWER]
    post(channel, delivery(statuses=(not_delivered(f"wamid.out{len(graph.sent)}"),)))
    assert "a message did not go out" in graph.texts(TEAM)[-1], "the template failing is the team's to know, and is not tried again"
    assert graph.texts(TEAM)[-1].endswith(f"it is the team's to pass on: {ANSWER}\n> clear #1")
    assert waiting_for(channel) == [], "and the answer the team was told to pass on would go a second time if it still waited"


def waiting_for(channel: WhatsApp, contact: int = 1) -> list[str]:
    """The texts that wait for a person to write, left where they are."""
    rows = channel.desk.store._run("SELECT text FROM held WHERE contact_id = ? AND sent_at IS NULL ORDER BY id", contact)
    return [r["text"] for r in rows]


def test_an_answer_stops_waiting_when_the_person_cannot_be_told_it_waits(channel_of, graph, config, clock):
    """The team is told to pass it on. Still held, it would go out on its own whenever the person next wrote:
    a second time, and by then perhaps days late."""
    waiting = settings(graph, templates={"reply_waiting": "answer_waiting"})
    channel = channel_of(
        lookup(), [say(ANSWER)], lookup(), [say("You're welcome!")], config=with_mode(config, "information", "draft"), whatsapp=waiting
    )
    post(channel, delivery(wrote("What time do you open?")))
    clock.advance(hours=30)
    graph.refuse[ADA] = (132015, "Template is paused")
    post(channel, delivery(wrote("send 1", TEAM)))
    assert graph.texts(TEAM)[-1] == (
        f"#1 Ada Byron, note: a message did not go out on WhatsApp (Template is paused): it is the team's to pass on: {ANSWER}\n> clear #1"
    )
    assert waiting_for(channel) == []
    del graph.refuse[ADA]
    post(channel, delivery(wrote("thanks")))
    assert graph.texts(ADA) == [config.message("disclosure")], "nothing waited for them: the answer is with the team"
    assert channel.desk.store.pending_drafts()[0].text == "You're welcome!", "and their new message had its turn"
    clock.advance(hours=30)
    post(channel, delivery(wrote("send 2", TEAM)))
    assert templates_of(graph, ADA)[-1] == "answer_waiting" and waiting_for(channel) == ["You're welcome!"], (
        "an answer whose template goes out waits as before"
    )


def test_an_answer_refused_for_the_day_whose_template_is_refused_too_is_the_teams_alone(channel_of, graph, config):
    channel = channel_of(
        lookup(), [say(ANSWER)], lookup(), [say("You're welcome!")], whatsapp=settings(graph, templates={"reply_waiting": "answer_waiting"})
    )
    post(channel, delivery(wrote("What time do you open?")))
    answered = f"wamid.out{len(graph.sent)}"
    graph.refuse[ADA] = (132015, "Template is paused")
    post(channel, delivery(statuses=(not_delivered(answered),)))
    (note,) = graph.texts(TEAM)
    assert "more than 24 hours have passed since the person last wrote" in note
    assert "; and the template that says an answer waits did not go out either: Template is paused): it is the team's to pass on" in note
    assert note.endswith(f": {ANSWER}\n> clear #1") and waiting_for(channel) == []
    del graph.refuse[ADA]
    post(channel, delivery(wrote("thanks")))
    assert graph.texts(ADA) == [config.message("disclosure"), ANSWER, "You're welcome!"], (
        "the answer WhatsApp refused is the team's to pass on, and is not sent again behind its back"
    )


def test_a_template_that_fails_after_its_answer_went_is_nothing_to_pass_on(channel_of, graph, config, clock):
    waiting = settings(graph, templates={"reply_waiting": "answer_waiting"})
    channel = channel_of(
        lookup(), [say(ANSWER)], lookup(), [say("You're welcome!")], config=with_mode(config, "information", "draft"), whatsapp=waiting
    )
    post(channel, delivery(wrote("What time do you open?")))
    clock.advance(hours=30)
    post(channel, delivery(wrote("send 1", TEAM)))
    template = f"wamid.out{len(graph.sent)}"
    post(channel, delivery(wrote("thanks")))
    assert graph.texts(ADA)[-1] == ANSWER, "they wrote, and what waited went"
    told = graph.texts(TEAM)
    post(channel, delivery(statuses=(not_delivered(template, code=131026, details="Message undeliverable"),)))
    assert graph.texts(TEAM) == told, "the answer reached them: the team is not sent to pass it on again"


@pytest.mark.parametrize("went", [False, True])
def test_a_template_that_fails_after_a_restart_is_still_the_template_of_its_answer(channel_of, graph, config, clock, went):
    """What tied the template to the answer it told of was in the memory of the process that sent it: to the
    next one the failure was of a message it knew nothing of, so the team got a note with no text in it, and
    the answer still went out on its own whenever the person next wrote."""
    store = Store(":memory:", clock)
    waiting = settings(graph, templates={"reply_waiting": "answer_waiting"})
    drafting = with_mode(config, "information", "draft")
    first = channel_of(lookup(), [say(ANSWER)], lookup(), [say("You're welcome!")], config=drafting, whatsapp=waiting, store=store)
    post(first, delivery(wrote("What time do you open?")))
    clock.advance(hours=30)
    post(first, delivery(wrote("send 1", TEAM)))
    template = f"wamid.out{len(graph.sent)}"
    failed = delivery(statuses=(not_delivered(template, code=131026, details="Message undeliverable"),))
    kept = [r["key"] for r in store._run("SELECT key FROM meta WHERE key LIKE 'whatsapp:told_of:%'")]
    assert kept == ["whatsapp:told_of:" + template], "the one message that told of an answer, of all that went out"
    if went:
        post(first, delivery(wrote("thanks")))
        assert graph.texts(ADA)[-1] == ANSWER, "they wrote, and what waited went"
    first.close()
    told = graph.texts(TEAM)
    again = channel_of(lookup(), [say("You're welcome!")], config=drafting, whatsapp=waiting, store=store)
    post(again, failed)
    note = f"#1 Ada Byron, note: a message did not go out on WhatsApp (Message undeliverable): it is the team's to pass on: {ANSWER}\n> clear #1"
    assert graph.texts(TEAM)[len(told) :] == ([] if went else [note]), "with its words, unless they reached the person"
    assert waiting_for(again) == []
    again.close()
    told = graph.texts(TEAM)
    third = channel_of(lookup(), [say("You're welcome!")], config=drafting, whatsapp=waiting, store=store)
    post(third, failed)
    assert graph.texts(TEAM) == told, "reported once more, to one more process: the answer is the team's already"
    if not went:
        clock.advance(hours=72)
        post(third, delivery(wrote("thanks")))
        assert ANSWER not in graph.texts(ADA), "and it does not go out on its own as well"


@pytest.mark.parametrize("gone", ["passed on", "forgotten"])
def test_a_late_failure_touches_no_answer_but_the_one_its_template_told_of(channel_of, graph, config, clock, gone):
    """The number of an answer that no longer waited was given to the next one kept, someone else's: WhatsApp's
    second word on the first one's template gave the team that answer as Ada's, and Bo never got it."""
    store = Store(":memory:", clock)
    waiting = settings(graph, templates={"reply_waiting": "answer_waiting"})
    drafting, names = with_mode(config, "information", "draft"), {ADA: "Ada Byron", BO: "Bo Li"}
    first = channel_of(lookup(), [say(ANSWER)], lookup(), [say(ANSWER)], config=drafting, whatsapp=waiting, store=store)
    post(first, delivery(wrote("What time do you open?"), names=names))
    post(first, delivery(wrote("What time do you open?", BO), names=names))
    clock.advance(hours=30)
    post(first, delivery(wrote("send 1", TEAM)))
    template = f"wamid.out{len(graph.sent) - [m['to'] for m in reversed(graph.sent)].index(ADA)}"
    failed = delivery(statuses=(not_delivered(template, code=131026, details="Message undeliverable"),))
    if gone == "passed on":
        post(first, failed)
    else:
        store.forget(1)
    bos = "Bo, your implant is on Friday."
    post(first, delivery(wrote(f"send 2 {bos}", TEAM)))
    assert waiting_for(first, 2) == [bos]
    first.close()
    told = len(graph.texts(TEAM))
    again = channel_of(config=drafting, whatsapp=waiting, store=store)
    post(again, failed)
    assert waiting_for(again, 2) == [bos], "it still waits for the one it is for"
    assert not any(bos in text for text in graph.texts(TEAM)[told:])


def test_a_message_kept_before_meta_was_answered_is_answered_after_a_restart(channel_of, graph, config, clock):
    store = Store(":memory:", clock)
    first = channel_of(whatsapp=settings(graph, wait_seconds=60), store=store)
    post(first, delivery(wrote("What time do you open?", id="wamid.kept")))
    # the process stops before the turn: nothing is answered, and the message is in the store
    with first._lock:
        for timer in first._timers.values():
            timer.cancel()
        first._timers.clear()
        first._waiting.clear()
    assert graph.sent == [] and len(store.inbox("whatsapp")) == 1
    again = channel_of(lookup(), [say(ANSWER)], whatsapp=settings(graph, wait_seconds=0.05), store=store)
    again.start()
    assert again.idle(20)
    assert graph.texts(ADA) == [config.message("disclosure"), ANSWER] and store.inbox("whatsapp") == []
    again.close()
    again.start()
    assert again.idle(20) and graph.texts(ADA).count(ANSWER) == 1, "taken once"


def test_closing_does_not_wait_forever_for_a_turn_that_hangs(channel_of, graph, caplog):
    release = threading.Event()
    channel = channel_of(lookup(), [say(ANSWER)], whatsapp=settings(graph, wait_seconds=0.01))
    answer = channel.desk.model.respond

    def hanging(**request):
        release.wait(30)
        return answer(**request)

    channel.desk.model.respond = hanging
    post(channel, delivery(wrote("hours?")))
    assert not channel.idle(0.3)
    assert channel.health() == (200, {"waiting": 0, "running": 1, "closing": False})
    with caplog.at_level(logging.WARNING, logger="ai_frontdesk.whatsapp"):
        assert channel.close(timeout=0.2) is False
    assert "1 turn(s) unfinished" in caplog.text and channel.health()[0] == 503
    assert all(w.daemon for w in channel._workers), "a turn that never ends cannot keep the process from leaving"
    release.set()
    assert channel.idle(20)


# --- the messages the desk starts


@pytest.fixture
def reminding(channel_of, graph, agenda):
    """Ada's check-up on Wednesday at 10:00, and a desk that has seen it: the reminder is due on Tuesday at 10:00."""

    def make(**whatsapp) -> WhatsApp:
        agenda.book(Person("whatsapp", ADA, "Ada Byron"), CLEANING, "2026-03-04", "10:00", THEO)
        channel = channel_of(lookup(), [say(ANSWER)], agenda=agenda, whatsapp=settings(graph, **whatsapp))
        channel.tick()
        return channel

    return make


def test_a_started_message_goes_as_its_template_to_someone_who_has_not_written(reminding, graph, clock):
    channel = reminding(templates={"reminder": "appointment_reminder"}, language="en")
    clock.advance(hours=25)
    channel.tick()
    (sent,) = graph.sent
    assert sent["to"] == ADA and sent["type"] == "template"
    assert sent["template"]["name"] == "appointment_reminder" and sent["template"]["language"] == {"code": "en"}
    assert {p["parameter_name"]: p["text"] for p in sent["template"]["components"][0]["parameters"]} == {
        "first_name": "Ada",
        "service": CLEANING,
        "professional": THEO,
        "weekday": "Wednesday",
        "date": "March 4",
        "time": "10:00",
    }, "the fields the approved text uses, and no other"
    assert channel.desk.store.messages(1)[-1]["text"] == REMINDER, "on record as the text the template stands for"


def test_inside_the_day_after_they_wrote_it_goes_as_plain_text(reminding, graph, clock):
    channel = reminding(templates={"reminder": "appointment_reminder"})
    clock.advance(hours=2)
    post(channel, delivery(wrote("What time do you open?")))
    clock.advance(hours=23)
    channel.tick()
    assert graph.sent[-1]["type"] == "text" and graph.texts(ADA)[-1] == REMINDER


def test_a_started_message_with_no_template_goes_as_text_and_whatsapp_decides(reminding, graph, clock):
    channel = reminding()
    clock.advance(hours=25)
    channel.tick()
    assert [(m["to"], m["type"]) for m in graph.sent] == [(ADA, "text")] and graph.texts(ADA) == [REMINDER]


def test_a_template_is_not_sent_with_a_field_left_empty(channel_of, graph, agenda, clock):
    agenda.book(Person("whatsapp", BO), CLEANING, "2026-03-04", "10:00", THEO)
    channel = channel_of(agenda=agenda, whatsapp=settings(graph, templates={"reminder": "appointment_reminder"}))
    channel.tick()
    clock.advance(hours=25)
    channel.tick()
    assert [m["to"] for m in graph.sent] == [TEAM], "nothing went to the person"
    assert "the template `appointment_reminder` needs first_name, and there is nothing to fill it with" in graph.texts(TEAM)[0]


def test_a_pass_that_fails_is_logged_and_the_next_one_runs(channel_of, graph, monkeypatch, caplog):
    channel = channel_of(whatsapp=settings(graph, tick_minutes=0.001))
    passes = []

    def broken():
        passes.append(1)
        raise RuntimeError("the agenda went away")

    monkeypatch.setattr(channel.desk, "tick", broken)
    with caplog.at_level(logging.ERROR, logger="ai_frontdesk.whatsapp"):
        channel.start()
        for _ in range(500):
            if len(passes) >= 2:
                break
            threading.Event().wait(0.02)
        channel.close()
    assert len(passes) >= 2 and "a pass over the agenda failed" in caplog.text


# --- the team


def test_the_team_reads_a_draft_on_its_own_number_and_sends_it_from_there(channel_of, graph, config):
    channel = channel_of(lookup(), [say(ANSWER)], config=with_mode(config, "information", "draft"))
    post(channel, delivery(wrote("What time do you open?")))
    assert graph.texts(ADA) == [config.message("disclosure")], "the reply waits"
    assert graph.texts(TEAM) == [f"#1 Ada Byron, draft 1 [information]:\n{ANSWER}\n> send 1 | send 1 new text | drop 1 reason"]
    post(channel, delivery(wrote("send 1", TEAM)))
    assert graph.texts(ADA)[-1] == ANSWER and graph.texts(TEAM)[-1] == "Sent to #1 Ada Byron."
    assert channel.desk.queue() == []


def test_a_notice_reaches_a_team_number_that_has_not_written_as_its_template(channel_of, graph, config, clock):
    notices = settings(graph, templates={"team_notice": "front_desk_notice"})
    channel = channel_of(
        lookup(), [say(ANSWER)], lookup(), [say(ANSWER)], config=with_mode(config, "information", "draft"), whatsapp=notices
    )
    post(channel, delivery(wrote("What time do you open?")))
    (sent,) = [m for m in graph.sent if m["to"] == TEAM]
    assert sent["type"] == "template" and sent["template"]["name"] == "front_desk_notice"
    assert sent["template"]["components"][0]["parameters"] == [
        {"type": "text", "parameter_name": "what", "text": "#1 Ada Byron, draft 1 [information]"}
    ]
    post(channel, delivery(wrote("queue", TEAM)))
    post(channel, delivery(wrote("And on Saturday?")))
    assert graph.texts(TEAM)[-1].startswith("#1 Ada Byron, draft 2"), "it wrote: the next notice is the notice itself"
    clock.advance(hours=25)
    channel.desk.discard(2, "answered by phone", again=False)
    post(channel, delivery(wrote("Thanks!")))
    assert [m["type"] for m in graph.sent if m["to"] == TEAM][-1] == "template", "a day later, the template again"


def test_a_notice_whatsapp_refused_for_the_day_goes_again_as_the_template(channel_of, graph, config):
    notices = settings(graph, templates={"team_notice": "front_desk_notice"})
    channel = channel_of(lookup(), [say(ANSWER)], config=with_mode(config, "information", "draft"), whatsapp=notices)
    post(channel, delivery(wrote("queue", TEAM)))
    post(channel, delivery(wrote("What time do you open?")))
    notice = next(i for i, m in enumerate(graph.sent, 1) if m["to"] == TEAM and m["type"] == "text" and "draft 1" in m["text"]["body"])
    post(channel, delivery(statuses=(not_delivered(f"wamid.out{notice}", recipient=TEAM),)))
    assert graph.sent[-1]["to"] == TEAM and graph.sent[-1]["type"] == "template"


def test_what_the_team_writes_is_never_a_person_to_answer(channel_of, graph):
    channel = channel_of()
    post(channel, delivery(wrote("what time do you open?", TEAM)))
    (shown,) = graph.texts(TEAM)
    assert "queue" in shown and "send 12" in shown and "say #5 text" in shown
    assert channel.desk.model.requests == []
    assert channel.desk.store._one("SELECT COUNT(*) AS n FROM contacts")["n"] == 0, "and the team's number is not on record as a contact"


def test_a_command_delivered_twice_is_done_once(channel_of, graph):
    channel = channel_of([call("route", subject="prices")])
    post(channel, delivery(wrote("how much is an implant?", BO), names={BO: "Bo Li"}))
    said = delivery(wrote("say #1 It depends on an evaluation: can you come by on Tuesday?", TEAM, id="wamid.team1"))
    assert post(channel, said) == 200 and post(channel, said) == 200
    assert graph.texts(BO).count("It depends on an evaluation: can you come by on Tuesday?") == 1


CUT = (
    "The desk started again in the middle of this line, and cannot tell how far it got. It is not done again on its own: check what was "
    "done, and write it again if it was not: "
)


def test_a_line_the_process_died_in_the_middle_of_is_said_to_the_team_when_it_is_delivered_again(channel_of, graph, clock):
    """The id of a line is kept before the line is done, so that it is done once. A process that died between
    the two left a line that was never done and, delivered again, was dropped without a word: the team took
    its `say` for sent."""
    store = Store(":memory:", clock)
    first = channel_of([call("route", subject="prices")], store=store)
    post(first, delivery(wrote("how much is an implant?", BO, id="wamid.bo1"), names={BO: "Bo Li"}))
    said = delivery(wrote("say #1 It depends\non an evaluation. " + "x" * 60, TEAM, id="wamid.team1"))

    class Killed(BaseException):
        pass

    def dying(line):
        raise Killed()

    first.team.handle = dying
    with pytest.raises(Killed):
        post(first, said)
    again = channel_of(store=store)
    graph.sent.clear()
    assert post(again, said) == 200
    assert graph.texts(BO) == [], "it is not done again: part of it may have been"
    assert graph.texts(TEAM) == [CUT + "say #1 It depends on an evaluation. " + "x" * 44 + "..."]
    assert post(again, said) == 200 and len(graph.sent) == 1, "said once"
    again.close()
    assert post(channel_of(store=store), said) == 200 and len(graph.sent) == 1, "to whichever process"


def test_a_line_that_failed_and_was_told_is_not_said_to_have_been_cut_short(channel_of, graph):
    channel = channel_of([call("route", subject="prices")])
    post(channel, delivery(wrote("how much is an implant?", BO, id="wamid.bo1"), names={BO: "Bo Li"}))
    said = delivery(wrote("say #1 It depends on an evaluation.", TEAM, id="wamid.team1"))
    handle, got = channel.team.handle, graph.texts(BO)
    channel.team.handle = lambda line: 1 / 0
    post(channel, said)
    (told,) = graph.texts(TEAM)[1:]
    assert "the WhatsApp channel failed while handling a message (ZeroDivisionError" in told
    channel.team.handle = handle
    assert post(channel, said) == 200 and len(graph.texts(TEAM)) == 2 and graph.texts(BO) == got, (
        "this process began it, and said how it ended"
    )


def test_a_command_delivered_again_after_a_restart_is_still_done_once(channel_of, graph, clock):
    """Meta delivers again what it is not sure arrived, and a process going down is when it is not sure."""
    store = Store(":memory:", clock)
    first = channel_of([call("route", subject="prices")], store=store)
    asked = delivery(wrote("how much is an implant?", BO, id="wamid.bo1"), names={BO: "Bo Li"})
    said = delivery(wrote("say #1 It depends on an evaluation.", TEAM, id="wamid.team1"))
    guided = delivery(wrote("guide information Always mention the parking.", TEAM, id="wamid.team2"))
    assert [post(first, d) for d in (asked, said, guided)] == [200, 200, 200]
    first.close()
    again = channel_of(store=store)
    graph.sent.clear()
    assert [post(again, d) for d in (asked, said, guided)] == [200, 200, 200]
    assert graph.sent == [], "nobody is written to a second time: not the person, and not the team with what the line did"
    assert len(again.desk.guidance()) == 1 and again.desk.model.requests == []
    post(again, delivery(wrote("say #1 It depends on an evaluation.", TEAM, id="wamid.team3")))
    assert graph.texts(BO) == ["It depends on an evaluation."], "the same words under another id are the team saying them again"
    unnamed = {**wrote("guide other Greet people by their name.", TEAM), "id": ""}
    post(again, delivery(unnamed))
    post(again, delivery(unnamed))
    assert len(again.desk.guidance("other")) == 2, "a line that came with no id cannot be told from a new one, and is done"
    assert again.desk.store.touched("whatsapp:done:wamid.team3") and not again.desk.store.touched("whatsapp:done:None"), "nor kept as ended"


def test_the_team_takes_a_conversation_and_gives_it_back(channel_of, graph, config):
    channel = channel_of([call("route", subject="prices")], lookup(), [say(ANSWER)])
    post(channel, delivery(wrote("how much is an implant?")))
    assert graph.texts(ADA) == [config.message("disclosure"), config.message("prices")]
    (called,) = graph.texts(TEAM)
    assert called.startswith("#1 Ada Byron needs a person [prices]: ") and called.endswith("\n> say #1 text | back #1")
    post(channel, delivery(wrote("are you there?")))
    assert graph.texts(TEAM)[-1] == "#1 Ada Byron wrote: are you there?\n> say #1 text | back #1"
    post(channel, delivery(wrote("say #1 From 900 dollars, after an evaluation.", TEAM)))
    assert graph.texts(ADA)[-1] == "From 900 dollars, after an evaluation."
    post(channel, delivery(wrote("back #1", TEAM)))
    assert graph.texts(TEAM)[-1] == "The agent has #1 Ada Byron's conversation again." and channel.desk.queue() == []
    post(channel, delivery(wrote("and what time do you open?")))
    assert graph.texts(ADA)[-1] == ANSWER


def test_an_emergency_while_the_team_has_the_conversation_reaches_its_number_as_urgent(channel_of, graph, config):
    channel = channel_of([call("route", subject="prices")], whatsapp=settings(graph, templates={"team_notice": "front_desk_notice"}))
    post(channel, delivery(wrote("how much is an implant?")))
    post(channel, delivery(wrote("my gum is bleeding a lot")))
    assert graph.texts(ADA)[-1] == config.message("emergency")
    urgent = 'URGENT. #1 Ada Byron needs a person [emergency]: the person wrote "bleeding" while the team had the conversation'
    quiet = [m for m in graph.sent if m["to"] == TEAM][-1]
    assert quiet["template"]["components"][0]["parameters"] == [{"type": "text", "parameter_name": "what", "text": urgent}], (
        "a number that has not written is told it is urgent, and why, in the one line a template carries"
    )
    post(channel, delivery(wrote("queue", TEAM)))
    post(channel, delivery(wrote("it will not stop bleeding")))
    assert graph.texts(TEAM)[-1] == f"{urgent}\nThey wrote: it will not stop bleeding\n> say #1 text | back #1"


# --- over HTTP


@pytest.fixture
def listening(channel_of):
    made = []

    def make(*steps, **options) -> tuple[WhatsApp, str]:
        channel = channel_of(*steps, **options)
        listener = server(channel, "127.0.0.1", 0)
        threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        made.append(listener)
        return channel, f"http://127.0.0.1:{listener.server_address[1]}"

    yield make
    for listener in made:
        listener.shutdown()
        listener.server_close()


def ask(url: str, body: bytes | None = None, headers: dict | None = None) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers or {}), timeout=10) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.read().decode()


def test_meta_checks_the_address_with_the_token_that_was_set(listening):
    _, at = listening()
    assert ask(f"{at}/webhook?hub.mode=subscribe&hub.verify_token={VERIFY}&hub.challenge=1158201444") == (200, "1158201444")
    assert ask(f"{at}/webhook?hub.mode=subscribe&hub.verify_token=a-guess&hub.challenge=1158201444") == (403, "")
    assert ask(f"{at}/webhook?hub.mode=unsubscribe&hub.verify_token={VERIFY}&hub.challenge=1") == (403, "")
    assert ask(f"{at}/webhook") == (403, "") and ask(f"{at}/") == (404, "") and ask(f"{at}/webhook/x") == (404, "")


def test_a_delivery_over_http_is_answered_on_whatsapp(listening, graph):
    channel, at = listening(lookup(), [say(ANSWER)])
    body = json.dumps(delivery(wrote("What time do you open?"))).encode()
    assert ask(f"{at}/webhook", body, {"X-Hub-Signature-256": sign(body), "Content-Type": "application/json"}) == (200, "")
    assert graph.texts(ADA)[-1] == ANSWER
    assert ask(f"{at}/webhook", body, {"X-Hub-Signature-256": sign(body, "a guess")})[0] == 401
    assert ask(f"{at}/webhook", body)[0] == 401, "unsigned"
    assert ask(f"{at}/elsewhere", body, {"X-Hub-Signature-256": sign(body)})[0] == 404
    assert len(channel.desk.model.requests) == 2, "only the signed one was read"


def test_whatever_watches_the_process_asks_it_how_it_is(listening):
    channel, at = listening()
    assert ask(f"{at}/health") == (200, json.dumps({"waiting": 0, "running": 0, "closing": False}))
    channel.close()
    assert ask(f"{at}/health")[0] == 503


def test_a_body_too_large_or_of_no_stated_length_is_refused_unread(listening):
    channel, at = listening()
    host, port = at.removeprefix("http://").split(":")
    for headers, status in (({"Content-Length": str(BODY_LIMIT + 1)}, 413), ({}, 411), ({"Content-Length": "many"}, 411)):
        connection = http.client.HTTPConnection(host, int(port), timeout=10)
        connection.putrequest("POST", "/webhook")
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.endheaders()
        assert connection.getresponse().status == status
        connection.close()
    assert channel.desk.model.requests == []


def test_a_stated_length_that_is_no_number_is_refused_with_an_answer_too(listening):
    """`str.isdigit` takes "²" for a digit and `int` does not, and `int` gives up on thousands of digits: either was
    an error in the request's thread and no answer at all, to anyone who asked: it comes before the signature."""
    _, at = listening()
    host, port = at.removeprefix("http://").split(":")
    for stated, status in (("\u00b2", 411), ("1\u00b2", 411), ("9" * 5000, 413), ("9" * 19, 413)):
        connection = http.client.HTTPConnection(host, int(port), timeout=10)
        connection.putrequest("POST", "/webhook")
        connection.putheader("Content-Length", stated)
        connection.endheaders()
        assert connection.getresponse().status == status, stated[:20]
        connection.close()
    assert ask(f"{at}/webhook", b"{}", {"X-Hub-Signature-256": sign(b"{}")})[0] == 200, "and a delivery after them is taken as ever"


def test_a_fault_while_reading_a_delivery_is_a_500_and_is_logged(listening, monkeypatch, caplog):
    channel, at = listening()
    monkeypatch.setattr(channel, "webhook", lambda body, signature: 1 / 0)
    with caplog.at_level(logging.ERROR, logger="ai_frontdesk.whatsapp"):
        assert ask(f"{at}/webhook", b"{}", {"X-Hub-Signature-256": sign(b"{}")})[0] == 500
    assert "a delivery from Meta could not be read" in caplog.text


def closed_within(connection: socket.socket, seconds: float, answer: list | None = None) -> float | None:
    """How long the server took to close the connection, or None if it was still open after `seconds`. What
    it answered, if anything, goes in `answer`."""
    start = time.monotonic()
    connection.settimeout(seconds)
    try:
        while data := connection.recv(1024):
            if answer is not None:
                answer.append(data)
    except TimeoutError:
        return None
    except ConnectionError:
        pass
    return time.monotonic() - start


def opened(at: str, start: bytes) -> socket.socket:
    host, port = at.removeprefix("http://").split(":")
    connection = socket.create_connection((host, int(port)), timeout=5)
    connection.sendall(start)
    return connection


SLOW = b"POST /webhook HTTP/1.1\r\nHost: x\r\nX-Hub-Signature-256: sha256=00\r\nContent-Length: 1000\r\n\r\n0123456789"


@pytest.mark.parametrize("stalls_in", ["the body", "the headers", "the request line"])
def test_a_client_that_stops_writing_is_closed(listening, monkeypatch, stalls_in):
    monkeypatch.setattr(whatsapp, "READ_SECONDS", 0.3, raising=False)
    channel, at = listening()
    start = {"the body": SLOW, "the headers": SLOW[:40], "the request line": b"POST /web"}[stalls_in]
    with opened(at, start) as connection:
        took = closed_within(connection, 5)
    assert took is not None and took < 3
    assert channel.desk.model.requests == []


def test_a_client_that_writes_a_byte_at_a_time_is_closed_when_its_time_is_up(listening, monkeypatch):
    monkeypatch.setattr(whatsapp, "READ_SECONDS", 0.3, raising=False)
    monkeypatch.setattr(whatsapp, "REQUEST_SECONDS", 0.8, raising=False)
    _, at = listening()
    start = time.monotonic()
    with opened(at, SLOW) as connection:
        try:
            for _ in range(60):  # never quiet for long, and never done
                connection.sendall(b"x")
                time.sleep(0.05)
        except ConnectionError:
            pass
        took = closed_within(connection, 5)
    assert took is not None and time.monotonic() - start < 2, "closed while it still wrote, not by the silence after its 3 seconds"


def test_connections_past_the_limit_are_closed_and_the_next_are_served(listening, monkeypatch):
    monkeypatch.setattr(whatsapp, "READ_SECONDS", 0.5, raising=False)
    monkeypatch.setattr(whatsapp, "CONNECTIONS", 2, raising=False)
    _, at = listening()
    held = [opened(at, b"POST /web") for _ in range(2)]
    time.sleep(0.1)
    try:
        with opened(at, b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n") as third:
            answer = []
            assert closed_within(third, 0.3, answer) is not None and answer == [], "closed unanswered while two are served"
    finally:
        for connection in held:
            connection.close()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if ask(f"{at}/health")[0] == 200:
                break
        except (ConnectionError, urllib.error.URLError):
            time.sleep(0.05)
    else:
        pytest.fail("not served once the others were closed")


def test_an_unsigned_body_is_drained_and_never_reaches_the_channel(listening, monkeypatch):
    channel, at = listening()
    reads = []
    monkeypatch.setattr(channel, "webhook", lambda body, signature: reads.append(body) or 200)
    body = b"x" * 200_000
    assert ask(f"{at}/webhook", body)[0] == 401
    assert ask(f"{at}/elsewhere", body)[0] == 404
    assert reads == []


def test_a_body_that_cannot_be_a_delivery_is_read_and_none_of_it_is_kept(channel_of):
    """Anyone can post five megabytes with no signature, as often as they like: each is read off the connection,
    which a body left unread would reset, and never held whole."""
    listener = server(channel_of(), "127.0.0.1", 0)
    handler, kept = listener.RequestHandlerClass, []
    read = handler._body
    handler._body = lambda self, length, keep: kept.append(read(self, length, keep)) or kept[-1]
    threading.Thread(target=listener.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    at, body = f"http://127.0.0.1:{listener.server_address[1]}", b"x" * 200_000
    try:
        assert ask(f"{at}/webhook", body)[0] == 401
        assert ask(f"{at}/elsewhere", body, {"X-Hub-Signature-256": sign(body)})[0] == 404
        assert kept == [b"", b""]
        signed = json.dumps(delivery()).encode()
        assert ask(f"{at}/webhook", signed, {"X-Hub-Signature-256": sign(signed)})[0] == 200
        assert kept[-1] == signed, "the control: one that may be a delivery is kept, to be checked"
    finally:
        listener.shutdown()
        listener.server_close()


def test_the_verify_token_is_never_logged(listening, caplog):
    _, at = listening()
    with caplog.at_level(logging.DEBUG, logger="ai_frontdesk.whatsapp"):
        ask(f"{at}/webhook?hub.mode=subscribe&hub.verify_token={VERIFY}&hub.challenge=1")
    assert "GET /webhook" in caplog.text and VERIFY not in caplog.text


# --- the configuration and the command

TABLE = {"phone_number_id": PHONE, "team": ["+1 (555) 000-9999"]}
WHATSAPP = f'\n[whatsapp]\nphone_number_id = "{PHONE}"\nteam = ["+1 (555) 000-9999"]\n'


def test_the_whatsapp_table(tmp_path):
    table = {**TABLE, "language": "pt_BR", "wait_seconds": 2.5, "templates": {"disclosure": "frontdesk_hello"}}
    w = parse_config(parsed(whatsapp=table), tmp_path).whatsapp
    assert (w.phone_number_id, w.team, w.language, w.wait_seconds, w.templates) == (
        PHONE,
        (TEAM,),
        "pt_BR",
        2.5,
        {"disclosure": "frontdesk_hello"},
    )
    assert (w.token_env, w.secret_env, w.verify_env) == ("WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN")
    w = parse_config(parsed(whatsapp={**TABLE, "api": "https://graph.facebook.com/v27.0/"}), tmp_path).whatsapp
    assert w.api == "https://graph.facebook.com/v27.0" and w.tick_minutes == 5 and w.wait_seconds == 8 and w.language == "en_US"
    assert parse_config(parsed(), tmp_path).whatsapp is None
    for table, error in [
        ({"phone_number_id": PHONE}, "`team` lists the team's own phone numbers"),
        ({"phone_number_id": PHONE, "team": ["no digits"]}, "`team` lists the team's own phone numbers"),
        ({"team": ["1555"]}, "phone_number_id"),
        ({**TABLE, "token": "EAAG..."}, "token"),
        ({**TABLE, "templates": {"nothing": "x"}}, "[messages] has no 'nothing'"),
        ({**TABLE, "templates": {"disclosure": 3}}, "maps a key of [messages]"),
        ({**TABLE, "templates": "disclosure"}, "maps a key of [messages]"),
        ({**TABLE, "wait_seconds": -1}, "wait_seconds"),
    ]:
        with pytest.raises(ConfigError) as raised:
            parse_config(parsed(whatsapp=table), tmp_path)
        assert error in str(raised.value)


def test_a_configuration_cannot_ask_for_the_turn_inside_the_delivery(tmp_path, graph):
    """`wait_seconds` at 0 runs the turn inside Meta's call, with nothing kept for a restart: a mode for tests,
    which build the table in code. A file that asks for it is refused, with the least it may ask for."""
    for wait in (0, 0.0, 0.05, -1, True, "8"):
        with pytest.raises(ConfigError) as raised:
            parse_config(parsed(whatsapp={**TABLE, "wait_seconds": wait}), tmp_path)
        assert str(raised.value) == "[whatsapp]: `wait_seconds` must be a number, from 0.1 to 60"
    for wait in (0.1, 1, 8.5):
        assert parse_config(parsed(whatsapp={**TABLE, "wait_seconds": wait}), tmp_path).whatsapp.wait_seconds == wait
    assert settings(graph).wait_seconds == 0, "the tests' own way in: a table built in code"


def test_a_configuration_cannot_ask_for_a_wait_that_never_ends(tmp_path):
    """`wait_seconds = inf` was taken, and the timer that waits it died in its thread: Meta got its 200, and the
    person no answer. A minute is the most a file may ask for, and TOML's `inf` and `nan` are no time at all:
    as `tick_minutes`, the first is a pass that never comes and the second a pass with no pause."""
    for wait in (60.5, 3600, 1e308, 10**400):
        with pytest.raises(ConfigError) as raised:
            parse_config(parsed(whatsapp={**TABLE, "wait_seconds": wait}), tmp_path)
        assert str(raised.value) == "[whatsapp]: `wait_seconds` must be a number, from 0.1 to 60"
    assert parse_config(parsed(whatsapp={**TABLE, "wait_seconds": 60}), tmp_path).whatsapp.wait_seconds == 60
    for key, span in (("wait_seconds", "from 0.1 to 60"), ("tick_minutes", "from 0.1 to 1440")):
        for written in ("inf", "+inf", "-inf", "nan"):
            with pytest.raises(ConfigError) as raised:
                parse_config(parsed(whatsapp={**TABLE, **tomllib.loads(f"{key} = {written}")}), tmp_path)
            assert str(raised.value) == f"[whatsapp]: `{key}` must be a number, {span}, and {written.lstrip('+')} is not one"


def test_a_configuration_cannot_ask_for_a_pass_a_timer_cannot_wait_for(tmp_path):
    """A wait above what the platform's timer takes (some 49 days on Windows) killed the thread that makes the
    passes, and the desk made none. A day is the most: a reminder is told in hours."""
    for minutes in (1440.5, 71_583, 1e308):
        with pytest.raises(ConfigError) as raised:
            parse_config(parsed(whatsapp={**TABLE, "tick_minutes": minutes}), tmp_path)
        assert str(raised.value) == "[whatsapp]: `tick_minutes` must be a number, from 0.1 to 1440"
    assert parse_config(parsed(whatsapp={**TABLE, "tick_minutes": 1440}), tmp_path).whatsapp.tick_minutes == 1440


def test_the_templates_the_channel_sends_of_its_own_take_only_what_it_has(tmp_path):
    own = {"team_notice": "front_desk_notice", "reply_waiting": "answer_waiting"}
    texts = {
        "messages__team_notice": "Something waits at the front desk: {what}. Reply here to see it.",
        "messages__reply_waiting": "We answered you. Reply here to read it.",
    }
    assert parse_config(parsed(whatsapp={**TABLE, "templates": own}, **texts), tmp_path).whatsapp.templates == own
    for key, text, error in [
        ("team_notice", "For {name}: {what}", "`team_notice` can use only {what}, and it uses {name}"),
        ("reply_waiting", "Hi {first_name}, we answered.", "`reply_waiting` can use no field, and it uses {first_name}"),
    ]:
        with pytest.raises(ConfigError) as raised:
            parse_config(parsed(whatsapp={**TABLE, "templates": own}, **{**texts, f"messages__{key}": text}), tmp_path)
        assert error in str(raised.value)


def test_check_says_how_each_started_message_would_go(clinic, capsys):
    with (clinic / "frontdesk.toml").open("a", encoding="utf-8") as f:
        f.write('[whatsapp.templates]\nreminder = "appointment_reminder"\n')
    assert main(["check", "--config", str(clinic)]) == 0
    out = capsys.readouterr().out
    assert f"on WhatsApp: number {PHONE}; the team's numbers end in 9999" in out
    assert "  the message `reminder` goes as the template `appointment_reminder`" in out
    assert "  the message `moved` has no template: it reaches only who wrote in the last 24 hours" in out
    assert "  warning: no `team_notice` template: a team's number that has not written in the last 24 hours gets no notices" in out
    assert "is tried as text, and the team is told when WhatsApp refuses it" in out


def test_check_warns_of_templates_asked_for_in_english_by_a_team_that_is_not(clinic, capsys):
    """A configuration all in Portuguese with `[whatsapp] language` left at its default asks Meta for the
    templates in English, which Meta refuses."""
    toml = clinic / "frontdesk.toml"
    text = toml.read_text(encoding="utf-8").replace("\n[team]\n", '\n[team]\nlanguage = "Brazilian Portuguese"\n', 1)
    toml.write_text(text + '[whatsapp.templates]\nreminder = "appointment_reminder"\n', encoding="utf-8")
    assert main(["check", "--config", str(clinic)]) == 0
    out = capsys.readouterr().out
    assert "  templates are asked for in en_US ([whatsapp] language), the language Meta approved them in" in out
    assert "  warning: [team] language is Brazilian Portuguese, and the templates are asked for in en_US" in out
    toml.write_text(text.replace(WHATSAPP, WHATSAPP + 'language = "pt_BR"\n') + '[whatsapp.templates]\nreminder = "r"\n', encoding="utf-8")
    assert main(["check", "--config", str(clinic)]) == 0
    out = capsys.readouterr().out
    assert "asked for in pt_BR" in out and "warning: [team] language" not in out


def test_a_channel_needs_its_table(desk_of):
    with pytest.raises(ValueError, match=r"no \[whatsapp\]"):
        WhatsApp(desk_of(), None, secret=SECRET, verify=VERIFY)


@pytest.fixture
def clinic(tmp_path, monkeypatch):
    """A copy of the example with a [whatsapp] table, and nothing of WhatsApp's in the environment."""
    copy = tmp_path / "clinic"
    shutil.copytree(CLINIC, copy, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    with (copy / "frontdesk.toml").open("a", encoding="utf-8") as f:
        f.write(WHATSAPP)
    for name in ("WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return copy


def test_serve_says_what_is_missing(clinic, monkeypatch, capsys):
    assert main(["serve", "--config", str(CLINIC)]) == 2
    assert capsys.readouterr().err.strip() == "ai-frontdesk: the configuration has no [whatsapp]"
    monkeypatch.setenv("WHATSAPP_APP_SECRET", SECRET)
    assert main(["serve", "--config", str(clinic)]) == 2
    assert capsys.readouterr().err.strip() == (
        "ai-frontdesk: [whatsapp] reads its secrets from the environment, and WHATSAPP_TOKEN, WHATSAPP_VERIFY_TOKEN is not set"
    )


def test_serve_runs_the_channel_until_interrupted(clinic, monkeypatch, capsys):
    for name, value in (("WHATSAPP_TOKEN", TOKEN), ("WHATSAPP_APP_SECRET", SECRET), ("WHATSAPP_VERIFY_TOKEN", VERIFY)):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", lambda config: ScriptedModel())
    monkeypatch.setattr("logging.basicConfig", lambda **options: None)
    forever = ThreadingHTTPServer.serve_forever
    checked = []

    def until_interrupted(listener):
        """Serve for as long as one check of the address takes, then leave as Ctrl+C would."""
        threading.Thread(target=forever, args=(listener,), daemon=True).start()
        at = f"http://127.0.0.1:{listener.server_address[1]}"
        checked.append(ask(f"{at}/webhook?hub.mode=subscribe&hub.verify_token={VERIFY}&hub.challenge=42"))
        listener.shutdown()
        raise KeyboardInterrupt

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", until_interrupted)
    assert main(["serve", "--config", str(clinic), "--port", "0"]) == 0
    assert checked == [(200, "42")]
    assert "ai-frontdesk: the webhook is at http://127.0.0.1:" in capsys.readouterr().err


def test_a_port_has_one_webhook_and_is_free_again_when_it_closes(channel_of):
    """http.server asks for SO_REUSEADDR, with which Windows lets a second listener take a port that has one."""
    channel = channel_of()
    first = server(channel, "127.0.0.1", 0)
    port = first.server_address[1]
    threading.Thread(target=first.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        with pytest.raises(OSError) as refused:
            server(channel, "127.0.0.1", port).server_close()
        assert refused.value.errno == errno.EADDRINUSE
        assert ask(f"http://127.0.0.1:{port}/health")[0] == 200, "the first still serves"
    finally:
        first.shutdown()
        first.server_close()
    # a restart: the port that has just served a connection is taken at once by the process that comes next
    server(channel, "127.0.0.1", port).server_close()


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows gives a listening port to a socket that asks to share it")
def test_on_windows_a_program_that_asks_to_share_the_port_does_not_get_it(channel_of):
    """Windows gives a listening port to a socket that asks for SO_REUSEADDR only when the listener asked for it
    too, and each then gets some of Meta's calls. Not asking is what keeps a second `serve` off the port, and it
    keeps such a program off it as well. This passes with or without SO_EXCLUSIVEADDRUSE: the next test has the
    case that one closes."""
    first = server(channel_of(), "127.0.0.1", 0)
    try:
        with socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with pytest.raises(OSError):
                other.bind(("127.0.0.1", first.server_address[1]))
    finally:
        first.server_close()


@pytest.mark.parametrize("port", ["99999", "-1", "http", "80.5"])
def test_a_port_that_is_none_is_refused_as_an_option_is(capsys, port):
    """Past the last port there is, the server was made all the same and ended in a traceback."""
    with pytest.raises(SystemExit) as stopped:
        main(["serve", "--config", str(CLINIC), "--port", port])
    assert stopped.value.code == 2
    assert f"argument --port: '{port}' is no port: it is a whole number from 0 to 65535" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows gives one address of a port to a socket while another has them all")
def test_on_windows_a_port_held_on_every_address_is_not_given_away_on_one_of_them(channel_of):
    """With `--host 0.0.0.0` the webhook listens on every address. Windows gives a socket that comes later one
    address of that port, 127.0.0.1 say, and with it the calls a proxy on the machine sends there, whether that
    socket asks to share or not: unless the first said the port is its alone (SO_EXCLUSIVEADDRUSE)."""
    first = server(channel_of(), "0.0.0.0", 0)
    try:
        for asks_to_share in (False, True):
            with socket.socket() as other:
                other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, int(asks_to_share))
                with pytest.raises(OSError):
                    other.bind(("127.0.0.1", first.server_address[1]))
    finally:
        first.server_close()


def test_a_second_serve_on_the_port_of_the_first_is_refused_in_a_line(clinic, channel_of, monkeypatch, capsys):
    """Two processes on one deployment would each answer what the other answers."""
    for name, value in (("WHATSAPP_TOKEN", TOKEN), ("WHATSAPP_APP_SECRET", SECRET), ("WHATSAPP_VERIFY_TOKEN", VERIFY)):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", lambda config: ScriptedModel())
    monkeypatch.setattr("logging.basicConfig", lambda **options: None)
    started = []
    monkeypatch.setattr(WhatsApp, "start", lambda self: started.append(self))

    def listening_too(listener):
        listener.server_close()
        raise AssertionError("a second server listens on the port of the first")

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", listening_too)
    first = server(channel_of(), "127.0.0.1", 0)
    port = first.server_address[1]
    try:
        assert main(["serve", "--config", str(clinic), "--port", str(port)]) == 1
    finally:
        first.server_close()
    assert capsys.readouterr().err.strip() == (
        f"ai-frontdesk: 127.0.0.1:{port} is taken: another `ai-frontdesk serve`, or another program, is listening there"
    )
    assert started == [], "it answered nothing that waited in the store, which is the first one's to answer"
    # an address this machine does not have is not a port that is taken: the system's own words say which
    assert main(["serve", "--config", str(clinic), "--host", "192.0.2.1", "--port", "0"]) == 1
    said = capsys.readouterr().err.strip()
    assert said.startswith("ai-frontdesk: cannot listen at 192.0.2.1:0: ") and "\n" not in said and "is taken" not in said
    if sys.platform == "win32":
        # a first that listens on every address (`--host 0.0.0.0`): Windows refuses the second, on one of them, as
        # forbidden (10013) and not as in use. It is the port taken all the same, and not a matter of permissions
        first = server(channel_of(), "0.0.0.0", 0)
        port = first.server_address[1]
        try:
            assert main(["serve", "--config", str(clinic), "--port", str(port)]) == 1
        finally:
            first.server_close()
        assert capsys.readouterr().err.strip() == (
            f"ai-frontdesk: 127.0.0.1:{port} is taken: another `ai-frontdesk serve`, or another program, has the port on every "
            "address, or Windows keeps it for itself (`netsh interface ipv4 show excludedportrange protocol=tcp` lists those)"
        )
        assert started == []


def test_serve_rehearses_the_channel_with_a_script_and_no_model(clinic, graph, monkeypatch, capsys, tmp_path):
    """Only `chat` took a script: the webhook, the signature and the answers on WhatsApp could not be tried
    without a model's credentials."""
    with (clinic / "frontdesk.toml").open("a", encoding="utf-8") as f:
        f.write(f'api = "{graph.root}/v26.0"\nwait_seconds = 0.1\n')
    for name, value in (("WHATSAPP_TOKEN", TOKEN), ("WHATSAPP_APP_SECRET", SECRET), ("WHATSAPP_VERIFY_TOKEN", VERIFY)):
        monkeypatch.setenv(name, value)

    def nobody(config):
        raise AssertionError("no model is opened")

    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", nobody)
    monkeypatch.setattr("logging.basicConfig", lambda **options: None)
    forever = ThreadingHTTPServer.serve_forever
    delivered = []

    def until_answered(listener):
        """Serve a delivery from Meta, wait for its answer to go out, then leave as Ctrl+C would."""
        threading.Thread(target=forever, args=(listener,), daemon=True).start()
        body = json.dumps(delivery(wrote("What time do you open on Saturday?"))).encode()
        delivered.append(ask(f"http://127.0.0.1:{listener.server_address[1]}/webhook", body, {"X-Hub-Signature-256": sign(body)}))
        for _ in range(1000):
            if len(graph.texts(ADA)) > 1:
                break
            time.sleep(0.01)
        listener.shutdown()
        raise KeyboardInterrupt

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", until_answered)
    script = str(clinic / "scripted.py")
    assert main(["serve", "--config", str(clinic), "--port", "0", "--scripted", script]) == 0
    assert delivered == [(200, "")]
    assert graph.texts(ADA)[-1] == "On Saturday we're open from 9:00 to 13:00, and Monday to Friday from 8:00 to 18:00."
    assert "ai-frontdesk: a rehearsal: the store and the files people send are temporary ones" in capsys.readouterr().err
    assert not (clinic / ".frontdesk" / "frontdesk.db").exists(), "the deployment's store has none of it"
    # a script that sets no model, or is not there, or an empty value where its name goes, is said before
    # anything is opened: none of them is the deployment itself, with its model
    (tmp_path / "none.py").write_text("x = 1\n", encoding="utf-8")
    for wrong, why in ((tmp_path / "none.py", "sets no `model`"), (tmp_path / "nowhere.py", "nowhere.py"), ("", "no file was named")):
        assert main(["serve", "--config", str(clinic), "--port", "0", "--scripted", str(wrong)]) == 2
        err = capsys.readouterr().err
        assert err.startswith("ai-frontdesk: --scripted: ") and why in err and len(err.splitlines()) == 1
    # and a rehearsal still needs the channel: its table, and its secrets
    monkeypatch.delenv("WHATSAPP_TOKEN")
    assert main(["serve", "--config", str(clinic), "--scripted", script]) == 2
    assert "WHATSAPP_TOKEN is not set" in capsys.readouterr().err
    assert main(["serve", "--config", str(CLINIC), "--scripted", script]) == 2
    assert capsys.readouterr().err.splitlines()[-1] == "ai-frontdesk: the configuration has no [whatsapp]"


def test_a_rehearsal_of_the_channel_starts_no_message(clinic, graph, clock, monkeypatch, capsys):
    """`serve --scripted` made the passes over the deployment's agenda with a store that began empty: a reminder
    went, through Meta, to someone who had told the deployment to stop, and the deployment would send it again."""
    from ai_frontdesk import Frontdesk, cli
    from ai_frontdesk.agenda_server import ReferenceAgenda, load_settings

    with (clinic / "frontdesk.toml").open("a", encoding="utf-8") as f:
        f.write(f'api = "{graph.root}/v26.0"\nwait_seconds = 0.1\n')
    for name, value in (("WHATSAPP_TOKEN", TOKEN), ("WHATSAPP_APP_SECRET", SECRET), ("WHATSAPP_VERIFY_TOKEN", VERIFY)):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", lambda config: ScriptedModel())
    monkeypatch.setattr("logging.basicConfig", lambda **options: None)
    # Ada's check-up in the deployment's own agenda, on the Wednesday of the tests' week: the reminder is due on Tuesday at 10:00
    agenda = ReferenceAgenda(load_settings(clinic / "agenda.toml"), clinic / ".frontdesk" / "agenda.db", clock)
    agenda.book(Person("whatsapp", ADA, "Ada Byron"), CLEANING, "2026-03-04", "10:00", THEO)
    agenda.close()
    # the desk on the tests' clock, with a pass every few hundredths of a second: a table built in code, as `settings` is
    monday, opening, loading, one_pass = clock.now, Frontdesk.open.__func__, cli.load_config, Frontdesk.tick
    passes = []

    def quick(path):
        config = loading(path)
        return dataclasses.replace(config, whatsapp=dataclasses.replace(config.whatsapp, tick_minutes=0.05 / 60))

    def counted(desk):
        try:
            return one_pass(desk)
        finally:
            passes.append(1)

    monkeypatch.setattr(cli, "load_config", quick)
    monkeypatch.setattr(Frontdesk, "open", classmethod(lambda cls, *args, **options: opening(cls, *args, clock=clock, **options)))
    monkeypatch.setattr(Frontdesk, "tick", counted)
    forever = ThreadingHTTPServer.serve_forever

    def within(seconds: float, done) -> None:
        end = time.monotonic() + seconds
        while not done() and time.monotonic() < end:
            time.sleep(0.01)

    def across_the_reminder(seconds: float):
        """Serve from Monday, when a pass sees the appointment, into Tuesday at 10:30, when the reminder is due:
        for as long as it takes a pass to send it, and `seconds` at most for each of the two."""

        def serving(listener):
            threading.Thread(target=forever, args=(listener,), daemon=True).start()
            within(seconds, lambda: passes)
            clock.advance(hours=25, minutes=30)
            within(seconds, lambda: graph.sent)
            listener.shutdown()
            raise KeyboardInterrupt

        return serving

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", across_the_reminder(1))
    assert main(["serve", "--config", str(clinic), "--port", "0", "--scripted", str(clinic / "scripted.py")]) == 0
    assert graph.sent == [], "a rehearsal starts no message: nothing went to anyone the agenda holds"
    assert capsys.readouterr().err.splitlines()[2] == (
        "ai-frontdesk: a rehearsal makes no pass over the agenda: the desk starts no message, and writes only to whoever "
        "writes to it and to the team's numbers"
    )
    # the deployment itself, across the same day: its own store says who was reminded and who asked for no messages
    clock.now, passes[:] = monday, []
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", across_the_reminder(30))
    assert main(["serve", "--config", str(clinic), "--port", "0"]) == 0
    assert [(m["to"], m["type"]) for m in graph.sent] == [(ADA, "text")] and graph.texts(ADA) == [REMINDER]
    assert not any("a rehearsal" in line for line in capsys.readouterr().err.splitlines())


def test_serve_starts_without_an_agenda_that_does_not_answer_and_tells_the_team(clinic, monkeypatch, hangup):
    """The agenda is someone else's system, and it goes down: information and emergencies are still answered."""
    toml = clinic / "frontdesk.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace(
            'command = ["{python}", "-m", "ai_frontdesk.agenda_server", "agenda.toml"]', f'url = "{hangup}/mcp"'
        ),
        encoding="utf-8",
    )
    for name, value in (("WHATSAPP_TOKEN", TOKEN), ("WHATSAPP_APP_SECRET", SECRET), ("WHATSAPP_VERIFY_TOKEN", VERIFY)):
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", lambda config: ScriptedModel())
    monkeypatch.setattr("logging.basicConfig", lambda **options: None)
    told = []
    monkeypatch.setattr(WhatsApp, "notify", lambda self, notice: told.append(notice.reason))
    forever = ThreadingHTTPServer.serve_forever
    checked = []

    def until_interrupted(listener):
        threading.Thread(target=forever, args=(listener,), daemon=True).start()
        checked.append(ask(f"http://127.0.0.1:{listener.server_address[1]}/health")[0])
        listener.shutdown()
        raise KeyboardInterrupt

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", until_interrupted)
    assert main(["serve", "--config", str(clinic), "--port", "0"]) == 0
    assert checked == [200]
    assert told[0].startswith("the desk started without the agenda, which did not answer (could not reach the server at ")
    assert told[0].endswith("): it is tried again at each pass")
    # a rehearsal makes no pass, and says so of the agenda too
    assert main(["serve", "--config", str(clinic), "--port", "0", "--scripted", str(clinic / "scripted.py")]) == 0
    assert checked == [200, 200] and told[1].startswith("the desk started without the agenda, which did not answer (")
    assert told[1].endswith("): a rehearsal makes no pass, and does not try it again")


# the signals `serve` ends on as on Ctrl+C: SIGBREAK is Ctrl+Break, which only Windows has
HEARD = ["SIGTERM", *(["SIGBREAK"] if sys.platform == "win32" else [])]


@pytest.mark.parametrize("name", HEARD)
def test_serve_ends_on_a_signal_it_hears_as_on_ctrl_c_and_leaves_its_handler_as_it_was(clinic, monkeypatch, name):
    """The signal is raised inside the process here: what a stop from outside does is the next test's."""
    heard = getattr(signal, name)
    for key, value in (("WHATSAPP_TOKEN", TOKEN), ("WHATSAPP_APP_SECRET", SECRET), ("WHATSAPP_VERIFY_TOKEN", VERIFY)):
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("ai_frontdesk.model.AnthropicModel", lambda config: ScriptedModel())
    monkeypatch.setattr("logging.basicConfig", lambda **options: None)
    closed = []
    monkeypatch.setattr(WhatsApp, "close", lambda self, timeout=60.0: closed.append(timeout) or True)

    def until_stopped(listener):
        signal.raise_signal(heard)
        for _ in range(200):  # the handler runs between two steps of this thread
            time.sleep(0.01)
        raise AssertionError(f"{name} did not end the server")

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", until_stopped)
    # a handler of the test's own while it runs: a signal `serve` does not hear would otherwise end the tests
    mine = lambda signum, frame: None  # noqa: E731
    original = signal.signal(heard, mine)
    try:
        assert main(["serve", "--config", str(clinic), "--port", "0"]) == 0
        assert closed == [60.0], "what already arrived is answered"
        assert signal.getsignal(heard) is mine
    finally:
        signal.signal(heard, original)


# `ai-frontdesk serve` as a process of its own, with a scripted model where the Anthropic one would be, saying
# when its closing ran: to be stopped from outside, as a service manager or a terminal stops it
SERVING = """
import sys
from ai_frontdesk import cli, model, whatsapp
from ai_frontdesk.testing import ScriptedModel

model.AnthropicModel = lambda config: ScriptedModel()
close = whatsapp.WhatsApp.close


def closing(self, timeout=60.0):
    done = close(self, timeout)
    print("closed", flush=True)
    return done


whatsapp.WhatsApp.close = closing
sys.exit(cli.main(["serve", "--config", sys.argv[1], "--port", "0"]))
"""
# how a process is stopped from outside on this system, and whether it is told, so that its closing runs. On
# Windows only Ctrl+C and Ctrl+Break tell it: what a task manager or `taskkill /F` does is the system ending
# it, as `kill -9` is anywhere
STOPS = [("Ctrl+Break", True), ("TerminateProcess", False)] if sys.platform == "win32" else [("SIGTERM", True), ("SIGKILL", False)]


@pytest.mark.parametrize("stop, told", STOPS)
def test_a_stop_from_outside_runs_the_closing_when_the_system_tells_the_process(clinic, stop, told):
    if stop == "Ctrl+Break" and not ctypes.windll.kernel32.GetConsoleCP():
        pytest.skip("Ctrl+Break reaches a process through the console it shares with the sender, and this one has none")
    secrets = {"WHATSAPP_TOKEN": TOKEN, "WHATSAPP_APP_SECRET": SECRET, "WHATSAPP_VERIFY_TOKEN": VERIFY}
    # the package this test runs, wherever it was imported from
    path = os.pathsep.join(filter(None, [str(Path(whatsapp.__file__).parents[1]), os.environ.get("PYTHONPATH", "")]))
    process = subprocess.Popen(
        [sys.executable, "-c", SERVING, str(clinic)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env={**os.environ, **secrets, "PYTHONPATH": path},
        # on Windows Ctrl+Break is sent to a group, and this one is the child's alone: the tests do not get it
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0,
    )
    watchdog = threading.Timer(60, process.kill)
    watchdog.start()
    try:
        at = ""
        for line in process.stderr:
            if "the webhook is at " in line:
                at = line.split("the webhook is at ")[1].strip().removesuffix("/webhook")
                break
        assert at, "it never said where it listens"
        assert ask(f"{at}/health")[0] == 200, "it serves: the handlers of its signals are set"
        if stop == "Ctrl+Break":
            os.kill(process.pid, signal.CTRL_BREAK_EVENT)
        elif stop in ("TerminateProcess", "SIGKILL"):
            process.kill()
        else:
            process.send_signal(getattr(signal, stop))
        out, _ = process.communicate(timeout=45)
    finally:
        watchdog.cancel()
        process.kill()
        process.wait()
        for stream in (process.stdout, process.stderr):
            stream.close()
    if told:
        assert (out.strip(), process.returncode) == ("closed", 0), f"{stop} ended it without its closing"
    else:
        assert out == "" and process.returncode != 0, "no closing runs: what it had taken waits in the store for the next start"


def test_two_team_numbers_sending_the_same_draft_at_once_send_it_once(channel_of, graph, config):
    other = "15550008888"
    channel = channel_of(
        lookup(), [say(ANSWER)], config=with_mode(config, "information", "draft"), whatsapp=settings(graph, team=(TEAM, other))
    )
    post(channel, delivery(wrote("What time do you open?")))
    start = threading.Barrier(2)

    def send(number: str) -> None:
        start.wait()
        post(channel, delivery(wrote("send 1", number)))

    workers = [threading.Thread(target=send, args=(n,)) for n in (TEAM, other)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(5)
    assert graph.texts(ADA).count(ANSWER) == 1
    said = graph.texts(TEAM)[-1:] + graph.texts(other)[-1:]
    assert sorted(said) == ["Not done: draft 1 was already sent", "Sent to #1 Ada Byron."]


def test_a_turn_the_process_stopped_in_is_answered_after_a_restart(channel_of, graph, config, clock):
    store = Store(":memory:", clock)
    release = threading.Event()
    first = channel_of(whatsapp=settings(graph, wait_seconds=0.01), store=store)

    def stopped(**request):
        release.wait()  # the process stopped: this thread never comes back to the harness
        raise AssertionError("not reached")

    first.desk.model.respond = stopped
    post(first, delivery(wrote("What time do you open?", id="wamid.cut")))
    assert first.close(timeout=0.2) is False, "the turn is still running when the process stops"
    started = time.monotonic()
    assert first.close() is False and time.monotonic() - started < 5, "closing again waits for nothing"
    assert graph.sent == [] and len(store.inbox("whatsapp")) == 1
    again = channel_of(lookup(), [say(ANSWER)], whatsapp=settings(graph, wait_seconds=0.01), store=store)
    again.start()
    assert again.idle(20)
    assert graph.texts(ADA) == [config.message("disclosure"), ANSWER], "answered, and told who answers"
    assert store.inbox("whatsapp") == []
    again.close()


class Slow:
    """A model that answers any turn (`route`, then "ok") and holds the turns of whoever writes "slow" until
    released: one person's long turn, while someone else writes."""

    name = "fake"

    def __init__(self):
        self.release = threading.Event()
        self.turns: list[str] = []

    def prices(self, model=None):
        return None

    def respond(self, *, system, tools, messages):
        from ai_frontdesk.model import ModelReply

        if messages[-1]["role"] == "system":
            written = " ".join(b.get("text", "") for b in messages[-2]["content"] if b.get("type") == "text")
            self.turns.append(written)
            if "slow" in written:
                self.release.wait(10)
            return ModelReply([call("route", subject="other")], "tool_use")
        return ModelReply([say("ok")])


def test_one_person_writing_on_and_on_holds_one_turn_and_not_every_thread(channel_of, graph):
    channel = channel_of(whatsapp=settings(graph, wait_seconds=0.02))
    channel.desk.model = model = Slow()
    for i in range(6):
        post(channel, delivery(wrote(f"slow {i}")))
        time.sleep(0.06)
    post(channel, delivery(wrote("hello", sender=BO), names={BO: "Bo Li"}))
    deadline = time.monotonic() + 20
    while "ok" not in graph.texts(BO) and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        assert "ok" in graph.texts(BO), "Bo is answered while Ada's turn still runs"
        while channel.health()[1]["running"] > 1 and time.monotonic() < deadline:
            time.sleep(0.02)  # Bo's thread ends a moment after his answer is out; one of Ada's would stay
        assert channel.health()[1]["running"] == 1, "Ada holds one thread"
    finally:
        model.release.set()
    assert channel.idle(20)
    ada = [t for t in model.turns if "slow" in t]
    assert len(ada) == 2 and "slow 5" in ada[-1], "what she wrote meanwhile is one more turn, after hers"


def test_a_reminder_waits_for_the_turn_of_its_person_however_the_agenda_writes_their_number(channel_of, graph, agenda, clock):
    """An agenda that holds a Brazilian number without its ninth digit names the person the desk writes with it:
    one person in the store and one transcript, which the pass and their own turn do not write to at once."""
    without, with_it = "554187654321", "5541987654321"
    agenda.book(Person("whatsapp", without, "Ada Byron"), CLEANING, "2026-03-04", "10:00", THEO)
    channel = channel_of(agenda=agenda, whatsapp=settings(graph, wait_seconds=0.02))
    channel.tick()
    clock.advance(hours=25)
    channel.desk.model = model = Slow()
    post(channel, delivery(wrote("slow", sender=without), names={without: "Ada Byron"}))
    deadline = time.monotonic() + 20
    while not model.turns and time.monotonic() < deadline:
        time.sleep(0.02)
    the_pass = threading.Thread(target=channel.tick)
    the_pass.start()
    the_pass.join(0.3)
    try:
        assert model.turns and the_pass.is_alive() and graph.texts(with_it) == [], "her turn is with the model, and the pass waits for it"
    finally:
        model.release.set()
    the_pass.join(20)
    assert channel.idle(20) and not the_pass.is_alive()
    assert {"ok", REMINDER} <= set(graph.texts(with_it)), "both reached her"
    said = [m["text"] for m in channel.desk.store.messages(1) if m["direction"] == "out"]
    assert said[-2:] == ["ok", REMINDER], "and on record the reminder comes after her answer, not in the middle of her turn"
    assert channel.desk._locks == {}


def test_a_turn_taken_again_at_the_start_holds_its_person_too(channel_of, graph, clock):
    """What they write while the turn the process stopped in runs again is their next turn, not one beside it."""
    store = Store(":memory:", clock)
    first = channel_of(whatsapp=settings(graph, wait_seconds=0.02), store=store)
    never = threading.Event()

    def stopped(**request):
        never.wait()  # the process stopped: this thread never comes back to the harness
        raise AssertionError("not reached")

    first.desk.model.respond = stopped
    post(first, delivery(wrote("a slow question")))
    assert first.close(timeout=0.2) is False
    again = channel_of(whatsapp=settings(graph, wait_seconds=0.02), store=store)
    again.desk.model = model = Slow()
    again.start()
    deadline = time.monotonic() + 20
    while not model.turns and time.monotonic() < deadline:
        time.sleep(0.02)
    post(again, delivery(wrote("and one more thing")))
    time.sleep(0.3)  # long past the wait: a turn of its own would be running by now
    try:
        assert len(model.turns) == 1 and again.health()[1] == {"waiting": 1, "running": 1, "closing": False}
    finally:
        model.release.set()
    assert again.idle(20)
    assert len(model.turns) == 2 and "one more thing" in model.turns[-1], "answered after the turn that was taken again"
