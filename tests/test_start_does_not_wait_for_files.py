"""The server answers while changed drawings and documents are still being read.

Reading six floor plans and a hundred documents again took eight minutes, and until it ended
nothing listened on the port: the console, the chat and the health check all got no reply.
"""

import ast
from pathlib import Path
from typing import List

import pytest

pytestmark = pytest.mark.unit

_MAIN = Path(__file__).resolve().parent.parent / "orchestrator" / "main.py"
_SLOW = {"ingest_all", "index_all_buildings"}


def _lifespan() -> ast.AsyncFunctionDef:
    tree = ast.parse(_MAIN.read_text(encoding="utf-8"))
    return next(
        n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan"
    )


def _awaited_in(node: ast.AST) -> List[str]:
    """The methods awaited in a function itself, leaving out the functions inside it."""
    found: List[str] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.AsyncFunctionDef, ast.FunctionDef, ast.Lambda)):
            continue
        if (
            isinstance(child, ast.Await)
            and isinstance(child.value, ast.Call)
            and isinstance(child.value.func, ast.Attribute)
        ):
            found.append(child.value.func.attr)
        found.extend(_awaited_in(child))
    return found


def test_the_start_waits_for_neither_drawings_nor_documents():
    waited = set(_awaited_in(_lifespan()))
    assert waited, "nothing awaited was found: the test reads the wrong function"
    assert not waited & _SLOW


def test_both_are_still_read():
    text = ast.unparse(_lifespan())
    for name in _SLOW:
        assert name in text
    assert "drawings_read = asyncio.create_task" in text
    assert "documents_read = asyncio.create_task" in text
