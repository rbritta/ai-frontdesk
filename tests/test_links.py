"""The links of the documentation: the README is also the package's page on PyPI, where a relative link leads
nowhere, so its links are whole addresses; and each link into this repository names a file and a heading it has."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HERE = re.compile(r"https://github\.com/rbritta/ai-frontdesk/(?:blob|tree|raw)/main/(.+)")
TARGET = re.compile(r"\]\(([^)\s]+)\)")
PAGES = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()


def prose(page: str) -> str:
    """A page without its code blocks: what looks like a link or a heading there is code."""
    return re.sub(r"^\s*```.*?^\s*```", "", (ROOT / page).read_text(encoding="utf-8"), flags=re.DOTALL | re.MULTILINE)


def links(page: str) -> list[str]:
    """Where a page's links lead. A link inside a code span is shown, not followed."""
    return TARGET.findall(re.sub(r"`[^`\n]+`", "", prose(page)))


def anchors(page: str) -> set[str]:
    """The anchors GitHub gives a page's headings."""
    headings = re.findall(r"^#{1,6} (.+)$", prose(page), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", h).lower()).strip().replace(" ", "-") for h in headings}


def test_the_readme_has_no_relative_link():
    assert [t for t in links("README.md") if not t.startswith(("https://", "#"))] == []


@pytest.mark.parametrize("page", PAGES)
def test_each_link_into_the_repository_leads_somewhere(page):
    broken = []
    for target in links(page):
        inside = HERE.fullmatch(target)
        if target.startswith(("https://", "http://", "mailto:")) and not inside:
            continue
        name, _, anchor = (inside.group(1) if inside else target).partition("#")
        file = ROOT / name if inside else (ROOT / page).parent / name if name else ROOT / page
        if not file.exists():
            broken.append(target)
        elif anchor and file.suffix == ".md" and anchor not in anchors(file.resolve().relative_to(ROOT).as_posix()):
            broken.append(target)
    assert broken == []
