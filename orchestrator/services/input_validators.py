"""
T37 — Per-building config file validators.

Validates all per-building config files at swap/startup time so bad configs
produce actionable error messages rather than silent misbehaviour.

Validation philosophy:
  - REQUIRED files (building.yaml, *.ttl): hard-fail → swap/startup aborts.
  - OPTIONAL files (feeds, recipes, rules, channels, benchmarks, concepts, docs):
    warn + skip → orchestrator still boots, but the feature is disabled.
  - Each validator returns (ok: bool, issues: List[str]) so callers can
    aggregate and report all problems at once.

Usage:
    from orchestrator.services.input_validators import validate_building_input
    ok, report = validate_building_input("bldg2", Path("input"))
"""

from __future__ import annotations

import csv
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

#: Fallback only. The authority on which feed types are dispatchable is the
#: registry's own adapter map — this list drifted behind it and rejected a
#: correctly-declared timetable feed that the registry ingests happily.
_FEED_TYPES_FALLBACK = {"csv_drop", "rest_poll", "events"}
#: A telemetry feed becomes a Brick point with rows in a database, so it must say
#: which class and which store. An institutional source produces EVENTS, not a
#: point: it has neither, and demanding them reported a working feed as broken.
_FEED_REQUIRED_KEYS = {"id", "type", "brick_class", "storage"}
_INSTITUTIONAL_REQUIRED_KEYS = {"id", "type", "path"}
_RECIPE_KINDS = {"threshold", "range", "aggregate", "correlate", "trend", "estimate", "benchmark"}
_RULE_OPS = {">", "<", ">=", "<=", "==", "!="}
_CHANNEL_TYPES = {"log", "webhook", "smtp"}
_BENCHMARKS_REQUIRED_COLS = {"metric", "p25", "p50", "p75", "unit", "source"}
_DOCS_ALLOWED_EXTENSIONS = {".md", ".txt", ".pdf"}
_DATASOURCE_KINDS = {"timeseries", "text_reports", "events"}  # events store: V5-T07/T31
_DATASOURCE_REQUIRED_KEYS = {"id", "label", "modality", "provenance_system"}
_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


# ── Individual file validators ────────────────────────────────────────────────


def _known_feed_types() -> Tuple[set, set]:
    """(every dispatchable feed type, the institutional subset).

    Read from the feed registry rather than restated here: a second copy of this
    list is what let feeds.yaml declare a working `timetable` feed and have the
    swap-time validator call it an unknown type with two missing keys.
    """
    try:
        from orchestrator.services.feeds.registry import (  # local: keeps validators light
            _ADAPTER_CLASSES,
            _INSTITUTIONAL_KINDS,
        )

        return set(_ADAPTER_CLASSES), set(_INSTITUTIONAL_KINDS)
    except Exception as exc:  # pragma: no cover — registry import is not required to validate
        logger.debug(f"[input_validator] feed registry unavailable ({exc}); using fallback types")
        return set(_FEED_TYPES_FALLBACK), set()


def validate_feeds_yaml(path: Path) -> Tuple[bool, List[str]]:
    """Validate feeds.yaml — each feed must have required keys and a known type."""
    issues: List[str] = []
    if not path.exists():
        return True, []  # optional file — absence is fine

    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        return False, [f"feeds.yaml: YAML parse error — {exc}"]

    feeds = data.get("feeds", [])
    if not isinstance(feeds, list):
        return False, ["feeds.yaml: 'feeds' key must be a list"]

    known_types, institutional = _known_feed_types()

    seen_ids: set = set()
    for i, feed in enumerate(feeds):
        if not isinstance(feed, dict):
            issues.append(f"feeds.yaml[{i}]: entry must be a dict")
            continue
        fid = feed.get("id", f"<entry {i}>")
        if fid in seen_ids:
            issues.append(f"feeds.yaml: duplicate feed id '{fid}'")
        seen_ids.add(fid)
        ftype = feed.get("type")
        required = _INSTITUTIONAL_REQUIRED_KEYS if ftype in institutional else _FEED_REQUIRED_KEYS
        missing = required - set(feed.keys())
        if missing:
            issues.append(f"feeds.yaml[{fid}]: missing required keys: {sorted(missing)}")
        if ftype not in known_types:
            issues.append(f"feeds.yaml[{fid}]: type='{ftype}' not in {sorted(known_types)}")
        field_map = feed.get("field_map", {})
        if field_map and "value" not in field_map.values():
            issues.append(f"feeds.yaml[{fid}]: field_map must map at least one column to 'value'")

    return len(issues) == 0, issues


def validate_recipes_yaml(path: Path) -> Tuple[bool, List[str]]:
    """Validate recipes.yaml — each recipe must have a known kind and a params dict."""
    issues: List[str] = []
    if not path.exists():
        return True, []

    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        return False, [f"recipes.yaml: YAML parse error — {exc}"]

    recipes = data.get("recipes", data)
    if not isinstance(recipes, dict):
        return False, ["recipes.yaml: top-level must be a dict of recipe_id → definition"]

    for rid, recipe in recipes.items():
        if not isinstance(recipe, dict):
            issues.append(f"recipes.yaml[{rid}]: entry must be a dict")
            continue
        kind = recipe.get("kind")
        if kind not in _RECIPE_KINDS:
            issues.append(f"recipes.yaml[{rid}]: kind='{kind}' not in {_RECIPE_KINDS}")
        if "params" not in recipe:
            issues.append(f"recipes.yaml[{rid}]: missing 'params' dict")
        elif not isinstance(recipe["params"], dict):
            issues.append(f"recipes.yaml[{rid}]: 'params' must be a dict")

    return len(issues) == 0, issues


def validate_rules_yaml(path: Path) -> Tuple[bool, List[str]]:
    """Validate rules.yaml — each rule must have valid trigger operator and action type."""
    issues: List[str] = []
    if not path.exists():
        return True, []

    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        return False, [f"rules.yaml: YAML parse error — {exc}"]

    rules = data.get("rules", [])
    if not isinstance(rules, list):
        return False, ["rules.yaml: 'rules' key must be a list"]

    seen_ids: set = set()
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict):
            issues.append(f"rules.yaml[{i}]: entry must be a dict")
            continue
        rid = rule.get("id", f"<entry {i}>")
        if rid in seen_ids:
            issues.append(f"rules.yaml: duplicate rule id '{rid}'")
        seen_ids.add(rid)

        trigger = rule.get("trigger", {})
        if not isinstance(trigger, dict):
            issues.append(f"rules.yaml[{rid}]: 'trigger' must be a dict")
        else:
            if not trigger.get("concept") and not trigger.get("sensor_uuid"):
                issues.append(f"rules.yaml[{rid}]: trigger must have 'concept' or 'sensor_uuid'")
            op = trigger.get("op")
            if op not in _RULE_OPS:
                issues.append(f"rules.yaml[{rid}]: trigger.op='{op}' not in {_RULE_OPS}")
            if trigger.get("threshold") is None:
                issues.append(f"rules.yaml[{rid}]: trigger.threshold is required")
            # A word names a whole kind of sensor. The engine does not load such a rule until it
            # says which of them it watches, and until 30 December 2026 only its log said so.
            if trigger.get("concept") and not trigger.get("sensor_uuid"):
                if trigger.get("scope") not in ("all", "first_reporting"):
                    issues.append(
                        f"rules.yaml[{rid}]: a rule on a word needs trigger.scope: all "
                        "(every sensor of that kind) or first_reporting (one of them)"
                    )

        action = rule.get("action", {})
        if not isinstance(action, dict):
            issues.append(f"rules.yaml[{rid}]: 'action' must be a dict")
        elif action.get("type") not in {"notify"}:
            issues.append(
                f"rules.yaml[{rid}]: action.type='{action.get('type')}' — "
                "only 'notify' is supported in this deployment"
            )

    return len(issues) == 0, issues


def validate_channels_yaml(path: Path) -> Tuple[bool, List[str]]:
    """Validate channels.yaml — each channel must have a known type."""
    issues: List[str] = []
    if not path.exists():
        return True, []

    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        return False, [f"channels.yaml: YAML parse error — {exc}"]

    channels = data.get("channels", [])
    if not isinstance(channels, list):
        return False, ["channels.yaml: 'channels' key must be a list"]

    for i, ch in enumerate(channels):
        if not isinstance(ch, dict):
            issues.append(f"channels.yaml[{i}]: entry must be a dict")
            continue
        if ch.get("type") not in _CHANNEL_TYPES:
            issues.append(f"channels.yaml[{i}]: type='{ch.get('type')}' not in {_CHANNEL_TYPES}")

    return len(issues) == 0, issues


def validate_benchmarks_csv(path: Path) -> Tuple[bool, List[str]]:
    """Validate benchmarks.csv — required columns must be present in header."""
    if not path.exists():
        return True, []

    try:
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            header = next(reader, None)
        if header is None:
            return False, ["benchmarks.csv: file is empty"]
        cols = {c.strip().lower() for c in header}
        missing = _BENCHMARKS_REQUIRED_COLS - cols
        if missing:
            return False, [f"benchmarks.csv: missing required columns: {sorted(missing)}"]
        # CAVEAT-1697: valid, and read by nothing -- the deliberation scorer skips benchmark
        # criteria until a reader exists. Said at boot so an operator does not tune it in vain.
        note = (
            "benchmarks.csv is valid but has no effect yet: no answer reads it "
            "(deliberation/scorer.py skips benchmark criteria)"
        )
        logger.info(f"[input_validator] {note}")
        return True, [note]
    except Exception as exc:
        return False, [f"benchmarks.csv: read error — {exc}"]


#: building.yaml keys that are parsed by nothing (CAVEAT-1697). `capability_routing` drove the
#: capability-KB semantic router removed with capability.yaml (TODO-012); storage `routes`,
#: `primary` and `fallback` were never read -- routing is by each sensor's ref:storedAt.
_INERT_BUILDING_KEYS = ("capability_routing",)
_INERT_STORAGE_KEYS = ("routes", "primary", "fallback")


def validate_units(path: Path) -> Tuple[bool, List[str]]:
    """The units a building states for sensors that state none: each has to be one that is known.

    A misspelt unit was printed after every reading, and the reading was judged by no range.
    """
    from orchestrator.services.units import is_known

    if not path.exists():
        return True, []
    try:
        said = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("units")
    except Exception as exc:
        return False, [f"{path.name}: unreadable: {exc}"]
    if said in (None, {}):
        return True, []
    if not isinstance(said, dict):
        return False, [f'{path.name}: write units: as one line for each, temperature: "°F"']
    errors = []
    for quantity, unit in said.items():
        if not is_known(str(unit)):
            errors.append(
                f"{path.name}: units: '{unit}' for {quantity} is no unit known here "
                '(write for example "°F", cfm, psi, kWh or gal; a cooling load in tons is TR)'
            )
    return not errors, errors


def validate_inert_building_keys(path: Path) -> Tuple[bool, List[str]]:
    """Name building.yaml keys that do nothing, so an operator does not edit them in vain."""
    if not path.exists():
        return True, []
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return True, []  # building.yaml's own validity is checked elsewhere
    notes: List[str] = []
    for key in _INERT_BUILDING_KEYS:
        if key in doc:
            notes.append(f"building.yaml: '{key}' has no effect (nothing reads it)")
    storage = doc.get("storage") or {}
    if isinstance(storage, dict):
        for key in _INERT_STORAGE_KEYS:
            if key in storage:
                notes.append(
                    f"building.yaml: 'storage.{key}' has no effect — a sensor's store is chosen "
                    "by its ref:storedAt"
                )
    for n in notes:
        logger.info(f"[input_validator] {n}")
    return True, notes


def validate_concepts_ttl(path: Path) -> Tuple[bool, List[str]]:
    """Validate concepts.ttl — must parse as Turtle and contain >=1 hbco:Concept."""
    if not path.exists():
        return True, []

    try:
        import rdflib

        g = rdflib.Graph()
        g.parse(str(path), format="turtle")
    except Exception as exc:
        return False, [f"concepts.ttl: Turtle parse error — {exc}"]

    # Optional check: warn if it claims to be a concepts overlay but has no hbco:Concept
    HBCO_CONCEPT = "http://ontosage.org/hbco#Concept"
    has_concept = any(str(o) == HBCO_CONCEPT for _, _, o in g.triples((None, None, None)))
    if not has_concept and len(g) > 0:
        # Triples exist but none declare hbco:Concept — likely a mistake
        return False, [
            "concepts.ttl: file has triples but no hbco:Concept instances "
            "(check @prefix and rdf:type declarations)"
        ]
    return True, []


def _known_ts_tables(input_root: Path) -> Optional[set]:
    """Table keys declared in database_registry.yaml, or None if not found.

    Returns None (rather than empty set) when the registry can't be read, so
    callers can skip the cross-check instead of failing every ts_table.
    """
    for candidate in (
        input_root / "database_registry.yaml",
        Path("input") / "database_registry.yaml",
    ):
        if candidate.is_file():
            try:
                with open(candidate, encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                dbs = data.get("databases", {})
                if isinstance(dbs, dict):
                    return set(dbs.keys())
            except Exception:
                return None
    return None


def validate_datasources_yaml(
    path: Path, input_root: Optional[Path] = None
) -> Tuple[bool, List[str]]:
    """Validate datasources.yaml — the toggleable synthetic data source manifest.

    Checks: unique ids, known kind, hex color, timeseries sources declare a
    ts_table that exists in database_registry.yaml, and timeseries points carry
    brick_class + location.
    """
    issues: List[str] = []
    if not path.exists():
        return True, []  # optional file

    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as exc:
        return False, [f"datasources.yaml: YAML parse error — {exc}"]

    sources = data.get("datasources", [])
    if not isinstance(sources, list):
        return False, ["datasources.yaml: 'datasources' key must be a list"]

    known_tables = _known_ts_tables(input_root or path.parent)
    seen_ids: set = set()
    for i, src in enumerate(sources):
        if not isinstance(src, dict):
            issues.append(f"datasources.yaml[{i}]: entry must be a dict")
            continue
        sid = src.get("id", f"<entry {i}>")
        if sid in seen_ids:
            issues.append(f"datasources.yaml: duplicate source id '{sid}'")
        seen_ids.add(sid)

        missing = _DATASOURCE_REQUIRED_KEYS - set(src.keys())
        if missing:
            issues.append(f"datasources.yaml[{sid}]: missing required keys: {sorted(missing)}")

        kind = src.get("kind", "timeseries")
        if kind not in _DATASOURCE_KINDS:
            issues.append(f"datasources.yaml[{sid}]: kind='{kind}' not in {_DATASOURCE_KINDS}")

        color = src.get("color", "#888888")
        if not _HEX_COLOR.match(str(color)):
            issues.append(f"datasources.yaml[{sid}]: color='{color}' is not a hex color")

        if kind == "timeseries":
            ts_table = src.get("ts_table")
            if not ts_table:
                issues.append(f"datasources.yaml[{sid}]: timeseries source requires 'ts_table'")
            elif known_tables is not None and ts_table not in known_tables:
                issues.append(
                    f"datasources.yaml[{sid}]: ts_table='{ts_table}' not declared in "
                    f"database_registry.yaml"
                )
            for j, pt in enumerate(src.get("points", []) or []):
                if not isinstance(pt, dict):
                    issues.append(f"datasources.yaml[{sid}].points[{j}]: must be a dict")
                    continue
                for key in ("local", "brick_class", "location"):
                    if not pt.get(key):
                        issues.append(f"datasources.yaml[{sid}].points[{j}]: missing '{key}'")

    return len(issues) == 0, issues


def validate_documents_dir(path: Path) -> Tuple[bool, List[str]]:
    """Validate documents/ — only allowed extensions; flag unknown file types."""
    if not path.exists():
        return True, []

    issues: List[str] = []
    for f in path.iterdir():
        if f.is_file() and f.suffix.lower() not in _DOCS_ALLOWED_EXTENSIONS:
            issues.append(
                f"documents/{f.name}: extension '{f.suffix}' not in "
                f"{_DOCS_ALLOWED_EXTENSIONS} — file will not be indexed"
            )
    return len(issues) == 0, issues


# ── Aggregate validator ───────────────────────────────────────────────────────


def _flat_building_matches(yaml_path: Path, building_id: str) -> bool:
    """True when a flat input/building.yaml belongs to `building_id`.

    Accepts it if building.yaml declares the same building_id, or declares none
    (single-building deployments often omit it). Returns False on read errors so
    a corrupt file does not silently pass validation against the wrong building.
    """
    try:
        import yaml as _yaml

        with open(yaml_path, "r", encoding="utf-8") as fh:
            data = _yaml.safe_load(fh) or {}
        declared = data.get("building_id")
        return declared is None or str(declared) == building_id
    except Exception:
        return False


_EVIDENCE_GATES = (
    "freshness",
    "completeness",
    "agreement",
    "spatial_adequacy",
    "calibration",
    "consequence",
)
_EVIDENCE_GATE_MODES = ("advisory", "enforcing")


def validate_evidence_policy_yaml(path: Path) -> Tuple[bool, List[str]]:
    """Validate the optional per-building evidence_policy.yaml overlay (V6-T04).

    The overlay narrows or widens the shipped defaults in ``config/evidence_policy.yaml``.
    The loader already ignores an unreadable overlay so a typo cannot take a building's
    evidence policy down at runtime -- but silently ignoring it is a poor way to LEARN that
    a threshold never took effect. Catching it here means the operator hears about it at
    swap time, when they can still fix it, rather than discovering weeks later that a gate
    they thought they had tuned was running on defaults.

    Absent is valid: like every other optional per-building file, absence means "use the
    defaults", not "misconfigured".
    """
    if not path.exists():
        return True, []
    issues: List[str] = []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, [f"evidence_policy.yaml: YAML parse error - {exc}"]
    if data is None:
        return True, ["evidence_policy.yaml: empty; shipped defaults apply"]
    if not isinstance(data, dict):
        return False, ["evidence_policy.yaml: top level must be a mapping"]

    fresh = data.get("freshness")
    if fresh is not None:
        if not isinstance(fresh, dict):
            issues.append("evidence_policy.yaml: 'freshness' must be a mapping")
        else:
            per = fresh.get("by_modality") or {}
            if not isinstance(per, dict):
                issues.append("evidence_policy.yaml: freshness.by_modality must be a mapping")
            else:
                for modality, spec in per.items():
                    if not isinstance(spec, dict):
                        issues.append(
                            f"evidence_policy.yaml: freshness.{modality} must be a mapping"
                        )
                        continue
                    age = spec.get("max_age_minutes")
                    if age is not None and (not isinstance(age, (int, float)) or age <= 0):
                        issues.append(
                            f"evidence_policy.yaml: freshness.{modality}.max_age_minutes "
                            f"must be a positive number (got {age!r})"
                        )

    comp = data.get("completeness")
    if isinstance(comp, dict):
        cov = comp.get("min_window_coverage")
        if cov is not None and (not isinstance(cov, (int, float)) or not 0.0 <= cov <= 1.0):
            issues.append(
                "evidence_policy.yaml: completeness.min_window_coverage must be a fraction "
                f"between 0 and 1 (got {cov!r}) - 90 is not 0.90"
            )

    gates = data.get("gates")
    if gates is not None:
        if not isinstance(gates, dict):
            issues.append("evidence_policy.yaml: 'gates' must be a mapping")
        else:
            for gate, spec in gates.items():
                if gate not in _EVIDENCE_GATES:
                    issues.append(
                        f"evidence_policy.yaml: unknown gate '{gate}' "
                        f"(known: {', '.join(_EVIDENCE_GATES)}) - a typo here means the gate "
                        f"you meant to configure is still running on its default"
                    )
                    continue
                mode = (spec or {}).get("mode") if isinstance(spec, dict) else None
                if mode is not None and str(mode).lower() not in _EVIDENCE_GATE_MODES:
                    issues.append(
                        f"evidence_policy.yaml: gates.{gate}.mode must be one of "
                        f"{_EVIDENCE_GATE_MODES} (got {mode!r}); treated as advisory"
                    )

    return (not issues), issues


def _strip_turtle_comments(text: str) -> str:
    """Turtle source with comments removed, so prose is not scanned as data.

    The dangling-reference check reported `bldg:VAV_Floor5_` — a name that exists
    nowhere, read out of a COMMENT explaining the very defect it was looking for
    (`bldg:VAV_Floor5_*`, truncated at the asterisk). A validator that reads prose
    as triples manufactures findings, and a check nobody trusts is worse than none.

    `#` only starts a comment outside a quoted literal and outside an angle-bracket
    IRI — `<http://example.org/ns#Thing>` and `"a # sign"` both contain one legally.
    """
    out = []
    for line in text.splitlines():
        in_quote = False
        in_iri = False
        quote_char = ""
        cut = None
        i = 0
        while i < len(line):
            ch = line[i]
            if in_quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote_char:
                    in_quote = False
            elif in_iri:
                if ch == ">":
                    in_iri = False
            elif ch in ('"', "'"):
                in_quote = True
                quote_char = ch
            elif ch == "<":
                in_iri = True
            elif ch == "#":
                cut = i
                break
            i += 1
        out.append(line if cut is None else line[:cut])
    return "\n".join(out)


# ── measurand typing ────────────────────────────────────────────────────────
# A Brick Point measures ONE quantity. When an instance is asserted into two
# families at once — a volatile organic compound also typed as particulate
# matter, nitrogen dioxide also typed as carbon monoxide — a question about one
# gas can be answered with a reading of the other, against a different exposure
# limit. Both were live in bldg1 (CAVEAT-286). These families are disjoint by
# construction: nothing physically measures two of them through one Point.
#: Fallback only. The AUTHORITY is ontology/measurand_kinds.ttl, which declares what
#: each confusable Brick class measures; this list exists so a validator still works
#: when the ontology file is absent. It is also a record of why one owner matters:
#: this table named `PM2_5_Level_Sensor` and `PM1_0_Level_Sensor` with underscores,
#: while Brick spells them `PM2.5_Level_Sensor` and `PM1_Level_Sensor` — so those two
#: entries matched nothing at all, and the particulate family was quietly half its
#: intended size. Reading the declarations fixes that by construction.
_MEASURAND_FAMILIES_FALLBACK: Dict[str, set] = {
    "particulate matter": {
        "Particulate_Matter_Sensor",
        "PM1_Level_Sensor",
        "PM2.5_Level_Sensor",
        "PM10_Level_Sensor",
    },
    "volatile organic compounds": {"TVOC_Level_Sensor", "TVOC_Sensor"},
    "carbon monoxide": {"CO_Level_Sensor", "CO_Sensor"},
    "carbon dioxide": {"CO2_Level_Sensor", "CO2_Sensor"},
    "nitrogen dioxide": {"NO2_Level_Sensor"},
    "methane": {"Methane_Level_Sensor"},
    "ozone": {"Ozone_Level_Sensor"},
    "formaldehyde": {"Formaldehyde_Level_Sensor"},
}


def _class_to_family() -> Dict[str, str]:
    """{brick class: measurand}, from the ontology when it is there.

    Brick's own hierarchy cannot answer this -- it makes TVOC_Sensor a subclass of
    Particulate_Matter_Sensor -- so the declarations are OntoSage's, and this reads
    them rather than keeping a second copy (CAVEAT-286).
    """
    try:
        from orchestrator.services.measurand_kinds import _kinds, measurand_label

        declared = _kinds()
        if declared:
            return {cls: measurand_label(kind) for cls, kind in declared.items()}
    except Exception as exc:  # pragma: no cover - the ontology file is optional
        logger.debug(f"[input_validator] measurand declarations unavailable: {exc}")
    return {c: fam for fam, cs in _MEASURAND_FAMILIES_FALLBACK.items() for c in cs}


_INSTANCE_TYPES_RE = re.compile(r"^(\w+:[^\s]+)\s+(?:a|rdf:type)\s+([^;.]+)[;.]", re.M)


def _measurand_conflicts(text: str) -> List[Tuple[str, List[str]]]:
    """Instances in `text` that assert two mutually exclusive measurands."""
    _fams = _class_to_family()
    out: List[Tuple[str, List[str]]] = []

    def _brick_relates(a: str, b: str) -> bool:
        """True when Brick's OWN hierarchy already puts one class under the other.

        Asserting both brick:TVOC_Level_Sensor and brick:Particulate_Matter_Sensor is
        redundant, not contradictory: Brick declares the first a subclass of the
        second (Brick_v1.4.ttl:31248). Flagging it would report Brick-conformant data
        as broken, which is how a conformance check gets switched off.

        What IS a defect is two measurands where NEITHER subsumes the other —
        nitrogen dioxide asserted as carbon monoxide, which is the half of CAVEAT-286
        that was real.
        """
        try:
            from orchestrator.services.measurand_kinds import foreign_descendants
        except Exception:  # pragma: no cover - the ontology file is optional
            return False
        return b in foreign_descendants(a) or a in foreign_descendants(b)

    for subject, types in _INSTANCE_TYPES_RE.findall(text):
        classes = [t for t in re.findall(r"brick:([\w.]+)", types) if t in _fams]
        clashing = [
            (a, b)
            for i, a in enumerate(classes)
            for b in classes[i + 1 :]
            if _fams[a] != _fams[b] and not _brick_relates(a, b)
        ]
        if clashing:
            out.append((subject, sorted({_fams[c] for pair in clashing for c in pair})))
    return out


def validate_measurand_typing(path: Path) -> Tuple[bool, List[str]]:
    """Check every *.ttl in a building directory for contradictory sensor typing."""
    if not path.is_dir():
        return True, []
    issues: List[str] = []
    for ttl in sorted(path.glob("*.ttl")):
        # Brick/vendored TBox files declare the class hierarchy itself; a class
        # legitimately sits under several parents there.
        if ttl.name.lower().startswith("brick"):
            continue
        try:
            text = _strip_turtle_comments(ttl.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:  # pragma: no cover - unreadable file
            issues.append(f"{ttl.name}: unreadable ({exc})")
            continue
        for subject, fams in _measurand_conflicts(text):
            issues.append(
                f"{ttl.name}: {subject} is typed as both "
                + " and ".join(fams)
                + " — one Point measures one quantity, so a question about one "
                "would be answered with a reading of the other"
            )
    return (not issues), issues


# ── dangling references ─────────────────────────────────────────────────────
#: Relations whose object must be a real thing in this building. A point saying
#: `brick:isPointOf bldg:AHU_Floor5` against a subject declared in NO file is not a
#: harmless typo: a reasoner types the dangling reference as equipment from the
#: property's range, so the live graph looks complete while `input/` cannot
#: reproduce it. bldg1 carried thirty such points under a phantom AHU and fourteen
#: under seven phantom VAVs, and `brick:AHU` counted fourteen instances for six
#: physical units as a result (BUG-249).
_REFERENCE_PREDICATES = (
    "isPointOf",
    "isPartOf",
    "hasPart",
    "feeds",
    "isFedBy",
    "hasLocation",
    "isLocatedIn",
    "measures",
    "isMeasuredBy",
)

#: The SAME rule for OntoSage's own relations, and it was missing until 2026-09-06.
#:
#: This check covered `brick:` predicates only, so `ontosage:statusOf` pointing at nothing
#: was invisible to it. 14 of bldg1's 64 asset statuses named an IRI with zero triples --
#: the reception, the cafe, the makerspace, the prayer room, the showers, the lift -- and
#: every one answered "not recorded in this building's model" about a thing the building
#: has (BUG-438). The validator was working exactly as written and had nothing to say,
#: which is the least useful kind of passing check.
#:
#: These are the object properties whose range is a building entity: the object has to be
#: something the building DECLARES, not a bare IRI a reasoner will type from the range.
#: `measuresQuantityKind` and `answeredBy` are deliberately absent -- their ranges are
#: vocabulary terms, declared in ontology/ rather than in a building's own files.
_ONTOSAGE_REFERENCE_PREDICATES = (
    "statusOf",
    "locatedIn",
    "servesSpace",
    "servesFloor",
    "servedByPoint",
    "appliesToArea",
    "aboutSpace",
    "aboutEquipment",
    "aboutPoint",
    "coversAsset",
    "environmentalBoundary",
    "periodLocation",
    "relatedTopic",
    "concernsIssue",
    "amenityStatus",
    "serviceStatus",
    "hasConfigurationPeriod",
    "supersedes",
)

#: Vocabulary namespaces are declared in files this scan deliberately skips (the
#: vendored Brick TBox, ontology/*.ttl). Flagging them would bury the findings that
#: mean something under thousands that do not.
_VOCAB_PREFIXES = frozenset(
    {
        "brick",
        "ontosage",
        "ref",
        "rdf",
        "rdfs",
        "owl",
        "xsd",
        "qudt",
        "unit",
        "sh",
        "skos",
        "s223",
        "bacnet",
        "ashrae",
        "hbco",
        "tag",
        "sosa",
        "quantitykind",
        "dcterms",
        "vcard",
        "foaf",
    }
)

_REFERENCE_RE = re.compile(
    r"(?:brick:(?:"
    + "|".join(_REFERENCE_PREDICATES)
    + r")|ontosage:(?:"
    + "|".join(_ONTOSAGE_REFERENCE_PREDICATES)
    + r"))\s+((?:\w+:[\w.\-]+\s*,?\s*)+)"
)
#: A subject can be written two ways in Turtle and BOTH are declarations.
#:
#: This matched prefixed names only (`bldg:Room_1.06`). Buildings in this repo also write
#: subjects as full IRIs on their own line:
#:
#:     <http://.../abacws#Amenity_StudyArea_Floor0>
#:         a ontosage:Amenity , ontosage:StudyArea ;
#:
#: With the check limited to `brick:` predicates that gap never showed. Extending it to
#: `ontosage:` relations (V10 W1-2) surfaced it immediately: 19 amenities across three
#: buildings were reported as declared nowhere while sitting declared, as full IRIs, in the
#: building's own amenity catalogue. A validator that cries wolf is one people switch off,
#: and it would have taken the real findings with it.
_DECLARATION_RE = re.compile(r"^\s*(?:(\w+:[\w.\-]+)|<([^>\s]+)>)\s", re.M)
_TERM_RE = re.compile(r"(\w+:[\w.\-]+)")


def _local_name(term: str) -> str:
    """The part after the prefix or the final separator.

    Declarations and references are compared on this, because one file may write a subject
    as `bldg:X` and another as `<http://.../X>` and they are the same node.
    """
    if "<" in term:
        term = term.strip("<>")
    return term.rsplit("#", 1)[-1].rsplit("/", 1)[-1].rsplit(":", 1)[-1]


def _declared_local_names(text: str) -> set:
    """Local names of every subject this text declares, either notation."""
    out = set()
    for prefixed, full in _DECLARATION_RE.findall(text):
        term = prefixed or full
        if term:
            out.add(_local_name(term))
    return out


def validate_dangling_references(path: Path) -> Tuple[bool, List[str]]:
    """Relations pointing at a subject no TTL in the building declares."""
    if not path.is_dir():
        return True, []
    files = [f for f in sorted(path.glob("*.ttl")) if not f.name.lower().startswith("brick")]
    if not files:
        return True, []

    declared: set = set()
    referenced: Dict[str, set] = {}
    for f in files:
        try:
            text = _strip_turtle_comments(f.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:  # pragma: no cover - unreadable file
            return False, [f"{f.name}: unreadable ({exc})"]
        declared |= _declared_local_names(text)
        for m in _REFERENCE_RE.finditer(text):
            for tok in _TERM_RE.findall(m.group(1)):
                referenced.setdefault(tok, set()).add(f.name)

    issues = []
    for term in sorted(referenced):
        if term.split(":", 1)[0] in _VOCAB_PREFIXES:
            continue
        if _local_name(term) not in declared:
            issues.append(
                f"{term} is referenced by {sorted(referenced[term])[0]} but declared in no "
                f"TTL - a reasoner will type it from the property's range, so the graph "
                f"looks complete while input/ cannot reproduce it"
            )
    return (not issues), issues


# ── potability statements ───────────────────────────────────────────────────
#: A drinkability claim is a health claim. The OCBV schema requires an issuing
#: authority because a claim with no owner is exactly the confident
#: unattributable assertion the evidence discipline exists to prevent, and a date
#: because a statement issued years ago describes a plumbing system that may since
#: have been altered. A statement missing either is not a weaker claim — it is one
#: nobody can check, and it must not reach a building unchallenged.
_POTABILITY_SUBJECT_RE = re.compile(
    r"^\s*(\S+)\s+(?:a|rdf:type)\s+[^;.]*ontosage:PotabilityStatement", re.M
)
_POTABILITY_TERMS = (
    ("ontosage:potabilityValue", "a value (potable | not_potable | unknown)"),
    ("ontosage:potabilityAuthority", "an issuing authority who stands behind it"),
    ("ontosage:potabilityIssuedOn", "the date it was issued"),
)
_POTABILITY_VALUES = ("potable", "not_potable", "unknown")


def validate_potability_statements(path: Path) -> Tuple[bool, List[str]]:
    """Every potability statement carries a value, an authority and a date."""
    if not path.is_dir():
        return True, []
    issues: List[str] = []
    for ttl in sorted(path.glob("*.ttl")):
        if ttl.name.lower().startswith("brick"):
            continue
        try:
            text = _strip_turtle_comments(ttl.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:  # pragma: no cover - unreadable file
            issues.append(f"{ttl.name}: unreadable ({exc})")
            continue
        for m in _POTABILITY_SUBJECT_RE.finditer(text):
            subject = m.group(1)
            end = text.find(" .", m.end())
            block = text[m.start() : end if end != -1 else len(text)]
            for term, what in _POTABILITY_TERMS:
                if term not in block:
                    issues.append(
                        f"{ttl.name}: {subject} is a potability statement with no {what} "
                        f"({term}) - a drinkability claim nobody can check must not ship"
                    )
            vm = re.search(r'ontosage:potabilityValue\s+"([^"]*)"', block)
            if vm and vm.group(1).strip().lower() not in _POTABILITY_VALUES:
                issues.append(
                    f"{ttl.name}: {subject} has potabilityValue "
                    f"'{vm.group(1)}' - expected one of {', '.join(_POTABILITY_VALUES)}"
                )
    return (not issues), issues


#: NOT a regex. `appliesToOutlet A , B , C ;` was matched with a repeated,
#: lazily-quantified group, which backtracks catastrophically on a 78k-line TTL:
#: the validator ran for over ten minutes on the real building and looked like a
#: hang. A linear scan to the terminator is both faster and easier to be sure of.
_OUTLET_PREDICATE = "ontosage:appliesToOutlet"


def _outlets_in(block: str) -> tuple:
    """Every outlet named by an appliesToOutlet clause in one statement block."""
    found: set = set()
    at = block.find(_OUTLET_PREDICATE)
    while at != -1:
        start = at + len(_OUTLET_PREDICATE)
        stop = block.find(";", start)
        clause = block[start : stop if stop != -1 else len(block)]
        found.update(_TERM_RE.findall(clause))
        at = block.find(_OUTLET_PREDICATE, start)
    return tuple(sorted(found))


def _potability_claims(text: str):
    """(subject, value, outlets) for every statement in `text`."""
    out = []
    for m in _POTABILITY_SUBJECT_RE.finditer(text):
        subject = m.group(1)
        end = text.find(" .", m.end())
        block = text[m.start() : end if end != -1 else len(text)]
        vm = re.search(r'ontosage:potabilityValue\s+"([^"]*)"', block)
        outlets = _outlets_in(block)
        out.append(
            (
                subject,
                (vm.group(1).strip().lower() if vm else ""),
                outlets,
            )
        )
    return out


def validate_potability_agreement(path: Path) -> Tuple[bool, List[str]]:
    """No outlet may carry two different drinkability verdicts.

    bldg1 briefly held both: five SIMULATED statements from the synthetic
    provisioner -- two of them ``not_potable``, attributed to a plausible-sounding
    "Estates Water Safety Group" that never said any such thing -- alongside the
    owner's real statement that the water has been potable since the building
    opened. Two contradictory health claims about the same taps, one of them
    invented, is the exact harm Module P was written to prevent, and nothing
    checked for it.

    THE CHECK IS NOW PURELY ABOUT CONTRADICTION (2026-09-22). It used to ALSO refuse a
    provisioner-written claim standing beside the owner's own, on the ground that one was
    simulated. Every record is now the building's own, so there is no origin to separate them by --
    and the important half is unaffected: two different drinkability verdicts about one tap is a
    contradiction whoever wrote them, and that is what this refuses.
    """
    if not path.is_dir():
        return True, []
    claims = []
    for ttl in sorted(path.glob("*.ttl")):
        if ttl.name.lower().startswith("brick"):
            continue
        try:
            text = _strip_turtle_comments(ttl.read_text(encoding="utf-8", errors="replace"))
        except OSError:  # pragma: no cover - unreadable file
            continue
        for subject, value, outlets in _potability_claims(text):
            claims.append((ttl.name, subject, value, outlets))

    issues: List[str] = []
    by_outlet: Dict[str, List[Tuple[str, str, str]]] = {}
    for fname, subject, value, outlets in claims:
        for outlet in outlets:
            by_outlet.setdefault(outlet, []).append((fname, subject, value))
    for outlet, entries in sorted(by_outlet.items()):
        values = {v for _f, _s, v in entries if v}
        if len(values) > 1:
            who = ", ".join(f"{s} ({v}, {f})" for f, s, v in entries)
            issues.append(
                f"{outlet} carries contradictory drinkability verdicts: {who} - two health "
                f"claims about the same tap, at most one of which is true"
            )
    return (not issues), issues


# ── near-duplicate identities ───────────────────────────────────────────────
#: Two IRIs that differ only in punctuation or case almost always name ONE thing
#: twice, and that is the shape which produces wrong answers: bldg1 carried
#: `CO2_Level_Sensor5.01` beside `CO2_Level_Sensor_5.01` (4 triples against 242)
#: and `oxygen_level_gas_sensor_5.01` beside `Oxygen_O2_Percentage_Gas_Sensor_5.01`,
#: so a count of that sensor class was inflated and half the identities were
#: unreachable for data. Fourteen AHU individuals for six units was the same
#: disease with a different spelling (BUG-249).
#:
#: This is deliberately NOT a house-style checker. Brick places no requirement on
#: an instance's local name -- `rdf:type` carries the class, and `AHU_F0` is a
#: better name for a human than `Air_Handling_Unit_F0`. Renaming readable
#: abbreviations to match class terms would touch thousands of IRIs, every
#: timeseries link and every floor-plan binding, and fix nothing. What is worth
#: forbidding is the same identity spelled two ways.
_IDENTITY_KEY_RE = re.compile(r"[^a-z0-9]")


def _identity_key(local: str) -> str:
    return _IDENTITY_KEY_RE.sub("", local.lower())


def validate_identity_collisions(path: Path) -> Tuple[bool, List[str]]:
    """Subjects in the BUILDING's own namespace whose names differ only by case or
    punctuation.

    Scoped to the building's namespace deliberately. A first pass compared every
    prefix and reported eight collisions per building, all of them vocabulary:
    `Geometry`/`geometry` and `Region`/`region` are a CLASS and a PROPERTY, which
    is a normal RDF convention, not one thing named twice. A check that reports
    the schema as broken is a check nobody reads.
    """
    if not path.is_dir():
        return True, []
    subjects: Dict[str, set] = {}
    for ttl in sorted(path.glob("*.ttl")):
        if ttl.name.lower().startswith("brick"):
            continue
        try:
            raw = ttl.read_text(encoding="utf-8", errors="replace")
        except OSError:  # pragma: no cover - unreadable file
            continue
        text = _strip_turtle_comments(raw)
        m = re.search(r"@prefix\s+bldg:\s*<([^>]+)>", raw)
        if not m:
            continue  # not a building-data file
        ns = m.group(1)
        names = set(re.findall(r"^\s*bldg:([\w.\-]+)\s", text, re.M))
        names |= set(re.findall(r"^\s*<" + re.escape(ns) + r"([\w.\-]+)>", text, re.M))
        for name in names:
            subjects.setdefault(_identity_key(name), set()).add(name)

    issues = []
    for _key, names in sorted(subjects.items()):
        if len(names) > 1:
            issues.append(
                f"{sorted(names)} differ only in case or punctuation - almost certainly one "
                f"thing named twice, which inflates every count of its class and leaves half "
                f"the identities unreachable for data"
            )
    return (not issues), issues


def validate_stores(path: Path) -> Tuple[bool, List[str]]:
    """Validate database_registry.yaml: each store's kind, layout, table and column names.

    An entry that could not be used was skipped with a line in the log, or read as another layout,
    and its sensors then had no readings.
    """
    from orchestrator.services.store_names import problems

    if not path.is_file():
        return True, []
    try:
        said = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        return False, [f"database_registry.yaml cannot be read: {str(exc).splitlines()[0]}"]
    stores = said.get("databases") if isinstance(said, dict) else None
    if not isinstance(stores, dict) or not stores:
        return False, ["database_registry.yaml has no databases: block"]
    issues = [
        f"database_registry.yaml: {line}"
        for key, entry in stores.items()
        for line in problems(str(key), entry)
    ]
    return not issues, issues


def validate_building_input(building_id: str, input_root: Path) -> Tuple[bool, Dict[str, Any]]:
    """Run all optional-file validators for a building directory.

    Returns (all_ok, report) where report is a dict with per-file results.
    Does NOT validate building.yaml or TTL files (handled by swap_building.py).
    """
    bldg_dir = input_root / building_id
    report: Dict[str, Any] = {"building_id": building_id, "files": {}, "all_ok": True}

    if not bldg_dir.is_dir():
        # Flat layout (canonical): a single building's files live directly under
        # input_root (input/building.yaml, input/*.ttl, input/documents/ …). Accept
        # it when input/building.yaml declares this building_id.
        flat_yaml = input_root / "building.yaml"
        if flat_yaml.is_file() and _flat_building_matches(flat_yaml, building_id):
            bldg_dir = input_root
        else:
            report["all_ok"] = False
            report["files"]["<building dir>"] = {
                "ok": False,
                "issues": [
                    f"neither input/{building_id}/ (nested) nor input/building.yaml "
                    f"(flat, for {building_id}) found — create one with at least "
                    f"building.yaml and one *.ttl topology file "
                    f"(python scripts/new_building.py {building_id} makes the folder)"
                ],
                "exists": False,
            }
            logger.warning(f"[input_validator] no input layout for building: {building_id}")
            return False, report

    checks: List[Tuple[str, Path, Any]] = [
        ("feeds.yaml", bldg_dir / "feeds.yaml", validate_feeds_yaml),
        ("recipes.yaml", bldg_dir / "recipes.yaml", validate_recipes_yaml),
        ("rules.yaml", bldg_dir / "rules.yaml", validate_rules_yaml),
        ("channels.yaml", bldg_dir / "channels.yaml", validate_channels_yaml),
        ("benchmarks.csv", bldg_dir / "benchmarks.csv", validate_benchmarks_csv),
        ("building.yaml (inert keys)", bldg_dir / "building.yaml", validate_inert_building_keys),
        ("building.yaml (units)", bldg_dir / "building.yaml", validate_units),
        ("database_registry.yaml", bldg_dir / "database_registry.yaml", validate_stores),
        ("concepts.ttl", bldg_dir / "concepts.ttl", validate_concepts_ttl),
        ("documents/", bldg_dir / "documents", validate_documents_dir),
        (
            "datasources.yaml",
            bldg_dir / "datasources.yaml",
            lambda p: validate_datasources_yaml(p, input_root=input_root),
        ),
        ("evidence_policy.yaml", bldg_dir / "evidence_policy.yaml", validate_evidence_policy_yaml),
        ("sensor typing", bldg_dir, validate_measurand_typing),
        ("entity references", bldg_dir, validate_dangling_references),
        ("potability claims", bldg_dir, validate_potability_statements),
        ("potability agreement", bldg_dir, validate_potability_agreement),
        ("identity collisions", bldg_dir, validate_identity_collisions),
    ]

    for name, path, validator in checks:
        ok, issues = validator(path)
        report["files"][name] = {"ok": ok, "issues": issues, "exists": path.exists()}
        if not ok:
            report["all_ok"] = False
            for issue in issues:
                logger.warning(f"[input_validator] {issue}")
        elif issues:
            for issue in issues:
                logger.debug(f"[input_validator] note: {issue}")

    return report["all_ok"], report


def format_validation_report(report: Dict[str, Any]) -> str:
    """Human-readable text version of a validate_building_input() report."""
    lines = [f"Validation report for building: {report['building_id']}"]
    lines.append("=" * 60)
    for fname, result in report["files"].items():
        status = "[OK]  " if result["ok"] else "[FAIL]"
        exists_note = "" if result["exists"] else " (absent - skipped)"
        lines.append(f"  {status}  {fname}{exists_note}")
        for issue in result.get("issues", []):
            lines.append(f"         -> {issue}")
    lines.append("=" * 60)
    lines.append("Overall: " + ("PASS" if report["all_ok"] else "FAIL — see issues above"))
    return "\n".join(lines)
