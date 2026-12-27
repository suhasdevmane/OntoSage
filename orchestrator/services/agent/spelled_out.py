# -*- coding: utf-8 -*-
"""A tool's definition with nothing left where the model cannot see it.

A served open model is not given the JSON schema of a tool. Its server writes each tool out in the
form the model was trained on, and what that form has no place for is dropped without a word. Asked
on 27 December 2026 to quote a tool with invented names, the hosted gateway's model was shown
``tree: string`` for a field that takes one of two values, ``crates: any[]`` for a list whose
entries have named fields, and no sign of which fields may be left out. It then made the missing
names up: ``measurement`` and ``threshold`` for ``quantity`` and ``above``.

The one thing that always arrives is the description of a field, so what is dropped is said there.
"""

from __future__ import annotations

from typing import Any, Dict, List


def _values(field: Dict[str, Any]) -> str:
    listed = field.get("enum")
    return "One of: " + ", ".join(f"'{v}'" for v in listed) + "." if listed else ""


def _entries(field: Dict[str, Any]) -> str:
    """What one entry of a list is."""
    items = field.get("items")
    if not isinstance(items, dict):
        return ""
    held = items.get("properties")
    if not held:
        return "A list of texts." if items.get("type") == "string" else ""
    needed = set(items.get("required") or [])
    parts = []
    for name, inner in held.items():
        about = [str(inner.get("description") or ""), _values(inner).rstrip(".")]
        if name not in needed:
            about.append("optional")
        told = "; ".join(a for a in about if a)
        parts.append(f"{name} ({told})" if told else str(name))
    return "A list; each entry is an object with: " + ", ".join(parts) + "."


def _field(field: Dict[str, Any], needed: bool) -> Dict[str, Any]:
    said = str(field.get("description") or "").strip()
    more = [_values(field), _entries(field), "" if needed else "Optional."]
    more = [m for m in more if m]
    if not more:
        return field
    if said and not said.endswith((".", "?", "!")):
        said += "."
    return {**field, "description": " ".join([said, *more]).strip()}


def spelled_out(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The same tools, each field's description telling what it may hold and whether it is needed."""
    out = []
    for tool in tools or []:
        function = tool.get("function") or {}
        parameters = function.get("parameters") or {}
        held = parameters.get("properties")
        if not isinstance(held, dict) or not held:
            out.append(tool)
            continue
        needed = set(parameters.get("required") or [])
        told = {name: _field(field, name in needed) for name, field in held.items()}
        out.append(
            {**tool, "function": {**function, "parameters": {**parameters, "properties": told}}}
        )
    return out
