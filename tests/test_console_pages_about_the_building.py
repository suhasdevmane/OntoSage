# -*- coding: utf-8 -*-
"""The console's pages about the building: every button has its action, and every page its server."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "config-panel" / "html"
PAGES = ["start", "files", "model", "records", "readings", "opening", "access", "people"]


def _read(name: str) -> str:
    return (HTML / name).read_text(encoding="utf-8")


def test_each_page_is_in_the_menu_has_a_place_and_is_loaded():
    page, app, own = _read("index.html"), _read("app.js"), _read("building.js")
    loaders = own.split("Object.assign(TAB_LOADERS, {", 1)[1].split("});", 1)[0]
    for tab in PAGES:
        assert f'data-tab="{tab}"' in page and f'id="tab-{tab}"' in page, tab
        assert re.search(rf"^  {tab}: \[", app, re.M), f"{tab} has no title"
        assert re.search(rf"\b{tab}:", loaders), f"{tab} loads nothing"
    assert page.index('src="app.js"') < page.index('src="building.js"')


def test_every_tab_that_is_linked_to_exists():
    held = _read("index.html") + _read("building.js") + _read("app.js")
    tabs = set(re.findall(r'data-tab="(\w+)"', _read("index.html")))
    linked = set(re.findall(r'data-goto="(\w+)"', held))
    assert linked <= tabs, linked - tabs


def test_every_button_has_an_action_and_every_action_a_button():
    page, own = _read("index.html"), _read("building.js")
    block = own.split("const B_ACTIONS = {", 1)[1].split("\n};", 1)[0]
    actions = set(re.findall(r'^  "?([\w-]+)"?: ', block, re.M))
    buttons = set(re.findall(r'data-b="([\w-]+)"|WHICH_DATES\("([\w-]+)"\)', page + own))
    buttons = {one or two for one, two in buttons}
    assert buttons - actions == set()
    assert actions - buttons <= {"new-building"}  # its form is submitted


def test_every_element_the_script_asks_for_is_on_the_page():
    page = _read("index.html")
    for name in ("building.js", "app.js"):
        script = _read(name)
        made = page + script
        for wanted in set(re.findall(r'\$\("([\w-]+)"\)', script)):
            assert f'id="{wanted}"' in made or f'"{wanted}"' in made.replace(
                f'$("{wanted}")', ""
            ), f"{name} asks for #{wanted}"


def test_every_address_the_pages_call_is_served():
    """A page for a route that was renamed shows an error only to the person who opens it."""
    server = (ROOT / "orchestrator" / "admin_building.py").read_text(encoding="utf-8")
    main = (ROOT / "orchestrator" / "main.py").read_text(encoding="utf-8")
    routes = set(re.findall(r'@api\.\w+\("/([\w/{}-]+)"', server))
    routes |= set(re.findall(r'"/api/v1/admin/([\w/{}-]+)"', main))
    shapes = {re.sub(r"\{\w+\}", "*", r) for r in routes}
    own = _read("building.js")
    called = re.findall(r'(?:must|sendForm|fetchFile)\([`"]([^`"]+)[`"]', own)
    called += re.findall(r'ADMIN \+ [`"]([^`"]+)[`"]', own)
    assert len(called) > 25
    for path in called:
        plain = re.sub(r"\$\{(?:[^{}]|\{[^{}]*\})*\}", "*", path.split("?")[0])
        ok = plain in shapes or any(re.fullmatch(plain.replace("*", r"[\w*-]+"), s) for s in shapes)
        assert ok, f"{path} is not served"


def test_what_the_server_sends_is_escaped():
    """Names and texts come from files and from people, so none is put into the page as HTML."""
    # A message at the foot of the page is set as text, not as HTML.
    own = "\n".join(x for x in _read("building.js").splitlines() if "toast(" not in x)
    for field in ("question", "title", "description", "reason", "says", "do", "name", "comment"):
        bare = re.findall(rf"\$\{{\w+\.{field}\}}", own)
        assert not bare, bare


def test_a_restart_is_offered_and_a_command_only_when_a_restart_is_not_enough():
    page, app = _read("index.html"), _read("app.js")
    assert re.search(r'id="apply-cmd" hidden', page)
    assert "needs_new_containers" in app
    assert "a recreate is needed" not in app
