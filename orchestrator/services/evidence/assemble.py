# -*- coding: utf-8 -*-
"""Build the evidence record, once, for every answer (V6-T02).

**One chokepoint, not ten.** Every lane leaves what it knows on the state bus; this module
turns that into a single :class:`EvidenceRecord` at the end of the pipeline.

The alternative -- each lane building its own record -- was rejected on direct evidence from
this codebase. BUG-210 was two copies of one linking step drifting apart until identical
inputs produced different results depending which path ran. Ten copies of the evidence
assembler would reproduce that failure ten times, and each drift would be invisible because
every lane would still be producing *a* record.

Two properties this module guarantees:

* **A lane that emits nothing yields NOT_ASSESSABLE**, with a reason saying so. Silence is
  never read as success, which is what makes the chokepoint safe to add to lanes that do not
  know about it yet.
* **Assembly can never break an answer.** The caller wraps it, and every field degrades to a
  neutral value. An evidence record is there to describe the answer, and a describer that can
  take down the thing it describes is worse than none.
"""

from __future__ import annotations

import re as _re
from datetime import datetime, timezone
from typing import Any, Collection, Dict, List, Optional, Sequence, Tuple

from shared.models import (
    AnswerStatus,
    EvidenceRecord,
    EvidenceSource,
    OmissionReason,
    OmittedCriterion,
    Operation,
    SpatialAdequacy,
)
from shared.utils import get_logger

logger = get_logger(__name__)

#: Which lane produced the answer -> what KIND of act that was, and therefore what kind of
#: claim it can support. Ordered most-derived first: when several lanes ran, the answer is
#: shaped by the last one to touch it, and a forecast built on an aggregate is a forecast.
#:
#: **THE KEYS HERE ARE THE KEYS THE LANES ACTUALLY WRITE**, verified against the pipeline and
#: pinned by ``tests/test_evidence_chokepoint.py::test_every_lane_key_is_actually_written``.
#: The first version of this table was copied from CLAUDE.md's reserved-key list, which names
#: `sparql_results` and `sql_data` -- strings that appear nowhere in the pipeline. The lanes
#: write `sparql_result` and `sql_result` (singular), so the two most important data lanes
#: could never be inferred: every sensor-reading and metadata answer fell through to
#: NOT_ASSESSABLE, "no lane produced evidence for this answer".
#:
#: That failure is exactly the one this module's docstring says it exists to prevent. BUG-210
#: was two copies of one step drifting; T02 shipped a second copy of the lane list which had
#: already drifted from the one in ``_response_node``. Documentation is not a source of truth
#: about code, and a table of key names has to be checked against the code that writes them.
#: Intents whose ACT is a comparison, regardless of which lane computed the numbers.
#: `compare` is the canonical name and `comparison` its declared alias in
#: intent_definitions.yaml; both are listed so an alias arriving on the bus is not silently
#: mislabelled. Intent names, not building terms -- this holds for every building.
_COMPARISON_INTENTS = frozenset({"compare", "comparison"})

_LANE_SEMANTICS: Sequence[tuple] = (
    ("forecast_result", Operation.FORECAST, AnswerStatus.PREDICTED),
    ("deliberate_result", Operation.RECOMMENDATION, AnswerStatus.RECOMMENDED),
    ("diagnosis_result", Operation.DIAGNOSIS, AnswerStatus.INFERRED),
    ("analytics_result", Operation.CALCULATION, AnswerStatus.CALCULATED),
    # Authoritative records: a booking or a compliance date is looked up, not measured.
    # Calling it OBSERVED would blur a register entry into a sensor reading, and the
    # catalogues are explicit that the two must never be blurred.
    # A filed report (TODO-229). INFERRED, not OBSERVED, and the choice is not new
    # here: evidence/precedence.py already grades a human_report as "inference --
    # a person's account is evidence, not a measurement". The danger this closes is
    # a downstream reader treating "the tap in 5.16 is dripping" as something the
    # building observed. Nobody measured the tap; somebody said so, and the record
    # has to keep those apart. The ACT is an authoritative one on the system's own
    # register, which is why the operation matches register_result.
    ("report_intake_result", Operation.AUTHORITATIVE_LOOKUP, AnswerStatus.INFERRED),
    ("events_result", Operation.AUTHORITATIVE_LOOKUP, AnswerStatus.OBSERVED),
    ("register_result", Operation.AUTHORITATIVE_LOOKUP, AnswerStatus.OBSERVED),
    ("capability_result", Operation.AUTHORITATIVE_LOOKUP, AnswerStatus.OBSERVED),
    ("document_result", Operation.AUTHORITATIVE_LOOKUP, AnswerStatus.OBSERVED),
    # E2 (2026-10-04): the cross-source conflict scanner reads the SAME two stores as
    # document_result (documents/*.md and authored TTL) and is classified identically --
    # it reports what those sources state, never a measurement.
    ("fact_conflict_result", Operation.AUTHORITATIVE_LOOKUP, AnswerStatus.OBSERVED),
    # Geometry IS measured -- from the surveyed floor plan rather than from a sensor.
    # spatial_result must be tried BEFORE floor_plan_result: the spatial lane also renders
    # through the floor-plan channel for display, so testing floor_plan first would label
    # every geometry computation as a floor-plan lookup.
    ("spatial_result", Operation.OBSERVATION, AnswerStatus.OBSERVED),
    ("floor_plan_result", Operation.OBSERVATION, AnswerStatus.OBSERVED),
    # D17 (2026-10-04): a store-side GROUP BY is arithmetic the STORE did, not a sensor
    # reading -- the same reasoning CALCULATION already applies to analytics_result.
    # Absent from this table entirely, aggregate_result fell through to sql_result below
    # it and every aggregate answer was stamped OBSERVATION/OBSERVED. Must precede
    # sql_result: the two keys are set TOGETHER on the same turn (2D-10,
    # _orchestrator.py's sql node), and the table is read in order.
    ("aggregate_result", Operation.CALCULATION, AnswerStatus.CALCULATED),
    ("sql_result", Operation.OBSERVATION, AnswerStatus.OBSERVED),
    ("sparql_result", Operation.AUTHORITATIVE_LOOKUP, AnswerStatus.OBSERVED),
)

#: The ten lanes T02 must cover, as named in its objective. Kept beside the table so a lane
#: added to one and forgotten in the other is a test failure rather than a silent gap.
T02_LANES: Sequence[str] = (
    "sparql_result",
    "sql_result",
    "analytics_result",
    "forecast_result",
    "deliberate_result",
    "events_result",
    "register_result",
    "capability_result",
    "spatial_result",
    "floor_plan_result",
)

#: Lanes whose whole purpose is to decline. Reaching one is a correct outcome, not a failure.
_REFUSAL_LANES = ("privacy_refusal_result", "control_result")


#: Lanes whose evidence IS rows. For these, an empty result set means the lane ran and found
#: nothing — which is a different claim from the lane not having run, and a very different
#: claim from the lane having observed something.
#:
#: The prose lanes are deliberately absent. A capability or document answer's evidence is the
#: passage itself, so "no rows" says nothing about whether it found anything.
_ROW_BEARING_LANES = frozenset(
    {"sql_result", "sparql_result", "analytics_result", "events_result", "register_result"}
)


def lane_produced_evidence(key: str, value: Any) -> bool:
    """Did this lane actually produce evidence, or did it merely run? (BUG-386)

    A lane result is a dict, and a dict with zero rows in it is still truthy — so a lane that
    ran, found nothing, and had a refusal composed around it was indistinguishable from one
    that observed something. Measured across the V7 gate candidates: Q393, Q424, Q404, AO-035
    and Q041 all carry ``answer_status=observed`` while their text refuses outright. Q040 says
    it plainly — *"I found 1 sensor in the ontology, but none of their identifiers appear in
    the store they are registered to"* — and the record still called that an OBSERVATION.

    Judged STRUCTURALLY, from ``success`` and the row count the lane already reports. Reading
    the prose to decide whether it was a refusal is what the regression gate does, and that
    approach moved its own blocking count from 3 to 22 over one unchanged capture without the
    system changing at all. The lanes already declare this; nothing needs to guess.
    """
    if not isinstance(value, dict):
        return bool(value)
    if value.get("success") is False:
        return False
    if key in _ROW_BEARING_LANES:
        res = value.get("results")
        if isinstance(res, dict):
            data = res.get("data")
            if isinstance(data, (list, tuple)) and not data:
                return False
        elif isinstance(res, (list, tuple)) and not res:
            return False
    return True


def infer_lane(results: Dict[str, Any]) -> Optional[str]:
    """Which lane shaped this answer — the first that actually produced evidence.

    Skipping the empty ones matters twice over. It stops an empty lane from stamping its
    status on the record, and it stops an empty EARLIER lane from masking a later one that
    did find something: the table is ordered, so an empty ``analytics_result`` used to claim
    an answer that the ``sql_result`` below it had actually produced.
    """
    for key, _op, _st in _LANE_SEMANTICS:
        if lane_produced_evidence(key, results.get(key)):
            return key
    return None


def _human_report_source(results: Dict[str, Any]) -> Optional[EvidenceSource]:
    """The filed report as a source, marked as a person's account (TODO-229).

    ``EvidenceSource.kind`` has documented 'human_report' since the model was
    written and nothing ever emitted one. Without it a report turn produced a
    record with no sources at all, which reads as "nothing backed this answer" —
    when in fact something did, just not an instrument.

    ``simulated=False`` is asserted deliberately: a person really did file this.
    Everywhere else in this module a missing provenance degrades to None, because
    None and False are different claims; here the claim is known.
    """
    r = results.get("report_intake_result") or {}
    if not r:
        return None
    return EvidenceSource(
        source_id=str(r.get("report_id") or "user_report"),
        kind="human_report",
        store="postgres:user_reports",
        simulated=False,
        observed_at=None,  # a person's account carries no instrument timestamp
        calibration_state="unknown",
    )


def _sources_from(results: Dict[str, Any]) -> List[EvidenceSource]:
    """Lift whatever provenance the lanes already record.

    Deliberately forgiving: provenance shapes differ between lanes and a missing field must
    degrade to `simulated=None` (undeclared) rather than to False. None and False are NOT
    the same claim -- False asserts the data is real, None says nobody said.
    """
    from orchestrator.services.provenance import label_for_string_entry, readable_source_label

    out: List[EvidenceSource] = []
    for tag in results.get("_prov_stores") or []:
        try:
            if isinstance(tag, dict):
                _sid = str(tag.get("source_id") or tag.get("store") or "unknown")
                out.append(
                    EvidenceSource(
                        source_id=_sid,
                        # D15 (QA-trial plan, 2026-10-02): a renderer that prints source_id
                        # verbatim would show a raw record IRI or a timeseries UUID to every
                        # reader (BUG-1407's shape at the evidence layer). A lane that knows
                        # a reader-facing name says so; otherwise one is derived from the id.
                        label=str(tag.get("label") or readable_source_label(_sid)),
                        kind=str(tag.get("kind") or "sensor"),
                        store=str(tag.get("store") or ""),
                        simulated=tag.get("synthetic", tag.get("simulated")),
                        # V7-T10/T11/T17. Carried when the lane recorded them — a record
                        # register knows its owner, its version and when it takes effect;
                        # a sensor reading knows none of the three, and an empty string
                        # says so rather than inventing one.
                        owner=str(tag.get("owner") or ""),
                        authority=str(tag.get("authority") or ""),
                        record_version=str(tag.get("record_version") or ""),
                        effective_at=tag.get("effective_at"),
                    )
                )
            elif isinstance(tag, str):
                out.append(
                    EvidenceSource(
                        source_id=tag,
                        label=label_for_string_entry(tag),
                        kind=_kind_for_store_key(tag),
                        store=tag,
                    )
                )
        except Exception:  # one malformed tag must not cost the whole record
            continue

    # D8 (QA-trial plan, 2026-10-02): the deliberation lane never calls `_prov.record` --
    # its evidence is the dossier, not a store key list -- so its answers were the single
    # largest group of records carrying ZERO sources (32 of 70 non-declined zero-source
    # records measured live). `evidence_dossier.evidence` already carries exactly the
    # fields a source needs: `sensor_uuid`, `stored_at` and `latest` (the observed-at
    # timestamp gap 7 names as separately missing on 150 of 200 records). This is an
    # extension of an EXISTING dossier reader (`:omitted_criteria` already reads
    # `coverage_excluded` from the same object), not a new one.
    _dossier_rows = (results.get("evidence_dossier") or {}).get("evidence") or []
    for _row in _dossier_rows:
        if not isinstance(_row, dict):
            continue
        _uuid = str(_row.get("sensor_uuid") or "")
        if not _uuid or any(s.source_id == _uuid for s in out):
            continue
        try:
            out.append(
                EvidenceSource(
                    source_id=_uuid,
                    label=readable_source_label(_uuid),
                    kind="sensor",
                    store=str(_row.get("stored_at") or ""),
                    simulated=_row.get("simulated"),
                    observed_at=_as_datetime(_row.get("latest")) if _row.get("latest") else None,
                )
            )
        except Exception:
            continue

    for uuid in contributing_uuids(results)[:25]:
        if not any(s.source_id == uuid for s in out):
            out.append(
                EvidenceSource(source_id=uuid, label=readable_source_label(uuid), kind="sensor")
            )

    # BUG-1693: a floor-plan or geometry answer recorded NO source, so its panel said only
    # "observed -- read from an instrument" for a picture of a floor. The plan is the source.
    if not out:
        for _key in ("spatial_result", "floor_plan_result"):
            _lane = results.get(_key)
            # floor_plan_result is the rendered MARKDOWN (a string); spatial_result is a dict.
            if (isinstance(_lane, dict) and _lane and not _lane.get("error")) or (
                isinstance(_lane, str) and _lane.strip()
            ):
                out.append(
                    EvidenceSource(source_id="floor_plan", label="Floor plan", kind="floor_plan")
                )
                break
    return out


def _kind_for_store_key(key: str) -> str:
    """What kind of source a STRING provenance key names (BUG-1693).

    Every string key used to become kind "sensor", so the evidence panel listed "Building
    model · sensor" and "Analytics Engine · sensor" under every answer, and a capability
    answer read from the graph was said to be led by a measurement. The built-in system keys
    say what they are; anything else is a time-series store (`store:<table>`, a database key),
    which is what "sensor" was right about.
    """
    from orchestrator.services.provenance import _CAPABILITY_PROVENANCE_ALIASES

    k = _CAPABILITY_PROVENANCE_ALIASES.get(key, key)
    if k == "ontology":
        return "building_model"
    if k == "analytics":
        return "computation"
    if k in ("documents", "capability_kb"):
        return "document"
    return "sensor"


def contributing_uuids(results: Dict[str, Any]) -> List[str]:
    """The timeseries ids behind this answer.

    NOT from ``results["uuids"]``. CLAUDE.md and agent-patterns.md both list that as a reserved
    key "set by the sparql node" and **nothing writes it** — the SQL node keeps `uuids` as a
    local and puts `sensor_metadata` on the bus instead, keyed by uuid. Reading the documented
    name returned an empty list on every answer, so no per-sensor source was ever created and
    every per-source field had nothing to attach to.

    `uuids` is still honoured first in case a lane ever starts writing it, so this does not
    become a second place that has to be kept in step.
    """
    out: List[str] = []
    seen = set()
    for key in ("uuids",):
        for u in results.get(key) or []:
            if isinstance(u, str) and u not in seen:
                seen.add(u)
                out.append(u)
    meta = results.get("sensor_metadata")
    if isinstance(meta, dict):
        for u in meta:
            if isinstance(u, str) and u not in seen:
                seen.add(u)
                out.append(u)
    # D12 (2026-10-06): the deliberation lane binds real timeseries uuids in its dossier
    # (`DossierEvidenceRow.sensor_uuid`) and never writes `sensor_metadata`, so every
    # deliberate turn read as having no contributing points. The spatial grader's guard
    # skipped those turns on exactly that conjunct. Read the same dossier object
    # `_sources_from` already reads; this is one more reader of it, not a second store.
    dossier = results.get("evidence_dossier")
    rows = dossier.get("evidence") if isinstance(dossier, dict) else None
    for row in rows or []:
        if isinstance(row, dict):
            u = row.get("sensor_uuid")
            if isinstance(u, str) and u and u not in seen:
                seen.add(u)
                out.append(u)
    return out


#: Column names that hold an observation time. Matched on the NAME first because a row can
#: carry several parseable values and only one of them is when the reading was taken.
_TIME_COL_RE = _re.compile(r"(?:^|_)(?:time|date|datetime|timestamp|ts|observed|recorded)", _re.I)

#: How far ahead of "now" a timestamp may sit and still be believed. Clocks drift between the
#: database server and this process; anything beyond this is a schedule, not an observation.
_CLOCK_SKEW_S = 300


def _as_datetime(value: Any) -> Optional[datetime]:
    """Parse one cell into an aware datetime, or None. Never raises."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and 8 <= len(value) <= 40:
        text = value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is not None:
        return dt
    # Naive: a time a HUMAN or the ontology expressed belongs to the building, so the
    # building's timezone is the one that makes it comparable. "Between 9 and 5" means 9 and
    # 5 there. Stored READINGS are a different case and use _as_observation_time below.
    try:
        from zoneinfo import ZoneInfo

        from shared.config import settings

        return dt.replace(tzinfo=ZoneInfo(settings.BUILDING_TIMEZONE))
    except Exception:
        return dt.replace(tzinfo=timezone.utc)


def _as_observation_time(value: Any) -> Optional[datetime]:
    """Parse a timestamp that came out of a DATA ROW. Naive means UTC.

    OntoSage stores time-series as naive UTC, and BUG-403 pinned every MySQL session to
    ``+00:00`` so the writers finally honour that. Reading those same rows as
    building-local would re-introduce the offset from the other end: measured live on
    bldg1 immediately after that fix, a co2 reading taken 3 minutes earlier came back as
    ``2026-09-03T11:49:35+01:00`` — an hour of false staleness against a 5-minute policy,
    which downgraded a genuinely current answer to INFERRED.

    Two wrongs had been cancelling. The publisher stamped rows in BST and this read them
    as BST, so the error was invisible until one half was corrected. Fixing a clock in one
    place and not the other is worse than leaving both wrong, and that is exactly what
    happened here for the length of one live probe.

    A human's "9am" is still building-local; only stored readings are UTC. That is why this
    is a separate function rather than a change of default.
    """
    dt = _as_datetime(value)
    if dt is None:
        return None
    if isinstance(value, datetime) and value.tzinfo is not None:
        return dt
    if isinstance(value, str) and ("+" in value[10:] or value.strip().endswith("Z")):
        return dt
    return dt.replace(tzinfo=timezone.utc)


def _gap_sentence(longest: Tuple[float, str, Any], meta: Dict[str, Any]) -> str:
    """The longest measured silence, in words a reader can check (BUG-1444).

    Names the stream by its label when the lane supplied one and never by its UUID; states the
    window the silence sits in and the threshold it exceeded, so the claim can be re-derived.
    """
    from orchestrator.services.evidence.completeness import GAP_TOLERANCE

    minutes, _uid, gap = longest
    label = str((meta or {}).get("label") or "one stream").strip()
    span = f"{minutes / 60:.0f} hours" if minutes >= 120 else f"{minutes:.0f} minutes"
    return (
        f"the longest silence in {label}'s readings is {span}, from "
        f"{gap.start:%Y-%m-%d %H:%M} to {gap.end:%Y-%m-%d %H:%M}, longer than "
        f"{GAP_TOLERANCE:.0f} intervals at its declared cadence"
    )


def _rows_of(payload: Any) -> List[Dict[str, Any]]:
    """The row list, whichever shape a lane used to hand it up."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []
    for path in (("results", "data"), ("data",), ("rows",)):
        cur: Any = payload
        for key in path:
            cur = cur.get(key) if isinstance(cur, dict) else None
        if isinstance(cur, list):
            return [r for r in cur if isinstance(r, dict)]
    return []


#: A uuid-shaped column NAME. In the wide table each sensor is its own column, so this is how
#: a row is attributed to the sensor it observed. Alphanumeric rather than strict hex, because
#: the synthetic ontology ids (``00000000-ac01-...``) are uuid-shaped without being hex uuids.
_UUID_SHAPE_RE = _re.compile(
    r"^[0-9A-Za-z]{8}-[0-9A-Za-z]{4}-[0-9A-Za-z]{4}-[0-9A-Za-z]{4}-[0-9A-Za-z]{12}$"
)


def _columns_of_sensors(row: Dict[str, Any], known: Collection[str]) -> List[str]:
    """The columns of a wide row that are sensors with a value in it.

    ``known`` are the sensors this answer read. A building whose table has a column ``AHU1_SAT``
    has no uuid-shaped name to go by, and its answers were recorded as resting on no sensor.
    """
    return [
        str(k)
        for k, v in row.items()
        if v is not None and (str(k) in known or _UUID_SHAPE_RE.match(str(k)))
    ]


def _observations_by_source(results: Dict[str, Any], now: datetime) -> Dict[str, datetime]:
    """``{sensor id: when it was last observed}``, from the rows the data lanes returned.

    PER SENSOR, never pooled. Maxing over the whole result set let a live sensor certify a
    dead one: a CO2 answer resting on a two-day-old narrow row was recorded as forty seconds
    old because a wide-table row for an unrelated sensor shared the result set.

    Both table shapes are attributable, so nothing has to be guessed:

    * **narrow** ``(uuid, datetime, value)`` -- the row names its own sensor;
    * **wide** -- the uuid IS the column name, so every non-null uuid-shaped column is an
      observation of that sensor at the row's timestamp. A null column is not: counting it
      would date a silent sensor to whenever any sensor last reported.

    Only observing lanes are read. A booking's start time is a time, and treating it as an
    observation would make an answer about the future look like a fresh measurement.
    """
    out: Dict[str, datetime] = {}
    known = set(contributing_uuids(results))
    for lane in ("sql_result", "analytics_result"):
        for row in _rows_of(results.get(lane)):
            stamp: Optional[datetime] = None
            for key, value in row.items():
                if _TIME_COL_RE.search(str(key)):
                    dt = _as_observation_time(value)
                    # Beyond a small clock-skew allowance it is a schedule, not a reading.
                    if dt is not None and (dt - now).total_seconds() <= _CLOCK_SKEW_S:
                        if stamp is None or dt > stamp:
                            stamp = dt
            if stamp is None:
                continue

            named = _columns_of_sensors(row, known)
            if not named:
                # Narrow shape: the row says which sensor it belongs to.
                uid = row.get("uuid") or row.get("sensor_uuid") or row.get("id")
                if uid is not None:
                    named = [str(uid)]
            if not named:
                # A row with a timestamp, some value and no way to attribute it. Recorded
                # under a sentinel so the evidence is not silently dropped, but kept
                # distinguishable from a named sensor.
                if not any(
                    v is not None for k, v in row.items() if not _TIME_COL_RE.search(str(k))
                ):
                    continue  # timestamp only -- not an observation of anything
                named = ["(unattributed)"]

            for uid in named:
                if uid not in out or stamp > out[uid]:
                    out[uid] = stamp
    return out


#: Gates that exist but have no input to judge. Recorded by name rather than run, because a
#: gate fed a field nothing populates returns the same failure for every answer in the system
#: -- which reads as caution and is actually noise. The value is the field each one waits on.
#: Empty: every gate now has an input. Kept as the mechanism, not deleted -- a gate added
#: later without its input must be recorded here rather than left silently absent, which is
#: how T13/T16/T17 came to be marked done while nothing invoked them (BUG-237).
_GATES_AWAITING_INPUT: Dict[str, str] = {}


def _modality_of(results: Dict[str, Any]) -> str:
    """Which modality this answer is about, from the BUILDING'S OWN modality config.

    Resolved by intersecting the Brick classes the question's concepts mapped to with the
    classes each configured modality declares, so a building that defines its own modalities
    in ``input/<id>/saturation_modalities.yaml`` is honoured and no modality name is hardcoded
    here. Returns "" when it cannot be established, and the policy's default age limit applies.
    """
    classes = set()
    for c in results.get("concepts") or []:
        raw = c.get("brick_classes", []) if isinstance(c, dict) else getattr(c, "brick_classes", [])
        for bc in raw or []:
            # Three notations reach here for the same class. The HBCO mapping stores full
            # IRIs, the resolver hands them on as CURIEs (`brick:CO2_Level_Sensor`), and the
            # modality config declares bare local names. Stripping only # and / left the
            # CURIE intact, so nothing matched and every modality fell back to the DEFAULT
            # age limit — CO2 was being judged at 15 minutes instead of its configured 5.
            local = str(bc).rsplit("#", 1)[-1].rsplit("/", 1)[-1]
            classes.add(local.rsplit(":", 1)[-1])
    if not classes:
        return ""
    try:
        from orchestrator.services.deliberation.coverage_audit import load_modalities

        for spec in load_modalities(None):
            if set(spec.brick_classes) & classes:
                return spec.name
    except Exception as exc:  # config is optional; the default limit still applies
        logger.debug(f"[evidence] modality config unavailable: {exc}")
    return ""


def _is_current_status_question(results: Dict[str, Any], rec: EvidenceRecord) -> bool:
    """Does this answer claim something about NOW?

    Only present-tense questions can be stale. "What was the CO2 last March?" is not stale for
    March having been a while ago, and gating it would be nonsense.

    Decided from the time range the dialogue lane already extracted rather than from a phrase
    list: an explicit past window IS the question saying it is historical, and it is the same
    signal the SQL lane used to fetch the rows. A question with no window that OBSERVED
    something is asking about the present -- that is what "what's the CO2 in the theatre"
    means with nothing else said.
    """
    if rec.operation is not Operation.OBSERVATION:
        return False
    tr = results.get("time_range")
    if isinstance(tr, dict) and (tr.get("start") or tr.get("end")):
        return False
    # An observation with NO MEASURAND is geometry, not a reading. "How do I get to the
    # seminar room" and "which corridors are wide enough" are answered from the floor plan;
    # a corridor's width does not go stale, and flagging it produced "no  observation is
    # available for this space" — a verdict with an empty modality, which is the tell. Six of
    # the first 41 freshness advisories were this, and enforcing them would have refused
    # wayfinding answers for being insufficiently fresh.
    if not _modality_of(results):
        return False
    return True


def _latest_values_by_uuid(results: Dict[str, Any]) -> Dict[str, float]:
    """Each contributing sensor's most recent numeric value, from the rows on the bus.

    Same attribution rules as _observations_by_source: a narrow row names its sensor in a
    `uuid` column; in a wide row the uuid IS the column name; a null cell is not a reading.
    """
    latest: Dict[str, tuple] = {}  # uuid -> (stamp, value)
    known = set(contributing_uuids(results))
    for lane in ("sql_result", "analytics_result"):
        for row in _rows_of(results.get(lane)):
            stamp = None
            for key, value in row.items():
                if _TIME_COL_RE.search(str(key)):
                    dt = _as_observation_time(value)
                    if dt is not None and (stamp is None or dt > stamp):
                        stamp = dt
            if stamp is None:
                continue
            wide = [(k, row[k]) for k in _columns_of_sensors(row, known)]
            if wide:
                pairs = wide
            else:
                uid = row.get("uuid") or row.get("sensor_uuid")
                val = row.get("value", row.get("reading"))
                pairs = [(str(uid), val)] if uid is not None and val is not None else []
            for uid, val in pairs:
                try:
                    num = float(val)
                except (TypeError, ValueError):
                    continue
                if uid not in latest or stamp > latest[uid][0]:
                    latest[uid] = (stamp, num)
    return {u: v for u, (_t, v) in latest.items()}


def _conflict_verdicts(results: Dict[str, Any], rec: EvidenceRecord) -> List[Any]:
    """Scenario 4 (V6-T18): when comparable sensors disagree, say so — never average it away.

    Grouped by the modality KIND the sparql lane already inferred per sensor, because that is
    the only comparability assertion available on the bus; the tolerance per modality comes
    from policy, where D-4 put every threshold. A set with no declared tolerance is left
    UNJUDGED, and unjudged is not agreement — ConflictReport.judged exists for that reason.
    """
    verdicts: List[Any] = []
    try:
        meta = results.get("sensor_metadata")
        if not isinstance(meta, dict) or len(meta) < 2:
            return verdicts
        values = _latest_values_by_uuid(results)
        if len(values) < 2:
            return verdicts

        from orchestrator.services.evidence.conflict import Reading, detect
        from orchestrator.services.evidence.gates import GateVerdict
        from orchestrator.services.evidence.policy import load_policy

        policy = load_policy()
        # Group by (modality, SPACE THE EVIDENCE IS ABOUT) — never by modality alone. The
        # first version grouped 90 different rooms' thermometers as one comparison and
        # reported the building's normal spatial variation as a 9.53-degree "conflict".
        # Scenario 4 is about sensors measuring the SAME thing; the only assertion of
        # same-thing-ness on the bus is the spatial grades' evidence_space, so sensors
        # without one are NOT judged. Silence over a fabricated disagreement.
        grades = results.get("_spatial_grades") or {}
        by_group: Dict[tuple, List[Reading]] = {}
        for uid, val in values.items():
            m = meta.get(uid) or {}
            kind = str(m.get("kind") or "").lower()
            space_of = str((grades.get(uid) or {}).get("evidence_space") or "")
            if not kind or not space_of:
                continue
            by_group.setdefault((kind, space_of), []).append(
                Reading(
                    sensor_id=uid,
                    value=val,
                    label=str(m.get("label") or ""),
                    unit=str(m.get("unit") or ""),
                )
            )
        for (kind, space_of), readings in by_group.items():
            if len(readings) < 2:
                continue
            report = detect(space_of, kind, readings, policy.agreement_tolerance(kind))
            if not report.judged:
                continue  # nothing to compare against — silence, not a clean bill
            if report.conflicting:
                # The extremes and the count, not all N readings: a ninety-line conflict
                # entry buries the two numbers that matter.
                lo = min(report.readings, key=lambda r: r.value)
                hi = max(report.readings, key=lambda r: r.value)
                rec.conflicts.append(
                    f"The {len(report.readings)} {kind} sensors covering "
                    f"{space_of.rsplit('#', 1)[-1]} disagree by {report.spread:g} "
                    f"(tolerance {report.tolerance:g}): {lo.describe()} while "
                    f"{hi.describe()}. Both are reported because averaging them would "
                    "produce a figure neither sensor measured."
                )
                verdicts.append(
                    GateVerdict(
                        "conflict",
                        False,
                        policy.gate_mode("conflict"),
                        report.reason,
                        remedy=(
                            "Both values are reported; averaging them would produce a figure "
                            "neither sensor measured. Check the drifting sensor."
                        ),
                        downgrade_to=AnswerStatus.INFERRED,
                        threshold=f"{report.tolerance:g}",
                    )
                )
    except Exception as exc:
        logger.debug(f"[evidence] conflict check skipped: {exc}")
    return verdicts


def _causal_verdict(results: Dict[str, Any], rec: EvidenceRecord) -> List[Any]:
    """Scenario 5 (V6-T33): a diagnosis phrased causally must have the support for it.

    Runs only on the diagnosis lane — its OUTPUT is the causal claim. Support is graded from
    what the record itself shows: two or more contributing series is correlation, and nothing
    on this bus asserts a mechanism, so MECHANISTIC is never claimed here. The caller-decides
    rule is causal_guard's own: inferring support from the prose would be the mistake the
    guard exists to catch.
    """
    verdicts: List[Any] = []
    try:
        diag = results.get("diagnosis_result")
        if not diag:
            return verdicts
        text = ""
        if isinstance(diag, dict):
            text = str(diag.get("response") or diag.get("answer") or diag.get("explanation") or "")
        elif isinstance(diag, str):
            text = diag
        if not text.strip():
            return verdicts

        from orchestrator.services.evidence.causal_guard import causal_gate, support_from_evidence
        from orchestrator.services.evidence.policy import load_policy

        n_series = sum(1 for s in rec.sources if s.kind == "sensor") or len(
            results.get("sensor_metadata") or {}
        )
        support = support_from_evidence(series_compared=n_series)
        if hasattr(rec, "causal_support"):
            rec.causal_support = support
        verdicts.append(causal_gate(load_policy(), text, support))
    except Exception as exc:
        logger.debug(f"[evidence] causal guard skipped: {exc}")
    return verdicts


def _omissions_from_dossier(results: Dict[str, Any], rec: EvidenceRecord) -> None:
    """V6-T39: what a ranking left out becomes part of the record, not lane-private data.

    The deliberate lane already tracks every space it excluded and why; those entries died
    inside the dossier. Reason mapping is textual because the ledger stores prose — and the
    mapping is deliberately conservative: anything unrecognised is INADEQUATE_COVERAGE, the
    weakest claim, rather than a guessed stronger one.
    """
    try:
        dossier = results.get("evidence_dossier")
        if not isinstance(dossier, dict):
            return
        excluded = dossier.get("coverage_excluded") or []
        if not excluded:
            return
        from shared.models import OmissionReason, OmittedCriterion

        for e in excluded[:12]:
            if not isinstance(e, dict):
                continue
            space = str(e.get("space") or "").strip()
            reason_text = str(e.get("reason") or "").lower()
            if not space:
                continue
            if "restrict" in reason_text or "permission" in reason_text:
                reason = OmissionReason.RESTRICTED
            elif "stale" in reason_text or "old" in reason_text:
                reason = OmissionReason.STALE
            elif (
                "no data" in reason_text or "no reading" in reason_text or "missing" in reason_text
            ):
                reason = OmissionReason.MISSING
            else:
                reason = OmissionReason.INADEQUATE_COVERAGE
            rec.omitted_criteria.append(
                OmittedCriterion(criterion=space, reason=reason, detail=str(e.get("reason") or ""))
            )
    except Exception as exc:
        logger.debug(f"[evidence] dossier omissions skipped: {exc}")


def _trend_integrity_verdict(results: Dict[str, Any], rec: EvidenceRecord) -> List[Any]:
    """V6-T42/T07: a forecast or trend consults configuration history before claiming one.

    Every building currently declares ZERO effective-dated periods, so assess_trend returns
    REPORTABLE — by design, and its docstring argues why (unknown history must not make every
    trend unreportable; the gap belongs to the observability matrix). The value of wiring it
    NOW is that the day T65 authors periods, segmented and not-comparable verdicts start
    appearing with no further code change.
    """
    verdicts: List[Any] = []
    try:
        if not (results.get("forecast_result") or results.get("trend_result")):
            return verdicts
        from orchestrator.services.evidence.gates import GateVerdict
        from orchestrator.services.evidence.history import ConfigurationPeriod  # noqa: F401
        from orchestrator.services.evidence.policy import load_policy
        from orchestrator.services.evidence.trend_integrity import TrendVerdict, assess_trend

        tr = results.get("time_range") or {}
        start = _as_datetime(tr.get("start")) if isinstance(tr, dict) else None
        end = _as_datetime(tr.get("end")) if isinstance(tr, dict) else None
        if start is None or end is None:
            return verdicts
        periods = _configuration_periods(results)
        outcome = assess_trend(periods, start, end)
        if outcome.verdict is not TrendVerdict.REPORTABLE:
            verdicts.append(
                GateVerdict(
                    "trend_integrity",
                    False,
                    load_policy().gate_mode("trend_integrity"),
                    outcome.caveat or "a configuration change falls inside this window",
                    remedy="Compare segments either side of the change instead of one trend.",
                    downgrade_to=AnswerStatus.INFERRED,
                )
            )
    except Exception as exc:
        logger.debug(f"[evidence] trend integrity skipped: {exc}")
    return verdicts


def _configuration_periods(results: Dict[str, Any]):
    """Effective-dated location periods for the contributing sensors.

    Reads what a lane already fetched (`_config_periods` on the bus, when the sparql lane
    starts supplying it). Zero instances exist in any graph today, so this returns [] — the
    honest input for assess_trend, which treats it as no-known-changes rather than an error.
    """
    out = []
    try:
        from orchestrator.services.evidence.history import ConfigurationPeriod

        for entry in results.get("_config_periods") or []:
            if not isinstance(entry, dict):
                continue
            frm = _as_datetime(entry.get("effective_from"))
            if frm is None:
                continue
            out.append(
                ConfigurationPeriod(
                    subject=str(entry.get("subject") or ""),
                    location=str(entry.get("location") or "") or None,
                    effective_from=frm,
                    effective_to=_as_datetime(entry.get("effective_to")),
                    change=str(entry.get("change") or ""),
                )
            )
    except Exception as exc:
        logger.debug(f"[evidence] configuration periods unavailable: {exc}")
    return out


def _precedence_verdicts(results: Dict[str, Any], rec: EvidenceRecord) -> List[Any]:
    """V6-T21: a measurement never overrides a system of record, and disagreement is stated.

    Runs whenever at least one source contributed — the winning tier is recorded on the
    answer so a reader can see WHAT KIND of thing answered them (W4-02), which is half of
    R-7 and is answered even when only one tier led. The other half, a lower-tier
    disagreement narrated rather than dropped, still needs two tiers to disagree about
    anything, and `resolve()` reports that on its own.
    """
    verdicts: List[Any] = []
    try:
        from orchestrator.services.evidence.gates import GateVerdict
        from orchestrator.services.evidence.policy import load_policy
        from orchestrator.services.evidence.precedence import claims_from_sources, resolve

        # D6 (QA-trial plan, 2026-10-02): this USED to return before `rec.source_tier` was
        # ever set, whenever fewer than two sources or fewer than two tiers contributed —
        # which measured live was 327 of 400 stored records (81.8%), so the field that
        # answers "what kind of thing answered you" (W4-02) was empty on almost every turn.
        # `resolve()` already degrades correctly with one claim (`winning_tier` set, no
        # disagreement, reason "only X evidence contributed"), so there is nothing here that
        # needed two sources in the first place — only the CONFLICT reporting below does.
        if not rec.sources:
            return verdicts
        policy = load_policy()
        claims = claims_from_sources(
            rec.sources, _latest_values_by_uuid(results), policy.source_tiers()
        )
        if not claims:
            return verdicts

        modality = _modality_of(results)
        verdict = resolve(claims, policy.agreement_tolerance(modality))
        rec.source_tier = verdict.winning_tier
        if verdict.disagreement:
            rec.conflicts.append(verdict.describe())
            verdicts.append(
                GateVerdict(
                    "source_precedence",
                    False,
                    policy.gate_mode("source_precedence"),
                    verdict.reason,
                    remedy=(
                        "The authoritative value leads; the lower-tier disagreement is "
                        "reported because it may indicate a fault or a no-show."
                    ),
                    downgrade_to=AnswerStatus.INFERRED,
                )
            )
    except Exception as exc:
        logger.debug(f"[evidence] precedence skipped: {exc}")
    return verdicts


def _permission_verdicts(results: Dict[str, Any], rec: EvidenceRecord) -> List[Any]:
    """V6-T22: an entitlement claim resting on a sensor is refused, with the route.

    Matched on the QUESTION, never the answer — BUG-213 showed what happens when a safety
    property depends on model output being well-formed. Silent when an authoritative source
    answered, and silent when the question is about the record itself (which the events lane
    answers properly, including "that system is not connected").
    """
    verdicts: List[Any] = []
    try:
        from orchestrator.services.evidence.gates import GateVerdict
        from orchestrator.services.evidence.permission_guard import assess
        from orchestrator.services.evidence.policy import load_policy
        from orchestrator.services.evidence.precedence import tier_for_kind

        question = str(results.get("original_query") or results.get("user_message") or "")
        if not question:
            return verdicts
        policy = load_policy()
        declared = policy.source_tiers()
        tiers = [tier_for_kind(str(getattr(s, "kind", "")), declared) for s in rec.sources]
        finding = assess(question, "authoritative" in tiers, tiers)
        if finding is None:
            return verdicts
        if not policy.entitlement_requires_authority(finding["kind"]):
            return verdicts
        rec.entitlement_claim = finding["kind"]
        verdicts.append(
            GateVerdict(
                "permission",
                False,
                policy.gate_mode("permission"),
                finding["reason"],
                remedy=finding["remedy"],
                # NOT_ASSESSABLE, not INFERRED: there is no weaker version of "this room is
                # free" that a sensor supports. The honest output is the route, not a hedge.
                downgrade_to=AnswerStatus.NOT_ASSESSABLE,
            )
        )
    except Exception as exc:
        logger.debug(f"[evidence] permission guard skipped: {exc}")
    return verdicts


def _calibration_state(entry: Optional[Dict[str, Any]], now: datetime) -> str:
    """`calibrated` / `expired` / `unknown` for one sensor (V6-T34).

    `unknown` is the default and is never upgraded by silence. A sensor with a calibration
    date but no due date counts as calibrated — a building that records the date and not the
    interval has still calibrated the instrument, and demanding both would refuse every
    building that does the common thing.
    """
    if not entry:
        return "unknown"
    due = _as_datetime(entry.get("due_on"))
    if due is not None:
        return "expired" if due < now else "calibrated"
    return "calibrated" if entry.get("calibrated_on") else "unknown"


def _calibration_verdicts(results: Dict[str, Any], rec: EvidenceRecord, now: datetime):
    """Scenario 7: no standards verdict from an instrument nobody has calibrated.

    The consequence class comes from the ROUTED INTENT — the system's own classification of
    the question shape, not the model's self-assessment. D-6 is explicit: letting the model
    grade how bad it would be to be wrong puts the safety property in the least reliable
    component, and BUG-213 is what that looks like in practice.
    """
    verdicts: List[Any] = []
    try:
        from orchestrator.services.evidence.gates import calibration_gate
        from orchestrator.services.evidence.policy import load_policy

        policy = load_policy()
        shape = str(results.get("intent") or "")
        consequence = policy.consequence_class(shape)
        rec.consequence_class = consequence
        # Record every sensor's calibration REGARDLESS of the claim's consequence. The gate
        # only judges calibration-sensitive claims, but a reader of a temperature answer is
        # still entitled to know the instrument's condition — and leaving the field at its
        # "unknown" default would be indistinguishable from an undeclared sensor, which is
        # the confusion this turn exists to remove.
        cal_all = results.get("_calibration") or {}
        for _s in rec.sources:
            if _s.kind == "sensor":
                _s.calibration_state = _calibration_state(cal_all.get(_s.source_id), now)
        _seen = [x.calibration_state for x in rec.sources if x.kind == "sensor"]
        if _seen:
            rec.calibration_state = (
                "expired"
                if "expired" in _seen
                else ("unknown" if "unknown" in _seen else "calibrated")
            )
        if not policy.requires_calibration(consequence):
            return verdicts  # not a calibration-sensitive claim; silence, not a pass

        if not _seen:
            return verdicts
        # The WEAKEST state governs: a verdict resting on five instruments is only as
        # defensible as the least defensible of them.
        verdicts.append(calibration_gate(policy, rec.calibration_state, consequence))
    except Exception as exc:
        logger.debug(f"[evidence] calibration gate skipped: {exc}")
    return verdicts


def _oldest_contributing(
    rec: EvidenceRecord, observed: Optional[Dict[str, datetime]] = None
) -> Optional[datetime]:
    """The stalest observation the answer rests on — what freshness must actually be judged on.

    `latest_evidence_at` answers "how new is the newest evidence", which is what a reader wants
    to know. It is the wrong question for a gate: one current sensor in a result set would
    vouch for every stale one beside it.

    The row-derived map is preferred over `rec.sources` because in production the lanes tag
    provenance by STORE (`store:co2_data`), not by sensor uuid — so a version of this that
    read only `rec.sources` found nothing to compare and quietly fell back to the maximum,
    which is the behaviour it was written to replace. Attribution has to come from wherever it
    actually exists, not from the shape the record was expected to have.
    """
    if observed:
        stamps = list(observed.values())
        if stamps:
            return min(stamps)
    src = [s.observed_at for s in rec.sources if s.kind == "sensor" and s.observed_at]
    if src:
        return min(src)
    return rec.latest_evidence_at


def _available_gates(
    results: Dict[str, Any],
    rec: EvidenceRecord,
    now: datetime,
    observed: Optional[Dict[str, datetime]] = None,
) -> List[Any]:
    """Run the gates whose inputs actually exist. Never raises: a gate that cannot run must
    not cost the answer the record describes."""
    verdicts: List[Any] = []
    try:
        from orchestrator.services.evidence.gates import freshness_gate, spatial_gate
        from orchestrator.services.evidence.policy import load_policy

        policy = load_policy()
        verdicts.append(
            freshness_gate(
                policy,
                _modality_of(results),
                # The OLDEST contributing observation, not the newest. An answer is only as
                # current as its stalest ingredient, and judging on the newest let a live
                # sensor certify a dead one -- a two-day-old CO2 reading passed as seconds
                # old because an unrelated wide-table row shared the result set.
                _oldest_contributing(rec, observed),
                now,
                is_current_question=_is_current_status_question(results, rec),
            )
        )
    except Exception as exc:
        logger.debug(f"[evidence] freshness gate skipped: {exc}")

    # V6-T17: how much of the requested window was actually observed. Runs ONLY when the
    # question carried an explicit window -- an unwindowed "right now" question is
    # freshness's jurisdiction, and scoring an observed span against itself would return
    # coverage ~1.0 by construction. Judged on the WORST covered contributing stream, the
    # same direction freshness takes: an aggregate is only as complete as its thinnest
    # ingredient. Streams with no declared cadence are COUNTED AND NAMED as unassessable,
    # never silently treated as complete.
    try:
        from orchestrator.services.evidence.completeness import assess
        from orchestrator.services.evidence.gates import completeness_gate
        from orchestrator.services.evidence.policy import load_policy

        tr = results.get("time_range") or {}
        w_start = _as_datetime(tr.get("start")) if isinstance(tr, dict) else None
        w_end = _as_datetime(tr.get("end")) if isinstance(tr, dict) else None
        if (
            w_start is not None
            and w_end is not None
            and rec.operation in (Operation.OBSERVATION, Operation.CALCULATION)
        ):
            cadences = results.get("_cadences") or {}
            stamps_by_uuid: Dict[str, List[datetime]] = {}
            known = set(contributing_uuids(results))
            for lane in ("sql_result", "analytics_result"):
                for row in _rows_of(results.get(lane)):
                    stamp = None
                    for key, value in row.items():
                        if _TIME_COL_RE.search(str(key)):
                            stamp = _as_observation_time(value) or stamp
                    if stamp is None:
                        continue
                    named = _columns_of_sensors(row, known) or (
                        [str(row.get("uuid"))] if row.get("uuid") else []
                    )
                    for uid in named:
                        stamps_by_uuid.setdefault(uid, []).append(stamp)
            judged, unassessable = [], 0
            # BUG-1444: the SHARE of expected samples is not the completeness claim. A stream
            # can clear the floor with a 42-hour silence inside it, so the longest measured gap
            # is kept as well, and it is what the answer is allowed to say was complete.
            longest_gap = None  # (minutes, uuid, Gap)
            for uid, stamps in stamps_by_uuid.items():
                cad = cadences.get(uid)
                if not cad:
                    unassessable += 1
                    continue
                report = assess(stamps, w_start, w_end, cad)
                judged.append(report.coverage)
                for gap in report.gaps:
                    if longest_gap is None or gap.minutes > longest_gap[0]:
                        longest_gap = (gap.minutes, uid, gap)
            worst = min((c for c in judged if c is not None), default=None)
            gap_note = ""
            if longest_gap is not None:
                gap_note = _gap_sentence(
                    longest_gap,
                    (results.get("sensor_metadata") or {}).get(longest_gap[1]) or {},
                )
            rec.completeness_gap = gap_note
            if judged or unassessable:
                if worst is not None:
                    rec.completeness = round(worst, 3)
                detail = ""
                if unassessable:
                    detail = (
                        f"worst-covered of {len(judged)} assessable stream(s); "
                        f"{unassessable} more declare no cadence and could not be assessed"
                    )
                verdicts.append(
                    completeness_gate(
                        load_policy(),
                        worst,
                        consequence_class="informational",
                        detail=detail,
                        gap_detail=gap_note,
                    )
                )
    except Exception as exc:
        logger.debug(f"[evidence] completeness gate skipped: {exc}")

    # V6-T13. Judged on the STRONGEST grade among the contributing points, which is the
    # opposite of freshness on purpose: freshness asks whether anything the answer rests on is
    # stale (the weakest link), while spatial adequacy asks whether ANY point genuinely covers
    # the space, because one in-room sensor is enough to make a room-level claim regardless of
    # how many corridor sensors came along with it.
    try:
        from orchestrator.services.evidence.gates import spatial_gate
        from orchestrator.services.evidence.policy import load_policy

        grades = results.get("_spatial_grades") or {}
        if grades:
            # D13 (QA-trial plan, 2026-10-02): the lowest rank is a `.get` default, not a
            # `[cand]` lookup, so a future grade this dict does not name cannot KeyError
            # here. The starting value is UNGRADED, not NONE: if every candidate grade fails
            # to parse, "no sensor covers this space" would be a false MEASUREMENT asserted
            # from zero real grades -- the same default-vs-measurement collision this row
            # exists to remove, reproduced inside this very loop.
            order = {
                SpatialAdequacy.IN_ROOM: 3,
                SpatialAdequacy.SERVED_ZONE: 2,
                SpatialAdequacy.PROXY: 1,
                SpatialAdequacy.NONE: 0,
            }
            best, reason = SpatialAdequacy.UNGRADED, ""
            for g in grades.values():
                try:
                    cand = SpatialAdequacy(str(g.get("grade")))
                except ValueError:
                    continue
                if order.get(cand, -1) > order.get(best, -1):
                    best, reason = cand, str(g.get("reason") or "")
            verdicts.append(
                spatial_gate(
                    load_policy(),
                    best,
                    rec.spatial_scope or "space",
                    proxy_reason=reason,
                )
            )
    except Exception as exc:
        logger.debug(f"[evidence] spatial gate skipped: {exc}")
    return verdicts


def build_evidence_record(
    results: Dict[str, Any],
    *,
    now: Optional[datetime] = None,
    gate_verdicts: Sequence[Any] = (),
) -> EvidenceRecord:
    """Assemble one record from everything the lanes left behind.

    `gate_verdicts` are applied here rather than in each lane so that the status an answer
    ends up with, and the list of gates that shaped it, are decided in exactly one place.
    """
    now = now or datetime.now(timezone.utc)
    rec = EvidenceRecord(retrieved_at=now)

    # A lane may hand up a partial record; anything it set wins over inference, because the
    # lane knows things the bus does not.
    partial = results.get("evidence") if isinstance(results.get("evidence"), dict) else {}

    lane = infer_lane(results)
    if lane:
        for key, op, status in _LANE_SEMANTICS:
            if key == lane:
                rec.operation = op
                rec.status = status
                break
    elif any(results.get(k) for k in _REFUSAL_LANES):
        # A refusal lane is a CORRECT outcome, and its reason is the answer.
        rec.status = AnswerStatus.NOT_ASSESSABLE
        rec.not_assessable_reason = "this question was declined by policy"
    else:
        rec.status = AnswerStatus.NOT_ASSESSABLE
        rec.not_assessable_reason = (
            "no lane produced evidence for this answer, so nothing supports it"
        )

    ents = results.get("entities") or []
    if ents and isinstance(ents, list):
        rec.interpreted_location = str(ents[0])

    # CAVEAT-365: comparison is an ACT, and the lane table above cannot express it.
    #
    # `compare` is a `data` pipeline intent with no lane of its own -- it flows through
    # sparql -> sql -> analytics -- so every comparison was labelled OBSERVATION or
    # CALCULATION depending on which of those happened to produce the numbers. Neither
    # names what the system did: it set two or more things against each other and reported
    # how they differ. The corpus asks for that more often than any other single operation,
    # and it had no member at all, because the taxonomy was derived from six of the
    # thirty-seven catalogues and never re-derived.
    #
    # Applied AFTER the lane table and only when a lane actually produced evidence. A
    # declined or unsupported comparison has no act worth relabelling, and overwriting
    # NOT_ASSESSABLE here would dress a refusal up as something the system performed.
    if lane and str(results.get("intent") or "").strip().lower() in _COMPARISON_INTENTS:
        rec.operation = Operation.COMPARISON
        # Only from referents the dialogue lane actually extracted, and only when there are
        # at least two -- with one referent there is nothing to compare against, and naming
        # a baseline the user never mentioned is the fabrication this record exists to
        # prevent. Empty is the honest value when the referents are not known.
        if isinstance(ents, list) and len(ents) >= 2:
            rec.comparison_baseline = ", ".join(str(e) for e in ents[1:4])
    tr = results.get("time_range") or {}
    if isinstance(tr, dict) and (tr.get("start") or tr.get("end")):
        rec.requested_period = f"{tr.get('start') or 'unbounded'} to {tr.get('end') or 'now'}"
    # V6-T40: a recurring window is part of WHAT WAS ASKED, and an answer that hides it
    # reads as though it covered all hours. The sql lane reports the mask it applied.
    _mask = (
        (results.get("sql_result") or {}).get("window_mask")
        if isinstance(results.get("sql_result"), dict)
        else ""
    )
    if _mask:
        rec.requested_period = (
            f"{rec.requested_period} ({_mask} only)" if rec.requested_period else f"{_mask} only"
        )

    rec.sources = _sources_from(results)
    # A report turn has no instrument behind it, so the generic provenance lift finds
    # nothing and the record would claim no sources at all — "nothing backed this
    # answer", when a person did (TODO-229).
    _hr = _human_report_source(results)
    if _hr is not None and not any(s.kind == "human_report" for s in rec.sources):
        rec.sources.append(_hr)
    if rec.sources:
        observed = [s.observed_at for s in rec.sources if s.observed_at]
        if observed:
            rec.latest_evidence_at = max(observed)

    # V6-T03: if no lane declared a per-source observation time, read it off the rows the data
    # lanes actually returned. Until this existed, latest_evidence_at was ALWAYS None -- the
    # field was documented, read by the freshness gate, and never written -- so an answer built
    # on a seven-week-old reading was indistinguishable from one taken a minute ago.
    # V6-T13: each source carries its own grade, so a reader holding one does not have to
    # infer from a record-level summary whether THAT sensor covered the space.
    _grades = results.get("_spatial_grades") or {}
    if _grades:
        for s in rec.sources:
            g = _grades.get(s.source_id)
            if not g:
                continue
            try:
                s.spatial_adequacy = SpatialAdequacy(str(g.get("grade")))
            except ValueError:
                continue

    observed = _observations_by_source(results, now)
    if observed:
        # Attribute to the sensor that was actually observed. Anything the rows could not
        # attribute applies to sensor sources that have no time of their own -- better than
        # discarding real evidence, and it can never overwrite an attributed one.
        fallback = observed.get("(unattributed)")
        for s in rec.sources:
            if s.kind != "sensor" or s.observed_at is not None:
                continue
            s.observed_at = observed.get(s.source_id) or fallback
        if rec.latest_evidence_at is None:
            stamps = [s.observed_at for s in rec.sources if s.observed_at] or [
                v for k, v in observed.items() if k != "(unattributed)"
            ]
            if not stamps and fallback:
                stamps = [fallback]
            if stamps:
                # The field means "newest observation behind the answer". The freshness gate
                # deliberately asks a DIFFERENT question -- see _oldest_contributing.
                rec.latest_evidence_at = max(stamps)

    # Whatever the lane asserted overrides inference.
    #
    # Enum-valued fields are COERCED. A lane hands up plain JSON, so it says
    # `{"status": "not_assessable"}` — and assigning that raw string left the record holding
    # a str where every reader expects an AnswerStatus. It serialises to exactly the same
    # JSON, so the API response looked correct while `rec.status is
    # AnswerStatus.NOT_ASSESSABLE` was quietly False: a refusal that reads as a refusal on
    # the wire and as something else in code. Caught by a unit test after the live check had
    # already been declared green.
    _ENUM_FIELDS = {
        "status": AnswerStatus,
        "operation": Operation,
        "spatial_adequacy": SpatialAdequacy,
    }
    for field_name, value in (partial or {}).items():
        if value is None or not hasattr(rec, field_name):
            continue
        enum_cls = _ENUM_FIELDS.get(field_name)
        if enum_cls is not None and not isinstance(value, enum_cls):
            try:
                value = enum_cls(str(value))
            except ValueError:
                logger.warning(
                    f"[evidence] lane supplied an unknown {field_name}={value!r}; ignoring"
                )
                continue
        try:
            setattr(rec, field_name, value)
        except Exception:
            continue

    # V6-T16: run the gates whose inputs exist, and union them with anything a lane supplied.
    # Advisory by default (policy.gate_mode), so this records verdicts without moving a single
    # answer -- the shadow-mode discipline every V6 tightening goes through.
    gate_verdicts = list(gate_verdicts or []) + _available_gates(results, rec, now, observed)
    # Wave A (audit 2026-08-23): the gates below were built, tested and never called.
    gate_verdicts += _conflict_verdicts(results, rec)  # T18, scenario 4
    gate_verdicts += _precedence_verdicts(results, rec)  # T21, rule R-7
    gate_verdicts += _permission_verdicts(results, rec)  # T22, rule R-8
    gate_verdicts += _calibration_verdicts(results, rec, now)  # T34, scenario 7
    gate_verdicts += _causal_verdict(results, rec)  # T33, scenario 5
    gate_verdicts += _trend_integrity_verdict(results, rec)  # T42/T07, scenario 3 groundwork
    _omissions_from_dossier(results, rec)  # T39

    # V6-T36: whether the recommendation has a backup that can fail independently.
    try:
        _bk = results.get("_backup_verdict") or {}
        if _bk:
            rec.backup_independent = bool(_bk.get("independent"))
            if not _bk.get("independent") and _bk.get("reason"):
                rec.omitted_criteria.append(
                    OmittedCriterion(
                        criterion="independent backup",
                        reason=OmissionReason.NOT_INSTRUMENTED,
                        detail=str(_bk.get("reason")),
                    )
                )
    except Exception as exc:
        logger.debug(f"[evidence] backup verdict skipped: {exc}")

    # T28: which access tier answered. Description, not enforcement -- RBAC still gates the
    # data; the record now states the tier so cross-role consistency (scenario 8) is checkable.
    try:
        from orchestrator.services.evidence.access_tiers import tier_for_role

        role = str(results.get("user_role") or "")
        if role:
            rec.access_tier = tier_for_role(role).name
    except Exception as exc:
        logger.debug(f"[evidence] access tier skipped: {exc}")

    # Name the gates that did NOT run and why. A gate silently absent is indistinguishable
    # from a gate that passed, and that is how three of these came to be marked done.
    rec.gates_not_evaluated = [f"{g}: {why}" for g, why in _GATES_AWAITING_INPUT.items()]

    # Gates last: they can only ever restrict.
    if gate_verdicts:
        try:
            from orchestrator.services.evidence.gates import apply as apply_gates

            # Union, not overwrite: a lane may have declared a gate of its own on the
            # evidence partial (CAVEAT-226 -- the retrieval floor names itself when it
            # suppresses every candidate), and replacing the list would silently discard it,
            # putting the record back to being unable to explain its own change.
            _declared = list(rec.gates_applied or [])
            # The REASON travels with the gate, not just its name.
            #
            # This recorded `v.gate` alone while the advisory list recorded "gate: reason",
            # so promoting a gate from advisory to enforcing made the record LESS
            # informative: the freshness verdict went from "freshness: the newest co2 reading
            # is 7390 minutes old, beyond the 15-minute limit" to the bare word "freshness".
            # The age is the whole point of the downgrade — the user's decision was to report
            # the last recorded reading WITH its age — and it was being dropped at exactly
            # the moment the gate started acting on it.
            _fired = [
                f"{v.gate}: {v.reason}" if getattr(v, "reason", "") else str(v.gate)
                for v in gate_verdicts
                if getattr(v, "blocks", False)
            ]
            _names = {g.split(":", 1)[0] for g in _declared}
            rec.gates_applied = _declared + [g for g in _fired if g.split(":", 1)[0] not in _names]

            # An ADVISORY failure changes no answer, so unless it is recorded here it leaves no
            # trace at all -- and shadow mode exists precisely to be read before enforcing.
            rec.gates_advisory = [
                f"{v.gate}: {v.reason}"
                for v in gate_verdicts
                if getattr(v, "advisory_failure", False)
            ]
            rec.status = apply_gates(gate_verdicts, rec.status)
            blocked = [v for v in gate_verdicts if getattr(v, "blocks", False)]
            if blocked and rec.status is AnswerStatus.NOT_ASSESSABLE:
                rec.not_assessable_reason = blocked[0].reason
                rec.remedy = blocked[0].remedy
        except Exception as exc:
            logger.debug(f"[evidence] gate application skipped: {exc}")

    return rec


def record_for_response(
    results: Dict[str, Any], *, gate_verdicts: Sequence[Any] = ()
) -> Dict[str, Any]:
    """The serialisable record for the API response. Never raises.

    A describer that can break the thing it describes is worse than none, so every failure
    path here still returns a well-formed record saying the assembly failed -- which is
    itself accurate.
    """
    try:
        rec = build_evidence_record(results, gate_verdicts=gate_verdicts)
        return rec.model_dump(mode="json")
    except Exception as exc:
        logger.warning(f"[evidence] record assembly failed: {exc}")
        return EvidenceRecord(
            status=AnswerStatus.NOT_ASSESSABLE,
            not_assessable_reason=f"evidence record could not be assembled: {exc}",
        ).model_dump(mode="json")
