"""What a served model is not shown of a tool's definition is said in the field's description."""

import pytest

from orchestrator.services.agent.spelled_out import spelled_out
from orchestrator.services.agent.toolbox import TOOL_SPECS

pytestmark = pytest.mark.unit


def _tool(properties, required=()):
    parameters = {"type": "object", "properties": properties, "required": list(required)}
    return {"type": "function", "function": {"name": "t", "parameters": parameters}}


def _told(properties, required=()):
    (tool,) = spelled_out([_tool(properties, required)])
    return {
        k: v.get("description", "") for k, v in tool["function"]["parameters"]["properties"].items()
    }


def test_the_values_a_field_takes_are_in_its_description():
    told = _told({"every": {"type": "string", "enum": ["hour", "day"]}}, ["every"])
    assert told["every"] == "One of: 'hour', 'day'."


def test_the_fields_of_each_entry_are_named_with_what_may_be_left_out():
    entry = {
        "type": "object",
        "properties": {
            "place": {"type": "string", "description": "a room"},
            "best": {"type": "string", "enum": ["lowest", "highest"]},
        },
        "required": ["place"],
    }
    told = _told({"sides": {"type": "array", "description": "what to put", "items": entry}}, [])
    assert told["sides"] == (
        "what to put. A list; each entry is an object with: place (a room), best (One of: "
        "'lowest', 'highest'; optional). Optional."
    )


def test_a_plain_needed_field_is_left_as_it_is_and_nothing_given_is_changed():
    field = {"type": "string", "description": "a room"}
    tool = _tool({"place": field, "top": {"type": "integer"}}, ["place"])
    (out,) = spelled_out([tool])
    assert out["function"]["parameters"]["properties"]["place"] is field
    assert tool["function"]["parameters"]["properties"]["top"] == {"type": "integer"}
    assert out["function"]["parameters"]["required"] == ["place"]


def test_every_value_and_every_inner_field_of_every_lookup_is_told():
    for was, now in zip(TOOL_SPECS, spelled_out(TOOL_SPECS)):
        told = now["function"]["parameters"]["properties"]
        for name, field in was["function"]["parameters"]["properties"].items():
            inner = (field.get("items") or {}).get("properties") or {}
            for word in [*field.get("enum", []), *inner]:
                assert str(word) in told[name]["description"], (was["function"]["name"], name)


@pytest.mark.parametrize("provider, told", [("hosted", True), ("ollama", True), ("openai", False)])
def test_it_is_done_where_the_server_drops_it(monkeypatch, provider, told):
    from orchestrator.llm_manager import llm_manager

    monkeypatch.setattr(llm_manager, "provider", provider)
    monkeypatch.setattr(type(llm_manager), "_tool_endpoint", lambda self: ("http://x", "k", "m"))
    tools = [_tool({"every": {"type": "string", "enum": ["hour", "day"]}}, ["every"])]
    _, body = llm_manager._tool_request(
        [{"role": "user", "content": "q"}], tools, False, 0.0, 100
    )  # fmt: skip
    field = body["tools"][0]["function"]["parameters"]["properties"]["every"]
    assert ("One of" in field.get("description", "")) is told
