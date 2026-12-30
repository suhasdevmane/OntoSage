# -*- coding: utf-8 -*-
"""The active building's files, for somebody who works in the console and not in a folder.

A building is its files (``input/``), and until 30 December 2026 more than half the kinds could only
be changed with an editor on the machine itself: the alerts, the limits, the outside data, the words
people use, the stores and the units. This lists every file, says what each is for, checks a new
version with the checks the start-up uses BEFORE it replaces anything, keeps the version it
replaces, and puts the change to work.

What the kinds are is said once, in ``config/building_files.yaml``. The console's page and the
reference in the public documentation are both made from it. Nothing here names a building.
"""

from __future__ import annotations

import asyncio
import io
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import yaml

from orchestrator.services import input_ttl_store as store
from shared.config import settings
from shared.utils import get_logger

logger = get_logger(__name__)

NOW, INDEXED, RESTART = "now", "indexed", "restart"

_REPO = Path(__file__).resolve().parents[2]
#: A file longer than this is offered for download and not for editing in a browser.
MAX_TEXT = 1024 * 1024
#: Drawings are the largest files; the largest seen for one floor is 30 MB.
MAX_BYTES = 60 * 1024 * 1024
#: Kept for the machine's own use, or copies: never listed, and never put in a download.
_NOT_SHOWN = re.compile(
    r"(^|/)\.|\.(bak|tmp|lock)\b|\.bak-|~$|(_publish_map|_uuids|_calendar)\.json$", re.I
)
_SAFE_PART = re.compile(r"[^\w .+()\-]", re.UNICODE)


@dataclass(frozen=True)
class Kind:
    """One kind of file a building can have, as config/building_files.yaml describes it."""

    match: str
    group: str
    title: str
    gives: str
    needed: str = "no"
    applies: str = RESTART
    check: str = ""
    start: str = ""
    edit: bool = True


@dataclass
class Checked:
    """What the checks said of a new version. ``wrong`` stops it; ``notes`` do not."""

    wrong: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.wrong


# ------------------------------------------------------------------ the kinds
def config_file(name: str) -> Path:
    for root in (Path("/app/config"), _REPO / "config"):
        if (root / name).exists():
            return root / name
    return _REPO / "config" / name


def catalogue() -> Tuple[List[Dict[str, str]], List[Kind]]:
    """The groups and the kinds, in the order the page shows them."""
    said = yaml.safe_load(config_file("building_files.yaml").read_text(encoding="utf-8")) or {}
    kinds = []
    for entry in said.get("files") or []:
        entry = dict(entry)
        entry["needed"] = str(entry.get("needed", "no"))
        kinds.append(Kind(**entry))
    return list(said.get("groups") or []), kinds


def kind_of(name: str, kinds: Optional[List[Kind]] = None) -> Optional[Kind]:
    """Which kind a file is by its name, or None when nothing here reads such a file."""
    for kind in kinds if kinds is not None else catalogue()[1]:
        if fnmatchcase(name.lower(), kind.match.lower()):
            return kind
    return None


# ------------------------------------------------------------------ names and places
def folder() -> Path:
    """The active building's folder."""
    return store.writable_input_dir()


def safe_name(name: str) -> str:
    """A name inside the building's folder, or ValueError. One folder deep, and never hidden."""
    parts = [p for p in str(name or "").replace("\\", "/").split("/")]
    if not parts or any(p.strip() in ("", ".", "..") or p.startswith(".") for p in parts):
        raise ValueError(f"'{name}' is not the name of a file in the building's folder")
    if len(parts) > 2 or (len(parts) == 2 and parts[0] != "documents"):
        raise ValueError("a file is kept in the building's folder itself, or in documents/")
    cleaned = [_SAFE_PART.sub("_", p).strip() for p in parts]
    if len(cleaned) == 1 and cleaned[0].lower().endswith(".ttl"):
        cleaned[0] = cleaned[0].replace(" ", "_")  # as the graph it is loaded into is named
    path = (folder() / "/".join(cleaned)).resolve()
    if folder().resolve() not in path.parents:
        raise ValueError(f"'{name}' is not the name of a file in the building's folder")
    return "/".join(cleaned)


def _is_shared_vocabulary(name: str) -> bool:
    from orchestrator.services.ttl_uploader import _looks_like_schema

    return name.lower().endswith(".ttl") and "/" not in name and _looks_like_schema(name)


def comes_with_ontosage(name: str) -> bool:
    """Whether a model file is one of the vocabularies every building needs, not the building's."""
    from orchestrator.services.ttl_uploader import _looks_like_schema

    if not name or not name.lower().endswith(".ttl"):
        return False
    return (mappings_dir().parent / name).is_file() or _looks_like_schema(name)


# ------------------------------------------------------------------ listing
def _described(path: Path, name: str, kind: Kind) -> Dict[str, Any]:
    at = path.stat()
    vocabulary = _is_shared_vocabulary(name)
    small = at.st_size <= MAX_TEXT
    return {
        "name": name,
        "title": "Shared vocabulary" if vocabulary else kind.title,
        "group": kind.group,
        "gives": (
            "The words of Brick or RealEstateCore. The same for every building."
            if vocabulary
            else kind.gives
        ),
        "applies": kind.applies,
        "bytes": at.st_size,
        "changed": datetime.fromtimestamp(at.st_mtime, timezone.utc).isoformat(timespec="minutes"),
        "edit": kind.edit and small and not vocabulary,
        "remove": name != "building.yaml" and not vocabulary,
    }


def listing() -> Dict[str, Any]:
    """Every file of the building, by group, and the kinds it has none of yet."""
    groups, kinds = catalogue()
    root, held, others = folder(), [], []
    found = [p for p in root.iterdir() if p.is_file()] if root.is_dir() else []
    documents = root / "documents"
    found += [p for p in documents.iterdir() if p.is_file()] if documents.is_dir() else []
    for path in sorted(found, key=lambda p: p.name.lower()):
        name = path.relative_to(root).as_posix()
        if _NOT_SHOWN.search(name):
            continue
        kind = kind_of(name, kinds)
        if kind is None:
            others.append({"name": name, "bytes": path.stat().st_size})
        else:
            held.append(_described(path, name, kind))
    have = {f["name"] for f in held}
    can_add = [
        {
            "name": k.match,
            "title": k.title,
            "group": k.group,
            "gives": k.gives,
            "needed": k.needed,
            "start": bool(k.start),
        }
        for k in kinds
        if "*" not in k.match and k.edit and k.match not in have
    ]
    return {
        "building_id": settings.BUILDING_ID,
        "groups": groups,
        "files": held,
        "can_add": can_add,
        "others": others,
        "removed": removed(have),
    }


def removed(have: Set[str]) -> List[Dict[str, Any]]:
    """The files that were taken away and not put back, newest first: each as it last was."""
    trash = store._trash_dir()
    last: Dict[str, Dict[str, Any]] = {}
    for path in sorted(trash.iterdir()) if trash.is_dir() else []:
        found = re.fullmatch(r"(.+)\.(\d{8}-\d{6})(?:-\d+)?\.(?:bak|deleted)", path.name)
        name = (
            found[1].replace("__", "/", 1) if found and found[1].startswith("documents__") else ""
        )
        name = name or (found[1] if found else "")
        if not name or name in have or kind_of(name) is None:
            continue
        at = datetime.strptime(found[2], "%Y%m%d-%H%M%S").isoformat(timespec="minutes")
        last[name] = {"name": name, "id": path.name, "replaced": at}
    return sorted(last.values(), key=lambda f: f["replaced"], reverse=True)[:50]


def read(name: str) -> Dict[str, Any]:
    """One file's text and what it is for."""
    name = safe_name(name)
    path, kind = folder() / name, kind_of(name)
    if not path.is_file():
        raise FileNotFoundError(name)
    if kind is None or path.stat().st_size > MAX_TEXT or not kind.edit:
        raise ValueError(f"{name} is not shown as text; download it instead")
    return {
        **_described(path, name, kind),
        "text": path.read_text(encoding="utf-8", errors="replace"),
        "versions": versions(name),
    }


def start_text(name: str) -> str:
    """A first version of a file the building does not have, with the building's own names in it."""
    kind = kind_of(safe_name(name))
    if kind is None or not kind.start:
        return ""
    text = (config_file("file_templates") / kind.start).read_text(encoding="utf-8")
    values = {
        "ID": settings.BUILDING_ID,
        "NAME": settings.BUILDING_NAME,
        "NAMESPACE": settings.BUILDING_NAMESPACE,
        "TIMEZONE": settings.BUILDING_TIMEZONE,
    }
    for key, value in values.items():
        text = text.replace("{" + key + "}", str(value or ""))
    return text


# ------------------------------------------------------------------ checking
def _yaml_of(path: Path) -> Tuple[Any, str]:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")), ""
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        return None, f"it is not valid YAML{where}: {getattr(exc, 'problem', None) or exc}"
    except UnicodeDecodeError:
        return None, "it is not a text file in UTF-8"


def _check_yaml(path: Path, name: str) -> Checked:
    said, wrong = _yaml_of(path)
    if wrong:
        return Checked([wrong])
    return Checked([] if isinstance(said, dict) else ["it holds no settings"])


def _validator(function: str) -> Callable[[Path, str], Checked]:
    """One of the checks in input_validators.py, which the start-up and the script use too."""

    def check(path: Path, name: str) -> Checked:
        from orchestrator.services import input_validators

        if path.suffix.lower() in (".yaml", ".yml"):
            first = _check_yaml(path, name)
            if not first.ok:
                return first
        ok, said = getattr(input_validators, function)(path)
        lines = [re.sub(rf"^{re.escape(path.name)}:?\s*", "", str(s)) for s in said]
        return Checked([] if ok else lines, lines if ok else [])

    return check


def _check_building(path: Path, name: str) -> Checked:
    """building.yaml: it still names this building, its place in time, and stores that exist."""
    from zoneinfo import ZoneInfo

    from orchestrator.services.input_validators import (
        validate_inert_building_keys,
        validate_units,
    )

    said, wrong = _yaml_of(path)
    if wrong:
        return Checked([wrong])
    said = said if isinstance(said, dict) else {}
    out = Checked()
    if str(said.get("building_id") or "") != settings.BUILDING_ID:
        out.wrong.append(
            f"building_id has to stay '{settings.BUILDING_ID}': it names this building everywhere"
        )
    namespace = str(said.get("ontology_namespace") or "")
    if not re.fullmatch(r"https?://[^\s<>\"]+[#/]", namespace):
        out.wrong.append("ontology_namespace has to be a web address that ends with # or /")
    elif namespace != settings.BUILDING_NAMESPACE:
        out.wrong.append(
            "ontology_namespace differs from the one the building's model uses "
            f"({settings.BUILDING_NAMESPACE}). Change it on the Ontology page, with the model"
        )
    zone = said.get("timezone")
    if zone:
        try:
            ZoneInfo(str(zone))
        except Exception:
            out.wrong.append(f"'{zone}' is no timezone; write it as Europe/London")
    else:
        out.notes.append(
            "no timezone is stated, so 'today' is read in the timezone of the settings"
        )
    out.wrong += validate_units(path)[1]
    out.notes += validate_inert_building_keys(path)[1]
    stores = (said.get("storage") or {}).get("databases") if isinstance(said, dict) else None
    known = _stores_known()
    for key in stores or []:
        if known and str(key) not in known:
            out.wrong.append(f"storage names '{key}', which database_registry.yaml does not have")
    return out


def _stores_known() -> List[str]:
    from orchestrator.services import admin_config

    try:
        return [str(d["key"]) for d in admin_config.read_databases()]
    except Exception as exc:
        logger.debug(f"[building_files] stores not read: {exc}")
        return []


def _check_model(path: Path, name: str) -> Checked:
    """A Turtle file: it can be read, and the next start of the service would accept it.

    The service refuses to start on a model whose prefix names another building. A file with that
    fault, saved from a browser, would take the console itself away at the next restart.
    """
    from orchestrator.services import input_validators as iv
    from orchestrator.services.ttl_validator import validate_building_ttls

    try:
        from rdflib import Graph

        triples = len(Graph().parse(str(path), format="turtle"))
    except Exception as exc:
        first = " ".join(str(exc).split())
        return Checked([f"it is not valid Turtle: {first[:300]}"])
    if _is_shared_vocabulary(name):
        return Checked(notes=[f"{triples:,} statements of a shared vocabulary"])
    with tempfile.TemporaryDirectory() as made:
        alone = Path(made) / settings.BUILDING_ID
        alone.mkdir()
        shutil.copyfile(path, alone / path.name)
        report = validate_building_ttls(
            settings.BUILDING_ID, settings.BUILDING_NAMESPACE, settings.BUILDING_PREFIX, Path(made)
        )
        out = Checked([i.message for i in report.hard_failures], [])
        for check in (iv.validate_measurand_typing, iv.validate_identity_collisions):
            out.notes += [str(s) for s in check(alone)[1]]
    out.notes.insert(0, f"{triples:,} statements")
    return out


def _check_concepts(path: Path, name: str) -> Checked:
    out = _check_model(path, name)
    if out.ok:
        out.wrong += _validator("validate_concepts_ttl")(path, name).wrong
    return out


def _check_document(path: Path, name: str) -> Checked:
    """A page of text passes; a register is read as the service will read it, row by row."""
    from orchestrator.services.record_documents import is_record_document, lift_document

    if not is_record_document(path):
        return Checked(notes=["it is read as text"])
    read_as = lift_document(path, settings.BUILDING_NAMESPACE, mappings_dir())
    if read_as.errors:
        return Checked(read_as.errors)
    left = (
        f"; {read_as.unanswered} lines of the form are not filled in" if read_as.unanswered else ""
    )
    return Checked(notes=[f"{read_as.instances} records of kind '{read_as.record_type}'{left}"])


def _check_feeds(path: Path, name: str) -> Checked:
    out = _validator("validate_feeds_yaml")(path, name)
    if out.ok:
        from orchestrator.services.feeds.base import FeedSpec

        for entry in (_yaml_of(path)[0] or {}).get("feeds") or []:
            try:
                FeedSpec(**entry)
            except Exception as exc:
                out.wrong.append(f"{entry.get('id', '?')}: {_first_line(exc)}")
    return out


def _check_rules(path: Path, name: str) -> Checked:
    out = _validator("validate_rules_yaml")(path, name)
    if out.ok:
        from orchestrator.services.rules_engine import EcaRule

        for entry in (_yaml_of(path)[0] or {}).get("rules") or []:
            try:
                EcaRule(**entry)
            except Exception as exc:
                out.wrong.append(f"{entry.get('id', '?')}: {_first_line(exc)}")
    return out


def _first_line(exc: Exception) -> str:
    lines = [ln.strip() for ln in str(exc).splitlines() if ln.strip()]
    return "; ".join(lines[1:3]) if len(lines) > 1 else (lines[0] if lines else type(exc).__name__)


def _check_csv(path: Path, name: str) -> Checked:
    """A table some entry of feeds.yaml reads: it has a heading, and lines under it."""
    import csv

    with path.open(encoding="utf-8-sig", newline="") as held:
        rows = [r for r in csv.reader(held) if any(c.strip() for c in r)]
    if len(rows) < 2:
        return Checked(["it needs a line of headings and at least one line under it"])
    return Checked(notes=[f"{len(rows) - 1:,} lines, with the columns {', '.join(rows[0])}"])


_CHECKS: Dict[str, Callable[[Path, str], Checked]] = {
    "building": _check_building,
    "model": _check_model,
    "concepts": _check_concepts,
    "document": _check_document,
    "stores": _validator("validate_stores"),
    "datasources": _validator("validate_datasources_yaml"),
    "recipes": _validator("validate_recipes_yaml"),
    "rules": _check_rules,
    "channels": _validator("validate_channels_yaml"),
    "feeds": _check_feeds,
    "evidence": _validator("validate_evidence_policy_yaml"),
    "csv": _check_csv,
    "yaml": _check_yaml,
}


def mappings_dir() -> Path:
    """Where the kinds of record are described."""
    for root in (Path("/app/ontology"), _REPO / "ontology"):
        if (root / "record_documents").is_dir():
            return root / "record_documents"
    return _REPO / "ontology" / "record_documents"


def check(name: str, content: bytes) -> Checked:
    """Whether this may become the building's file of that name, before anything is written."""
    name = safe_name(name)
    kind = kind_of(name)
    if kind is None:
        return Checked([f"nothing reads a file called {name}"])
    if not content:
        return Checked(["the file is empty"])
    if len(content) > MAX_BYTES:
        return Checked([f"it is larger than {MAX_BYTES // 1048576} MB"])
    test = _CHECKS.get(kind.check)
    if test is None:
        return Checked()
    with tempfile.TemporaryDirectory() as made:
        path = Path(made) / Path(name).name
        path.write_bytes(content)
        try:
            return test(path, name)
        except Exception as exc:
            logger.warning(f"[building_files] check of {name} failed: {exc}", exc_info=True)
            return Checked([f"it could not be checked: {type(exc).__name__}: {_first_line(exc)}"])


# ------------------------------------------------------------------ versions
def _version_name(name: str) -> str:
    return name.replace("/", "__")


def keep_version(name: str) -> Optional[str]:
    """Copy the present version aside before it is replaced or taken away."""
    path = folder() / name
    if not path.is_file():
        return None
    trash = store._trash_dir()
    trash.mkdir(parents=True, exist_ok=True)
    stamp, n = time.strftime("%Y%m%d-%H%M%S"), 0
    while (to := trash / f"{_version_name(name)}.{stamp}{f'-{n}' if n else ''}.bak").exists():
        n += 1
    shutil.copy2(path, to)
    return to.name


def versions(name: str) -> List[Dict[str, Any]]:
    """The earlier versions of a file, newest first."""
    trash, called = store._trash_dir(), _version_name(safe_name(name))
    if not trash.is_dir():
        return []
    out = []
    for path in trash.iterdir():
        found = re.fullmatch(
            rf"{re.escape(called)}\.(\d{{8}}-\d{{6}})(?:-\d+)?\.(bak|deleted)", path.name
        )
        if found:
            at = datetime.strptime(found[1], "%Y%m%d-%H%M%S")
            out.append(
                {
                    "id": path.name,
                    "replaced": at.isoformat(timespec="minutes"),
                    "bytes": path.stat().st_size,
                    "was_removed": found[2] == "deleted",
                }
            )
    return sorted(out, key=lambda v: v["id"], reverse=True)[:20]


def version_bytes(name: str, version: str) -> bytes:
    """The content of one earlier version."""
    if version not in {v["id"] for v in versions(name)}:
        raise FileNotFoundError(version)
    return (store._trash_dir() / version).read_bytes()


def _write(name: str, content: bytes) -> None:
    """Put a file in place in one step, so that a reader never sees half of it."""
    path = folder() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".new-", delete=False) as made:
        made.write(content)
    Path(made.name).chmod(0o644)
    Path(made.name).replace(path)


# ------------------------------------------------------------------ saving and applying
@dataclass
class Hooks:
    """What the service does after a change. Given by main.py, which holds these parts."""

    graph_changed: Callable[..., Any]
    search_index: Callable[[Dict[str, Any]], None]
    index_documents: Callable[[], str]
    apply_rules: Callable[[], Any]


async def save(name: str, content: bytes, hooks: Hooks) -> Dict[str, Any]:
    """Check a new version, keep the present one, write it, and put it to work."""
    name = safe_name(name)
    said = await asyncio.get_event_loop().run_in_executor(None, check, name, content)
    out: Dict[str, Any] = {"name": name, "ok": said.ok, "wrong": said.wrong, "notes": said.notes}
    if not said.ok:
        return out
    kind = kind_of(name)
    assert kind is not None  # nosec B101 - check() refuses a name of no kind
    out["title"], out["applies"] = kind.title, kind.applies
    if name.endswith(".ttl") and "/" not in name:
        text = content.decode("utf-8-sig")
        done = await store.persist_ttl_file(name, text)
        out["name"] = Path(done["file"]).name
        out["ok"] = bool(done.get("ok"))
        if not done.get("ok"):
            out["wrong"] = [
                "it is saved, but the graph did not take it. It is loaded at next start"
            ]
        await hooks.graph_changed(text)
        hooks.search_index(out)
        return out
    keep_version(name)
    _write(name, content)
    out.update(await _apply(name, kind, hooks))
    logger.info(f"[building_files] saved {name} ({len(content)} B), applies={kind.applies}")
    return out


async def _apply(name: str, kind: Kind, hooks: Hooks) -> Dict[str, Any]:
    if kind.applies == INDEXED:
        return {"job": hooks.index_documents()}
    if kind.group == "plans":
        return await _read_plan(folder() / name)
    if name == "recipes.yaml":
        from orchestrator.services.recipe_registry import recipe_registry

        recipe_registry.reload(settings.BUILDING_ID)
    elif name in ("rules.yaml", "channels.yaml"):
        from orchestrator.services.notification_service import (
            reset_notification_service,
        )

        reset_notification_service()
        hooks.apply_rules()
    return {}


async def _read_plan(path: Path) -> Dict[str, Any]:
    """Measure a floor's drawings. One that cannot be read is kept, and said to be so."""
    from orchestrator.services.floor_plan_registry import get_floor_plan_registry

    try:
        plan = await get_floor_plan_registry().read_floor(path)
    except Exception as exc:
        logger.error(f"[building_files] {path.name} not read: {exc}", exc_info=True)
        return {"ok": False, "wrong": [f"it is saved, and could not be read: {_first_line(exc)}"]}
    if not plan:
        return {"notes": ["it is saved; no rooms were found in it"]}
    known = sum(1 for s in plan.spaces if s.ontology_iri)
    said = f"floor {plan.floor}: {len(plan.spaces)} spaces, {known} of them in the building's model"
    return {"notes": [said]}


async def remove(name: str, hooks: Hooks) -> Dict[str, Any]:
    """Take a file away. It is kept among the earlier versions and can be put back."""
    name = safe_name(name)
    kind = kind_of(name)
    path = folder() / name
    if kind is None or not path.is_file():
        raise FileNotFoundError(name)
    if name == "building.yaml" or _is_shared_vocabulary(name):
        raise ValueError(f"{name} is needed, so it cannot be removed; change it instead")
    if name.endswith(".ttl") and "/" not in name:
        await store.trash_ttl_file(name)
        await hooks.graph_changed("")
        return {"name": name, "applies": NOW}
    kept = keep_version(name)
    path.unlink()
    logger.info(f"[building_files] removed {name}; kept as {kept}")
    if kind.group == "plans":
        from orchestrator.services.floor_plan_registry import get_floor_plan_registry

        await get_floor_plan_registry().drop_drawing(path)
        return {"name": name, "applies": kind.applies}
    return {"name": name, "applies": kind.applies, **await _apply(name, kind, hooks)}


# ------------------------------------------------------------------ many at once
def starter_notes() -> Set[str]:
    """The files that every new folder starts with and that nothing reads: a guide, an example.

    Sent back with the rest of a folder they would be taken for documents of the building, and
    what they say of OntoSage would be told as a fact of the place.
    """
    root = config_file("building_template")
    found = root.iterdir() if root.is_dir() else []
    return {p.name.lower() for p in found if p.is_file() and kind_of(p.name) is None}


def place_for(filename: str, floor: Optional[int] = None) -> str:
    """Where an uploaded file belongs: its name in the building's folder, by what it is.

    A PDF is a floor plan when its name says which floor it is of, and a document otherwise.
    """
    base = _SAFE_PART.sub("_", Path(str(filename).replace("\\", "/")).name).strip()
    suffix = Path(base).suffix.lower()
    if base.lower() in starter_notes():
        raise ValueError(
            f"{base}: this comes with every new folder and is not read. "
            "If it is a document of yours, give it another name"
        )
    if suffix == ".ttl":
        return base.replace(" ", "_")
    of_floor = re.search(r"\b(?:floor|level|storey)[ _-]*(\d{1,2})\b", base, re.I)
    if suffix in (".dwg", ".dxf") or (suffix == ".pdf" and (of_floor or floor is not None)):
        number = floor if floor is not None else int(of_floor[1]) if of_floor else None
        if number is None:
            raise ValueError(f"{base}: say which floor it is of, as in 'Main building floor 2.dwg'")
        return f"{_drawn_as(Path(base).stem)} floor {number}{suffix}"
    if kind_of(base) is not None:
        return base
    if suffix in (".md", ".txt", ".pdf"):
        return f"documents/{base}"
    raise ValueError(
        f"{base}: nothing in the building's folder is read from a {suffix or '?'} file"
    )


def _drawn_as(stem: str) -> str:
    """The building's name at the front of a drawing's: its own, or the one this building goes by.

    A plan named after anything else belongs to no building, and nothing would ever show it. The
    name the other drawings have comes first: two drawings of a floor are joined by it.
    """
    from orchestrator.services.floor_plan_registry import _DRAWING, get_floor_plan_registry

    called = re.split(r"[ _-]*\b(?:floor|level|storey)[ _-]*\d", stem, maxsplit=1, flags=re.I)[0]
    owns = get_floor_plan_registry().owns
    there = [m["building"] for m in (_DRAWING.match(p.name) for p in folder().glob("*")) if m]
    names = [called.strip(), *sorted(there), settings.BUILDING_ID]
    return next((n for n in names if n and owns(n)), settings.BUILDING_ID)


def unpack(filename: str, content: bytes) -> List[Tuple[str, bytes]]:
    """An uploaded file, or the files in an uploaded zip: (name, content) for each."""
    if not filename.lower().endswith(".zip"):
        return [(filename, content)]
    out, total, notes = [], 0, starter_notes()
    try:
        opened = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise ValueError(
            f"{filename} could not be opened as a zip; send its files themselves"
        ) from None
    with opened as held:
        for item in held.infolist():
            name = item.filename.replace("\\", "/")
            if item.is_dir() or _NOT_SHOWN.search(name) or "__MACOSX" in name:
                continue
            total += item.file_size
            if total > 6 * MAX_BYTES or len(out) >= 500:
                raise ValueError("the zip holds too much; send it in parts")
            within = "documents/" if "/documents/" in f"/{name}" else ""
            if not within and Path(name).name.lower() in notes:
                continue
            try:
                out.append((within + Path(name).name, held.read(item)))
            except (RuntimeError, zipfile.BadZipFile, NotImplementedError):
                raise ValueError(
                    f"{name} in the zip is damaged or has a password; send the files without one"
                ) from None
    return out


def pack() -> bytes:
    """The building's folder as one zip, to keep or to take to another machine. No passwords:
    those are in the settings (.env) and never in this folder."""
    root, out = folder(), io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as held:
        for path in sorted(root.rglob("*")):
            name = path.relative_to(root).as_posix()
            if path.is_file() and not re.search(r"(^|/)\.|\.(bak|tmp|lock)\b|\.bak-", name):
                held.write(path, name)
    return out.getvalue()
