# -*- coding: utf-8 -*-
"""The documentation's reference pages are made from what the console reads, and say all of it."""

from __future__ import annotations

import re

import pytest

from orchestrator.services import building_files as files
from orchestrator.services import model_tables
from scripts import files_reference as ref

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def pages():
    return {name: page() for name, page in ref.PAGES.items()}


def test_every_file_of_a_building_is_on_the_page(pages):
    page = pages["building-files.md"]
    for kind in files.catalogue()[1]:
        assert kind.title in page and kind.match in page.replace("&lt;", "<"), kind.match
    for columns in model_tables.COLUMNS.values():
        assert all(f"`{c.name}`" in page for c in columns)


def test_every_register_is_on_the_page_with_what_to_write(pages):
    page = pages["registers.md"]
    kinds = list(files.mappings_dir().glob("*.yaml"))
    assert page.count("\n## ") == len(kinds) + 1  # and the one that says how to fill one in
    assert f"The {len(kinds)} registers" in page
    unsaid = [line for line in page.splitlines() if re.fullmatch(r"\| `[^`]+`( ★)? \|\s*\|", line)]
    assert not unsaid, unsaid[:5]


def test_nothing_on_a_page_is_taken_for_the_sites_own_code(pages):
    for name, page in pages.items():
        outside = re.sub(r"\{% raw %\}.*?\{% endraw %\}", "", page, flags=re.S)
        used = set(re.findall(r"\{\{(.*?)\}\}", outside)) | set(re.findall(r"\{%(.*?)%\}", outside))
        assert all("relative_url" in u for u in used), (name, used)
        rows = [line for line in outside.splitlines() if line.startswith("|")]
        cells = [len(re.findall(r"(?<!\\)\|", line)) for line in rows]
        assert min(cells) >= 3 and "| |" not in rows[0]


def test_a_page_opens_with_what_the_site_needs(pages):
    for page in pages.values():
        head = page.split("---")[1]
        for key in (
            "title:",
            "description:",
            "layout: post",
            "category: docs",
            "permalink: /docs/",
        ):
            assert key in head
