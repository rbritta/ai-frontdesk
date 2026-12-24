"""The example clinic's documents, searched by ai-recall by words: no embedding model, a temp index."""

from __future__ import annotations

import logging
import shutil
import tomllib
from pathlib import Path

import pytest

from ai_frontdesk import Inbound, RecallKnowledge, load_config
from ai_frontdesk.testing import call, say

from conftest import CLINIC


@pytest.fixture
def clinic(tmp_path):
    """A copy of the example, so the index and the store are written outside the repository."""
    folder = tmp_path / "clinic"
    shutil.copytree(CLINIC, folder, ignore=shutil.ignore_patterns(".recall", ".frontdesk"))
    return folder


@pytest.fixture
def knowledge(clinic):
    k = RecallKnowledge(clinic / "recall.toml")
    yield k
    k.close()


def test_the_documents_are_searched_and_cited(knowledge):
    passages = knowledge.search("opening hours on Saturday", k=3)
    assert passages and len(passages) <= 3
    top = passages[0]
    assert top.ref.startswith("clinic:visiting.md") and "Saturday" in top.text
    assert "Visiting" in top.title


def test_a_search_for_what_is_not_written_finds_nothing(knowledge):
    assert knowledge.search("zebra xylophone quasar") == []


def test_a_changed_document_is_found_after_sync(knowledge, clinic):
    (clinic / "knowledge" / "parking.md").write_text("# Parking\n\nThe lot behind the building is free for patients.\n", encoding="utf-8")
    assert not any("parking.md" in p.ref for p in knowledge.search("parking lot"))
    knowledge.sync()
    assert any("parking.md" in p.ref for p in knowledge.search("parking lot"))


def test_a_document_edited_while_the_desk_runs_is_searched_as_it_is_now(clinic):
    k = RecallKnowledge(clinic / "recall.toml", look_every=0)
    try:
        assert not any("parking.md" in p.ref for p in k.search("parking lot"))
        (clinic / "knowledge" / "parking.md").write_text(
            "# Parking\n\nThe lot behind the building is free for patients.\n", encoding="utf-8"
        )
        assert any("parking.md" in p.ref for p in k.search("parking lot")), "no sync by hand, no restart"
        (clinic / "knowledge" / "parking.md").unlink()
        assert not any("parking.md" in p.ref for p in k.search("parking lot"))
    finally:
        k.close()


def test_by_words_a_plural_does_not_find_its_singular_and_typos_searches_the_closest_word(clinic):
    """What docs/CONFIG.md says of a search with no embedder, in the two languages it says it of."""
    document = "# Implantes\n\nFazemos implantes depois de uma consulta.\n"  # pt-BR
    (clinic / "knowledge" / "implantes.md").write_text(document, encoding="utf-8")
    k = RecallKnowledge(clinic / "recall.toml")
    try:
        assert k.search("Saturday") and k.search("Saturdays") == [] and k.search("weekend") == []
        assert any("implantes.md" in p.ref for p in k.search("implantes")) and k.search("implante") == []  # pt-BR
    finally:
        k.close()
    with (clinic / "recall.toml").open("a", encoding="utf-8") as toml:
        toml.write("\n[search]\ntypos = true\n")
    k = RecallKnowledge(clinic / "recall.toml")
    try:
        assert k.search("Saturdays") and k.search("implante")  # pt-BR
        assert k.search("weekend") == [], "the closest spelling, not the meaning"
    finally:
        k.close()


def test_the_embedders_on_the_config_page_are_ones_ai_recall_takes(tmp_path, monkeypatch):
    from ai_recall.config import parse_config
    from ai_recall.embedders import make_embedder

    page = (Path(__file__).resolve().parent.parent / "docs" / "CONFIG.md").read_text(encoding="utf-8")
    blocks = [block.split("```", 1)[0] for block in page.split("```toml\n")[1:] if block.startswith("[embedder]")]
    monkeypatch.setenv("EMBEDDINGS_API_KEY", "a-key")
    kinds = []
    for block in blocks:
        assert "# api_key_env" in block or "openai" not in block
        settings = parse_config(tomllib.loads(block.replace("# api_key_env", "api_key_env")), tmp_path)  # the line a reader uncomments, too
        kinds.append(make_embedder(settings.embedder).kind)  # made and never asked: nothing is fetched
    assert kinds == ["openai", "sentence-transformers"]
    assert "[search]\ntypos = true\n" in page


def test_a_source_that_fails_is_logged_and_does_not_stop_the_desk(clinic, caplog):
    (clinic / "recall.toml").write_text(
        (clinic / "recall.toml").read_text(encoding="utf-8").replace('path = "knowledge"', 'path = "gone"'), encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING, logger="ai_frontdesk.knowledge"):
        k = RecallKnowledge(clinic / "recall.toml")
    try:
        assert k.search("opening hours") == []
        assert any("knowledge:" in r.getMessage() for r in caplog.records)
    finally:
        k.close()


def test_an_answer_built_on_a_found_passage_passes_the_guard(desk_of, clinic, knowledge):
    """The whole path with the real search: what `search_info` returns is what lets the reply state the hours."""
    config = load_config(clinic)
    desk = desk_of(
        [call("route", subject="information"), call("search_info", query="opening hours")],
        [say("We're open Monday to Friday from 8:00 to 18:00, and on Saturday from 9:00 to 13:00.")],
        knowledge=knowledge,
        config=config,
    )
    out = desk.receive(Inbound("+1", "What time do you open?"))
    assert out[-1].kind == "reply" and desk.store.turns()[0]["held"] == []
    result = desk.model.requests[1]["messages"][-1]["content"][1]["content"]
    assert "clinic:visiting.md" in result and "8:00" in result


def test_the_example_s_address_is_found_by_that_word(knowledge):
    """The document said "where we are" and never "address": a search for the word everyone uses came back empty."""
    assert "12 Quay Street" in "\n".join(p.text for p in knowledge.search("address"))
