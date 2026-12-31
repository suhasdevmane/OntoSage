# -*- coding: utf-8 -*-
"""A name given twice in one module: the second silently takes the place of the first.

Three times a helper or a pattern was added under a name the module already had. "Are its filters
serviced?" was no longer read as pointing back, because a pattern further down had taken the name
of the one it needs (30 December 2026).
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def _given(node: ast.stmt) -> List[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def _twice(source: str) -> Iterator[Tuple[str, int, int]]:
    """Each top-level name given again by something that does not build on the first."""
    seen: Dict[str, int] = {}
    for node in ast.parse(source).body:
        used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and _loads(n)}
        for name in _given(node):
            if name in seen and name not in used:
                yield name, seen[name], node.lineno
            seen[name] = node.lineno


def _loads(node: ast.Name) -> bool:
    return isinstance(node.ctx, ast.Load)


def test_the_check_sees_a_name_given_twice() -> None:
    assert list(_twice("A = 1\nB = 2\nA = 3\n")) == [("A", 1, 3)]
    assert list(_twice("A = [1]\nA = A + [2]\n")) == []
    assert list(_twice("def f(): ...\ndef f(): ...\n")) == [("f", 1, 2)]


@pytest.mark.parametrize("folder", ["orchestrator", "shared"])
def test_no_module_gives_a_name_twice(folder: str) -> None:
    found = [
        f"{path.relative_to(ROOT).as_posix()}: {name} on lines {first} and {second}"
        for path in sorted((ROOT / folder).rglob("*.py"))
        for name, first, second in _twice(path.read_text(encoding="utf-8-sig"))
    ]
    assert not found, "\n".join(found)
