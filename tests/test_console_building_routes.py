# -*- coding: utf-8 -*-
"""The routes behind the console's building pages: closed to a stranger, plain about a mistake."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from orchestrator import admin_building
from orchestrator.services import building_files as bf

pytestmark = pytest.mark.unit

A = "/api/v1/admin"


@pytest.fixture
def made(tmp_path, monkeypatch):
    """(client, folder, who): the routes on an app of their own; ``who["may"]`` is the visitor."""
    who, asked = {"may": True}, []
    monkeypatch.setattr(bf.store, "writable_input_dir", lambda: tmp_path)

    async def graph(_text=""):
        return None

    def require(permission):
        asked.append(permission)

        def gate():
            if not who["may"]:
                raise HTTPException(status_code=403, detail="no")

        return gate

    app = FastAPI()
    app.include_router(
        admin_building.router(
            admin_building.Service(
                require_permission=require,
                hooks=bf.Hooks(graph, lambda _o: None, lambda: "job", lambda: 0),
                readings_changed=graph,
                pool=lambda: None,
            )
        )
    )
    who["asked"] = asked
    return TestClient(app), tmp_path, who


def test_every_route_is_closed_to_who_may_not_change_the_building(made):
    client, _folder, who = made
    who["may"] = False
    assert set(who["asked"]) == {"system:admin"}
    seen = 0
    for route in client.app.routes:
        if not getattr(route, "path", "").startswith(A):
            continue
        for method in route.methods - {"HEAD", "OPTIONS"}:
            path = route.path.replace("{", "").replace("}", "")
            assert client.request(method, path).status_code == 403, (method, path)
            seen += 1
    assert seen > 25


def test_a_file_is_checked_saved_read_and_taken_away(made):
    client, folder, _who = made
    bad = client.put(f"{A}/files/text", json={"name": "rules.yaml", "text": "rules: ["}).json()
    assert not bad["success"] and "YAML" in bad["error"] and not list(folder.iterdir())
    for text in ("rules: []\n", "rules: []  # again\n"):
        done = client.put(f"{A}/files/text", json={"name": "rules.yaml", "text": text}).json()
        assert done["success"] and done["data"]["applies"] == "now"
    held = client.get(f"{A}/files/text", params={"name": "rules.yaml"}).json()["data"]
    back = client.post(
        f"{A}/files/restore", json={"name": "rules.yaml", "version": held["versions"][0]["id"]}
    )
    assert back.json()["success"] and (folder / "rules.yaml").read_text() == "rules: []\n"
    assert client.delete(f"{A}/files", params={"name": "rules.yaml"}).json()["success"]
    assert not (folder / "rules.yaml").exists()


def test_files_sent_together_are_each_answered_for(made):
    client, folder, _who = made
    said = client.post(
        f"{A}/files/upload",
        files=[("files", ("rules.yaml", b"rules: []")), ("files", ("photo.png", b"x"))],
    ).json()
    assert not said["success"] and "1 of 2" in said["error"]
    by = {f["sent"]: f for f in said["data"]["files"]}
    assert by["rules.yaml"]["ok"] and not by["photo.png"]["ok"]
    assert (folder / "rules.yaml").exists() and not (folder / "photo.png").exists()


def test_a_name_outside_the_folder_gets_a_sentence_and_no_file(made):
    client, folder, _who = made
    (folder.parent / "secret.yaml").write_text("x: 1")
    for path in ("files/text", "files/download"):
        said = client.get(f"{A}/{path}", params={"name": "../secret.yaml"}).json()
        assert not said["success"] and "not the name of a file" in said["error"]


def test_a_register_nobody_has_heard_of_is_no_error_500(made):
    client, _folder, _who = made
    said = client.get(f"{A}/registers/nothing").json()
    assert not said["success"] and "no kind of record" in said["error"]


def test_without_the_store_of_conversations_the_page_says_so(made):
    client, _folder, _who = made
    said = client.get(f"{A}/unanswered").json()
    assert not said["success"] and "not up" in said["error"]
