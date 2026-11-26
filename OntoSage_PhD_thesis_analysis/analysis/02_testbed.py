import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import rdflib
import yaml
from rdflib import OWL, RDF, RDFS, Literal, URIRef

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import figstyle as fs
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

THESIS = HERE.parent
FREEZE = THESIS / "data" / "study_version"
TRIG = FREEZE / "snapshot1_graph.trig"
TRIG_SHA = FREEZE / "snapshot1_graph.trig.sha256"
COMMIT_FILE = FREEZE / "freeze_commit_after_rewrite_2026-10-29.txt"
FV_FILE = THESIS / "data" / "article_values" / "system" / "freeze_facts.tex"
GEN = THESIS / "generated"
TAG = "v3.0-study"

BRICK = rdflib.Namespace("https://brickschema.org/schema/Brick#")
REF = rdflib.Namespace("https://brickschema.org/schema/Brick/ref#")
S223 = rdflib.Namespace("http://data.ashrae.org/standard223#")
HBCO = rdflib.Namespace("http://ontosage.org/hbco#")
OCBV = rdflib.Namespace("http://ontosage.org/capabilities#")
EXT_REF = (REF.hasExternalReference, S223.hasExternalReference, BRICK.hasExternalReference)

GROUPS = [
    ("Door and access contact", ("Contact_Sensor", "IntrusionDetector", "CCTV_Camera"),
     "bldg_points_contact", "Contacts, intrusion, cameras"),
    ("Occupancy (count, status)", ("Occupancy_Count", "Occupancy_Status", "Parking_Occupancy"),
     "bldg_points_occupancy", "Occupancy"),
    ("Lighting (colour temp., illuminance)",
     ("Illuminance", "Lighting_Correlated", "Luminance", "PIR_Lighting", "Lighting_Command"),
     "bldg_points_lighting", "Lighting"),
    ("Indoor climate (CO2, RH, air temp.)",
     ("CO2_Sensor", "CO2_Level", "Humidity", "Air_Temperature", "Temperature_Sensor"),
     "bldg_points_climate", "Indoor climate"),
    ("Air quality (PM, TVOC, NO2, CO, CH2O, gas)",
     ("Air_Quality", "PM2.5", "PM10", "PM1_", "Particulate", "TVOC", "NO2", "CO_Sensor", "CO_Level", "Formaldehyde",
      "Gas_Sensor"),
     "bldg_points_air_quality", "Air quality"),
    ("Acoustics (sound, noise)", ("Sound_Level", "Noise_Level"), "bldg_points_acoustics", "Sound and noise"),
    ("Water (flow, level, temp., metering)", ("Water_",), "bldg_points_water", "Water"),
    ("HVAC plant (air flow, damper, filter, fan)",
     ("Air_Flow", "Damper", "Filter_Differential", "Fan_", "Return_Air", "Supply_Air", "Run_Time", "Position_Sensor"),
     "bldg_points_hvac", "HVAC plant"),
    ("Electrical power", ("Active_Power", "Electric_Power", "Energy_Sensor"), "bldg_points_power",
     "Electrical power, energy"),
    ("Waste", ("Waste_",), "bldg_points_waste", "Waste"),
    ("Outdoor and weather", ("Solar_Irradiance", "Rainfall", "Wind_Speed", "Outside_Air", "Soil_Moisture"),
     "bldg_points_outdoor", "Outdoor and weather"),
]
UNASSIGNED = ("uncategorised", (), "bldg_points_unassigned", "Not assigned to a group")
DISPLAY = ["bldg_points_climate", "bldg_points_air_quality", "bldg_points_lighting", "bldg_points_occupancy",
           "bldg_points_contact", "bldg_points_acoustics", "bldg_points_hvac", "bldg_points_waste",
           "bldg_points_power", "bldg_points_water", "bldg_points_outdoor", "bldg_points_unassigned"]
LABEL = {g[2]: g[3] for g in GROUPS + [UNASSIGNED]}

NO_FLOOR = "No floor"
FLOOR_KEY = {"Floor 0": "tbPointsFloorGround", "Floor 1": "tbPointsFloorOne", "Floor 2": "tbPointsFloorTwo",
             "Floor 3": "tbPointsFloorThree", "Floor 4": "tbPointsFloorFour", "Floor 5": "tbPointsFloorFive",
             "Rooftop": "tbPointsRooftop", "Parking level": "tbPointsParking", NO_FLOOR: "tbPointsNoFloor"}

PROBLEMS = []
VALUES = []


def problem(msg):
    PROBLEMS.append(msg)


def local(iri) -> str:
    return re.split(r"[#/]", str(iri).rstrip("/#"))[-1]


def tex_int(n: int) -> str:
    return f"{n:,}".replace(",", "{,}") if n >= 1000 else str(n)


def pct(part: int, whole: int) -> str:
    return str((Decimal(100 * part) / Decimal(whole)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def value(key: str, printed: str, meaning: str):
    if not re.fullmatch(r"[A-Za-z]+", key):
        problem(f"tv key {key!r} must be letters only")
    if any(k == key for k, _, _ in VALUES):
        problem(f"tv key {key} set twice")
    VALUES.append((key, printed, meaning))


def tag_file(name: str) -> str:
    return (FREEZE / name).read_bytes().decode("utf-8")


def check_sources():
    want = TRIG_SHA.read_text(encoding="utf-8").split()[0].strip().lower()
    got = hashlib.sha256(TRIG.read_bytes()).hexdigest()
    if got != want:
        problem(f"snapshot1_graph.trig sha256 {got} differs from its recorded {want}")
    commit = COMMIT_FILE.read_text(encoding="utf-8").strip()
    return got, commit


def paper4_fv() -> dict:
    text = FV_FILE.read_text(encoding="utf-8")
    return {m.group(1): m.group(2) for m in re.finditer(r"\\csname fv@([^\\]+)\\endcsname\{(.*)\}", text)}


def load_quads():
    ds = rdflib.Dataset()
    ds.parse(str(TRIG), format="trig")
    quads = [(s, p, o, str(c.identifier) if hasattr(c, "identifier") else str(c))
             for s, p, o, c in ds.quads((None, None, None, None))]
    return quads


def reach(edges: dict, start) -> set:
    out, stack = {start}, [start]
    while stack:
        for y in edges.get(stack.pop(), ()):
            if y not in out:
                out.add(y)
                stack.append(y)
    return out


def infer(triples: set):
    by_p = defaultdict(set)
    for s, p, o in triples:
        by_p[p].add((s, o))
    sub_c, sub_p, inverse = defaultdict(set), defaultdict(set), defaultdict(set)
    for s, o in by_p[RDFS.subClassOf]:
        if isinstance(s, URIRef) and isinstance(o, URIRef):
            sub_c[s].add(o)
    for s, o in by_p[OWL.equivalentClass]:
        if isinstance(s, URIRef) and isinstance(o, URIRef):
            sub_c[s].add(o)
            sub_c[o].add(s)
    for s, o in by_p[RDFS.subPropertyOf]:
        if isinstance(s, URIRef) and isinstance(o, URIRef):
            sub_p[s].add(o)
    for s, o in by_p[OWL.equivalentProperty]:
        if isinstance(s, URIRef) and isinstance(o, URIRef):
            sub_p[s].add(o)
            sub_p[o].add(s)
    for s, o in by_p[OWL.inverseOf]:
        inverse[s].add(o)
        inverse[o].add(s)
    symmetric = {s for s, o in by_p[RDF.type] if o == OWL.SymmetricProperty}
    if any(o == OWL.TransitiveProperty for _, o in by_p[RDF.type]):
        problem("a property is declared transitive; this script does not compute transitive closures")

    psup, csup = {}, {}
    derived, work = set(), [t for t in triples if t[1] != RDF.type]
    while work:
        s, p, o = work.pop()
        if (s, p, o) in derived:
            continue
        derived.add((s, p, o))
        if p not in psup:
            psup[p] = reach(sub_p, p)
        for q in psup[p]:
            work.append((s, q, o))
            if not isinstance(o, Literal):
                work.extend((o, r, s) for r in inverse.get(q, ()))
                if q in symmetric:
                    work.append((o, q, s))

    def supers(c):
        if c not in csup:
            csup[c] = reach(sub_c, c)
        return csup[c]

    explicit = defaultdict(set)
    for s, o in by_p[RDF.type]:
        explicit[s].add(o)
    types = {s: set().union(*(supers(c) for c in cs)) for s, cs in explicit.items()}
    props = defaultdict(set)
    for s, p, o in derived:
        props[p].add((s, o))
    return props, explicit, types, supers


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sha, commit = check_sources()
    fv = paper4_fv()

    def fv_int(key):
        return int(fv[key].replace("{,}", ""))

    quads = load_quads()
    graphs = {g for *_, g in quads}
    if len(quads) != fv_int("freeze_graph_statements") or len(graphs) != fv_int("freeze_graph_named_graphs"):
        problem(f"snapshot holds {len(quads)} statements in {len(graphs)} graphs; Paper 3 records "
                f"{fv['freeze_graph_statements']} in {fv['freeze_graph_named_graphs']}")
    triples = {(s, p, o) for s, p, o, _ in quads}
    props, explicit, types, supers = infer(triples)

    def of_class(cls):
        return {s for s, cs in types.items() if cls in cs}

    points = of_class(BRICK.Point)
    is_point_class = lambda c: BRICK.Point in supers(c)
    point_classes = {p: {c for c in types[p] if is_point_class(c)} for p in points}
    floors = of_class(BRICK.Floor)
    storeys = {f for f in floors if BRICK.Floor in explicit[f]}

    shared = {
        "bldg_points_total": len(points),
        "bldg_point_classes": len(set().union(*point_classes.values())),
        "bldg_floors": len(floors),
        "tag_floor_storeys": len(storeys),
        "tag_floor_other": len(floors - storeys),
        "bldg_locations": len(of_class(BRICK.Location)),
        "bldg_equipment": len(of_class(BRICK.Equipment)),
        "bldg_ts_references": len(props[REF.hasTimeseriesId]),
        "bldg_ts_ids": len({o for _, o in props[REF.hasTimeseriesId]}),
        "bldg_stores": len({o for _, o in props[REF.storedAt]}),
        "bldg_hbco_concepts": len(of_class(HBCO.Concept)),
        "bldg_hbco_lay_terms": len(props[HBCO.layTerm]),
        "bldg_amenities": len(of_class(OCBV.Amenity)),
        "bldg_topics": len(of_class(OCBV.KnowledgeTopic)),
        "bldg_ocbv_classes": len({s for s in of_class(OWL.Class) if str(s).startswith(str(OCBV))}),
        "bldg_ocbv_properties": len({s for s, cs in types.items() if str(s).startswith(str(OCBV)) and cs & {
            OWL.ObjectProperty, OWL.DatatypeProperty, OWL.AnnotationProperty}}),
    }

    group_of = {}
    for p in points:
        names = {local(c) for c in point_classes[p]}
        group_of[p] = next((g[2] for g in GROUPS if any(f in n for f in g[1] for n in names)), UNASSIGNED[2])
    group_n = Counter(group_of.values())
    for key in DISPLAY:
        shared[key] = group_n.get(key, 0)
    for key, n in shared.items():
        if n != fv_int(key):
            problem(f"{key}: this script counts {n}, Paper 3's \\fv value is {fv[key]}")

    label_of_floor = {}
    for f in floors:
        m = re.fullmatch(r"Floor(\d+)", local(f))
        if m and f in storeys:
            label_of_floor[f] = f"Floor {m.group(1)}"
        elif BRICK.Rooftop in types[f]:
            label_of_floor[f] = "Rooftop"
        elif BRICK.Parking_Level in types[f]:
            label_of_floor[f] = "Parking level"
        else:
            problem(f"floor node {f} is neither a numbered storey, the rooftop nor a parking level")
    floor_order = sorted({v for v in label_of_floor.values() if v.startswith("Floor ")}) + ["Rooftop",
                                                                                            "Parking level", NO_FLOOR]
    if [k for k in FLOOR_KEY] != floor_order:
        problem(f"floor nodes are {floor_order}; the tv keys name {list(FLOOR_KEY)}")
    part = defaultdict(set)
    for s, o in props[BRICK.isPartOf]:
        part[s].add(o)
    first_hop = defaultdict(set)
    for pred in (BRICK.hasLocation, BRICK.isPointOf, BRICK.isPartOf):
        for s, o in props[pred]:
            first_hop[s].add(o)

    floor_of, reached_two = {}, []
    for p in points:
        frontier, seen, reached, nearest = set(first_hop[p]), set(), set(), None
        while frontier:
            hit = frontier & floors
            if hit and nearest is None:
                nearest = hit
            reached |= hit
            seen |= frontier
            frontier = {y for x in frontier for y in part.get(x, ())} - seen
        if not reached:
            floor_of[p] = NO_FLOOR
        elif len(nearest) == 1:
            floor_of[p] = label_of_floor[next(iter(nearest))]
            if len(reached) > 1:
                reached_two.append(p)
        else:
            problem(f"point {local(p)} reaches several floor nodes at the same distance")

    registry = yaml.safe_load(tag_file("database_registry.yaml"))["databases"]
    natured = {k: v for k, v in registry.items() if isinstance(v, dict) and v.get("nature")}
    nature = Counter(v["nature"] for v in natured.values())
    for key, n in (("tag_stores_real", nature.get("real", 0)), ("tag_stores_synthetic", nature.get("synthetic", 0))):
        if n != fv_int(key):
            problem(f"{key}: registry gives {n}, Paper 3 {fv[key]}")
    def store_kind(key: str) -> str:
        return "real" if natured[key]["nature"] == "real" else "generated"

    def is_events(key: str) -> bool:
        return natured[key].get("type") == "mysql_events"

    ts_ids, stored = defaultdict(set), defaultdict(set)
    for r, u in props[REF.hasTimeseriesId]:
        ts_ids[r].add(u)
    for r, k in props[REF.storedAt]:
        stored[r].add(local(k))
    holder = defaultdict(set)
    for pred in EXT_REF:
        for s, r in props[pred]:
            if r in ts_ids:
                holder[r].add(s)
    unknown = {k for ks in stored.values() for k in ks} - set(natured)
    if unknown:
        problem(f"stores named by points but not in the registry with a nature: {sorted(unknown)}")

    store_of = {}
    refs_of = defaultdict(set)
    for r, hs in holder.items():
        for h in hs:
            refs_of[h].add(r)
    for p in points:
        store_of[p] = {k for r in refs_of[p] for k in stored[r]}
        if len(store_of[p]) > 1:
            problem(f"point {local(p)} names {len(store_of[p])} stores; the figures assume one at most")
    store1 = {p: next(iter(ks)) if ks else "" for p, ks in store_of.items()}
    kind_of = {p: store_kind(k) if k else "none" for p, k in store1.items()}
    if any(is_events(k) for k in store1.values() if k):
        problem("a point names the store of interval records, which holds no series")

    named = {k for ks in stored.values() for k in ks}
    not_named = sorted(set(natured) - named)
    if len(named) != fv_int("tag_stores_named_by_points") or len(not_named) != fv_int("tag_stores_not_named"):
        problem(f"stores named by points {len(named)} and not named {len(not_named)}; Paper 3 "
                f"{fv['tag_stores_named_by_points']} and {fv['tag_stores_not_named']}")
    if any(natured[k].get("type") != "mysql_events" for k in not_named):
        problem(f"a store no point names is not the events store: {not_named}")
    event_kinds = sorted(json.loads(tag_file("bldg1_events_publish_map.json")).get("kinds", {}))

    feeds = yaml.safe_load(tag_file("feeds.yaml"))["feeds"]
    real_keys = [k for k, v in natured.items() if v["nature"] == "real"]
    feed_points = {f"feed_{f['id']}" for f in feeds
                   if f.get("enabled") and str(f.get("storage", "")).split(":")[-1] in real_keys}
    real_points = [p for p in points if kind_of[p] == "real"]
    real_off_five = {local(p) for p in real_points if floor_of[p] != "Floor 5"}
    if real_off_five != feed_points:
        problem(f"real-store points off Floor 5 {sorted(real_off_five)} are not the feeds writing to it "
                f"{sorted(feed_points)}")
    feed_hosts = sorted({re.sub(r"^https?://([^/]+)/.*$", r"\1", f.get("url", "")) for f in feeds
                         if f"feed_{f['id']}" in feed_points})

    reg_graphs = defaultdict(set)
    reg_classes = defaultdict(Counter)
    for s, p, o, g in quads:
        if "#documents/" in g:
            reg_graphs[g].add(s)
            if p == RDF.type:
                reg_classes[g][local(o)] += 1
    if len(reg_graphs) != fv_int("tag_register_documents"):
        problem(f"{len(reg_graphs)} register graphs in the snapshot; Paper 3 counts {fv['tag_register_documents']} "
                "register documents at the tag")
    for g, subjects in reg_graphs.items():
        typed = {s for s, p, o, gg in quads if gg == g and p == RDF.type}
        if typed != subjects or len(reg_classes[g]) != 1:
            problem(f"register graph {local(g)}: not every subject is a typed record of one class")
    records = {local(g): len(s) for g, s in reg_graphs.items()}

    def names_of(p):
        return {local(c) for c in point_classes[p]}

    climate_other = [p for p in points if group_of[p] == "bldg_points_climate" and any(
        "Water" in n or n.startswith(("Outside_Air", "Supply_Air", "Return_Air", "Discharge_Air"))
        for n in names_of(p))]

    if PROBLEMS:
        print("NOTHING WRITTEN. Problems:")
        for msg in PROBLEMS:
            print("  -", msg)
        return 1

    src = "the study's graph snapshot1_graph.trig, analysis/02_testbed.py"
    floor_n = Counter(floor_of.values())
    for lab in floor_order:
        where = {"Floor 0": "Floor 0, the ground floor", NO_FLOOR: "no floor (linked only to the building or its "
                 "exterior)"}.get(lab, lab)
        value(FLOOR_KEY[lab], tex_int(floor_n[lab]), f"points on {where}; {src}")
    on_storeys = sum(floor_n[lab] for lab in floor_order if lab.startswith("Floor "))
    value("tbPointsOnStoreys", tex_int(on_storeys), f"points on the six storeys (Floors 0-5) together; {src}")
    value("tbPointsTwoFloors", tex_int(len(reached_two)),
          f"points that reach two floor nodes, counted on the nearer ({', '.join(sorted(local(p) for p in reached_two))}); {src}")
    value("tbPointsFloorFivePct", pct(floor_n["Floor 5"], len(points)), f"per cent of all points on Floor 5; {src}")

    n_real, n_none = sum(k == "real" for k in kind_of.values()), sum(k == "none" for k in kind_of.values())
    n_gen = sum(k == "generated" for k in kind_of.values())
    n_real_five = sum(1 for p in real_points if floor_of[p] == "Floor 5")
    if n_real + n_gen + n_none != len(points) or len(points) != fv_int("bldg_points_total"):
        raise RuntimeError("real + generated + no store does not reconcile with Paper 3's point total")
    whole = (f"tbPointsRealStore + tbPointsGeneratedStore + tbPointsNoStore = {n_real} + {n_gen} + {n_none} = "
             f"{len(points)} = \\fv{{bldg_points_total}}")
    value("tbPointsRealStore", tex_int(n_real),
          f"points whose timeseries reference names the store of real readings (the one the registry marks real); "
          f"{whole}; {src}")
    value("tbPointsRealFloorFive", tex_int(n_real_five), f"of those, points on Floor 5 (no other floor has one); {src}")
    value("tbPointsRealWeather", tex_int(n_real - n_real_five),
          f"of those, outdoor weather points that a live feed fills from {', '.join(feed_hosts)} (feeds.yaml at the tag); {src}")
    value("tbPointsRealPct", pct(n_real, len(points)), f"per cent of all points whose readings are in the real store; {src}")
    value("tbPointsGeneratedStore", tex_int(n_gen),
          f"points whose timeseries reference names a store of generated series (marked synthetic in the registry); "
          f"{whole}; {src}")
    value("tbPointsGeneratedPct", pct(n_gen, len(points)), f"per cent of all points whose readings are generated; {src}")
    value("tbPointsNoStore", tex_int(n_none),
          f"points with no timeseries reference, so no store (cameras, lighting commands, setpoints); {whole}; {src}")
    floor5 = [p for p in points if floor_of[p] == "Floor 5"]
    value("tbPointsFloorFiveRealPct", pct(n_real_five, len(floor5)),
          f"per cent of Floor 5's points whose readings are in the real store; {src}")
    generated_stores = [k for k in natured if store_kind(k) == "generated" and not is_events(k)]
    events_stores = [k for k in natured if is_events(k)]
    if set(generated_stores) - named:
        problem(f"generated stores no point names: {sorted(set(generated_stores) - named)}")
    value("tbStoresGenerated", tex_int(len(generated_stores)),
          f"stores of generated series (registry: synthetic; every one named by points); {src}")
    value("tbStoresIntervalRecords", tex_int(len(events_stores)),
          f"stores of simulated interval records: {' '.join(events_stores)} (registry: synthetic, type "
          f"mysql_events: bookings, work orders, door access, equipment outages; generated, not constructed; no "
          f"point names it); {src}")
    ids_by_kind = defaultdict(set)
    for r, ks in stored.items():
        for k in ks:
            ids_by_kind[natured[k]["nature"]] |= ts_ids[r]
    value("tbSeriesRealStore", tex_int(len(ids_by_kind["real"])), f"distinct series identifiers in the real store; {src}")
    value("tbSeriesGenerated", tex_int(len(ids_by_kind["synthetic"])),
          f"distinct series identifiers in the stores of generated series; {src}")
    non_point = [r for r, hs in holder.items() if not hs & points]
    if any(not all(BRICK.Equipment in types.get(h, ()) for h in holder[r]) for r in non_point):
        problem("a timeseries reference is held by something that is neither a point nor equipment")
    value("tbRefsNotFromPoints", tex_int(len(non_point)),
          f"timeseries references held by equipment (meters, detectors) rather than by a point; {src}")
    value("tbRegistryEntries", tex_int(len(registry)), "entries in bldg1/database_registry.yaml at the tag")
    value("tbRegistryTemplates", tex_int(len(registry) - len(natured)),
          "registry entries with no real/synthetic label (templates for other database types; no point names one)")
    value("tbRecordsLifted", tex_int(sum(records.values())),
          f"records lifted into the graph from the {len(records)} register documents (one named graph each); {src}")
    largest = max(records, key=records.get)
    value("tbRecordsTimetable" if largest == "timetabled_sessions" else "tbRecordsLargest", tex_int(records[largest]),
          f"records in the largest register, {largest}; {src}")
    value("tbClimateNotRoomAir", tex_int(len(climate_other)),
          f"points in Paper 3's indoor-climate group that measure water, outdoor or supply/return air "
          f"(the group matches class-name fragments such as Temperature_Sensor); {src}")

    GEN.mkdir(exist_ok=True)
    lines = [f"% GENERATED by analysis/02_testbed.py from the frozen graph (sha256 {sha[:12]}...) and tag {TAG} "
             f"({commit[:7]}). Do not edit; re-run."]
    for key, printed, meaning in VALUES:
        lines.append("\\expandafter\\def\\csname tv@" + key + "\\endcsname{" + printed + "}% "
                     + meaning.replace("%", "\\%"))
    (GEN / "numbers_testbed.tex").write_text("\n".join(lines) + "\n", encoding="utf-8")

    with (GEN / "testbed_points.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["point", "group_key", "group", "point_classes", "floor", "floor_nodes_reached", "store", "kind"])
        for p in sorted(points, key=str):
            w.writerow([str(p), group_of[p], LABEL[group_of[p]], " ".join(sorted(names_of(p))), floor_of[p],
                        "2" if p in reached_two else ("0" if floor_of[p] == NO_FLOOR else "1"), store1[p], kind_of[p]])
    with (GEN / "testbed_stores.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["store", "registry_type", "table", "nature", "kind", "points", "series", "refs_not_from_points",
                    "groups", "floors", "note"])
        for k, v in natured.items():
            pts = [p for p in points if store1[p] == k]
            refs = [r for r, ks in stored.items() if k in ks]
            g = Counter(group_of[p] for p in pts)
            f = Counter(floor_of[p] for p in pts)
            note = ""
            if k in real_keys:
                note = (f"{len(feed_points)} outdoor weather points written by live feeds from "
                        f"{', '.join(feed_hosts)}: {' '.join(sorted(feed_points))}")
            elif k in not_named:
                note = "interval records of kinds: " + " ".join(event_kinds)
            w.writerow([k, v.get("type", ""), v.get("table") or "sensor_data", v["nature"], store_kind(k),
                        len(pts), len({u for r in refs for u in ts_ids[r]}),
                        sum(1 for r in refs if not holder[r] & points),
                        ";".join(f"{key}:{n}" for key, n in g.most_common()),
                        ";".join(f"{lab}:{n}" for lab, n in sorted(f.items(), key=lambda kv: floor_order.index(kv[0]))),
                        note])
    with (GEN / "testbed_registers.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["register", "named_graph", "record_class", "records"])
        for g, subjects in sorted(reg_graphs.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            w.writerow([local(g), g, next(iter(reg_classes[g])), len(subjects)])

    matrix = Counter((group_of[p], floor_of[p]) for p in points)
    with (GEN / "fig_points.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["group"] + floor_order + ["all floors"])
        for g in DISPLAY:
            w.writerow([LABEL[g]] + [matrix[(g, f)] for f in floor_order] + [group_n.get(g, 0)])
        w.writerow(["all groups"] + [floor_n[f] for f in floor_order] + [len(points)])

    figure_points(matrix, floor_order, group_n, floor_n, len(points))
    print(f"testbed: {len(VALUES)} values; {len(shared)} counts equal Paper 3's; {len(points)} points on "
          f"{len(floors)} floor nodes; F3.1 written")
    return 0


BINS = [(1, 9), (10, 49), (50, 99), (100, 199), (200, 299), (300, None)]


def bin_colour(n: int) -> str:
    for (lo, hi), col in zip(BINS, fs.SEQ_BLUE):
        if n >= lo and (hi is None or n <= hi):
            return col
    raise ValueError(n)


def figure_points(matrix, floor_order, group_n, floor_n, total):
    fs.setup()
    col_labels = [f.replace(" level", "\nlevel").replace("No floor", "No\nfloor") for f in floor_order] + ["All\nfloors"]
    rows = [LABEL[g] for g in DISPLAY] + ["All groups"]
    n_r, n_c = len(rows), len(col_labels)
    cell_w, cell_h = 10.0, 5.0
    left, top, key_h = 42.0, 9.0, 10.0
    width = fs.WIDTH_MM
    height = top + n_r * cell_h + 1.5 + key_h
    fig = plt.figure(figsize=(width * fs.MM, height * fs.MM))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, width)
    ax.set_ylim(height, 0)
    ax.axis("off")
    gap = 0.35
    sep = 1.2

    def x0(j):
        return left + j * cell_w + (sep if j == n_c - 1 else 0)

    def y0(i):
        return top + i * cell_h + (sep if i == n_r - 1 else 0)

    for j, lab in enumerate(col_labels):
        ax.text(x0(j) + cell_w / 2, top - 1.0, lab, ha="center", va="bottom", fontsize=fs.MIN_PT, color=fs.INK,
                fontweight="bold" if j == n_c - 1 else "normal", linespacing=1.0)
    for i, lab in enumerate(rows):
        ax.text(left - 1.5, y0(i) + cell_h / 2, lab, ha="right", va="center", fontsize=7.5, color=fs.INK,
                fontweight="bold" if i == n_r - 1 else "normal")
    for i, g in enumerate(DISPLAY + ["__total__"]):
        for j, f in enumerate(floor_order + ["__total__"]):
            if g == "__total__" and f == "__total__":
                n, fill = total, None
            elif g == "__total__":
                n, fill = floor_n[f], None
            elif f == "__total__":
                n, fill = group_n.get(g, 0), None
            else:
                n = matrix[(g, f)]
                fill = bin_colour(n) if n else None
            if fill:
                ax.add_patch(Rectangle((x0(j) + gap / 2, y0(i) + gap / 2), cell_w - gap, cell_h - gap,
                                       facecolor=fill, edgecolor="none"))
            if n:
                ax.text(x0(j) + cell_w / 2, y0(i) + cell_h / 2, f"{n:,}", ha="center", va="center",
                        fontsize=7.5 if fill else 7.5, color=fs.text_on(fill) if fill else fs.INK,
                        fontweight="bold" if fill is None else "normal")
    ax.plot([x0(n_c - 1) - sep / 2] * 2, [top, y0(n_r - 1) + cell_h], color=fs.MUTED, lw=0.5)
    ax.plot([left, x0(n_c - 1) + cell_w], [y0(n_r - 1) - sep / 2] * 2, color=fs.MUTED, lw=0.5)
    ky = y0(n_r - 1) + cell_h + 4.0
    ax.text(left - 1.5, ky + 1.6, "Points in a cell", ha="right", va="center", fontsize=fs.MIN_PT, color=fs.INK2)
    kw = 12.0
    for b, ((lo, hi), col) in enumerate(zip(BINS, fs.SEQ_BLUE)):
        kx = left + b * (kw + 1.2)
        ax.add_patch(Rectangle((kx, ky), kw, 3.2, facecolor=col, edgecolor="none"))
        ax.text(kx + kw / 2, ky + 1.6, f"{lo}–{hi}" if hi else f"{lo}+", ha="center", va="center",
                fontsize=fs.MIN_PT, color=fs.text_on(col))
    kx = left + len(BINS) * (kw + 1.2) + 1.0
    ax.text(kx, ky + 1.6, "blank: none", ha="left", va="center", fontsize=fs.MIN_PT, color=fs.INK2)
    if fs.smallest_font(fig) < fs.MIN_PT:
        raise RuntimeError("a font in F3.1 is below the minimum")
    fs.save(fig, GEN / "fig_points.pdf")


if __name__ == "__main__":
    sys.exit(main())
