# OntoSage — System Reference

**Technical reference for the OntoSage agentic-AI framework for smart buildings.** It covers the architecture and routing pipeline, how answers are grounded and evidenced, the compound-question reasoning added in version 2, the multi-tenant / multi-persona / multi-intent model, conversation memory, the admin portal, the operational surface (configuration, building swap, caches, clocks), the quality gates and measured results, and the known limitations — accurate as of 2026-10-08. How each capability arrived is in the changelog (§7).

**Where it stands.** Single-fact and multi-part questions are answered from the building's ontology, document registers, floor plans and live readings, with the evidence shown. **Compound, multi-criteria questions are the research frontier**: a pre-registered before/after evaluation found no statistically significant gain from version 2 (§9.4). The system is ready for supervised trials, not for unattended or open use.

**Measured, not claimed** (method and detail in §9):

- Hand-read sets of 60 unseen real questions: **65%** and **68%** acceptable (a correct answer, or an honest decline that is itself correct); no fabricated figure across six such sets.
- Compound questions, version 1 against version 2, 91 held-out questions: **13.6% → 15.9%** acceptable on the 44 answerable real ones (p = 1.00); one fabricated claim found.
- Automated: 15,157 tests pass in the clean-checkout state with no building active; CI passes on Python 3.10, 3.11 and 3.12; a 51-question regression gate holds on every run.

**For new AI sessions:** Read `CLAUDE.md` first (navigation index, debugging, current branch state), then this file for deep architecture. Do not commit or push without explicit user approval.

Two-line summary: A user types a question in plain English. OntoSage resolves follow-up references against conversation memory, classifies the intent, applies an ordered, audited routing contract, blends the user's stacked personas, routes to the right pipeline (SPARQL → SQL → analytics / forecasting, or deliberation, floor plan, capability triples, document registers, or one of the standalone lanes), and returns an answer with its evidence and a per-request audit trail — remembering the conversation across turns.

---

## 1. What it is

OntoSage is an open-source agentic-AI orchestration layer for one smart building at a time. It connects:

- An **ontology graph** (Brick Schema + BACnet in GraphDB, plus the OntoSage conversational vocabulary) — *what sensors, spaces, records and capabilities exist, and how they relate*
- A **time-series store** (MySQL today; pluggable to Postgres, Timescale, Cassandra, Influx and others) — *what readings they emit*. Every store holds time in UTC (§2.4b)
- **Document registers** — bookings, timetables, maintenance, incidents, assets, permits, cleaning, AV readiness and more, lifted into the graph as records and linked to the rooms and floors they describe
- **Floor plans** (PDF + AutoCAD DWG) — *what the building looks like and where rooms are*
- **Capability triples** — policies, amenities and contacts that are not sensors, authored in the ontology; long-form manuals stay in a document knowledge base

…and exposes a single HTTP `POST /chat` endpoint (plus an OpenAI-compatible `/v1/chat/completions` for chat front-ends) that returns natural-language answers, structured reports, exports or visualizations, each with its evidence.

The next major release (Onto-community) will support multiple simultaneous buildings. Today's release (v1) serves one building at a time, with the per-building infrastructure already in place as forward compatibility.

---

## 2. Architecture

### 2.1 Hub-and-spoke LangGraph

`orchestrator/workflow/` (a Python package post Phase 17) defines a LangGraph state machine. Every request flows through:

```
              POST /chat
                  │
                  ▼
          ┌───────────────┐
          │   dialogue    │  ← LLM classifies intent + extracts entities
          └───────┬───────┘
                  │  _route_from_dialogue (Python)
                  ▼
  ┌───────┬──────┬──────┬───────┬───────┬───────┬───────┬──────┐
  │       │      │      │       │       │       │       │      │
sparql  capability floor_plan spatial control maintenance export planner
  │      │       │       │       │       │       │       │
  ▼      ▼       ▼       ▼       ▼       ▼       ▼       ▼
  sql    ┕──────────────────┬───────────────────────────────┘
  │                         │
  ▼                         │
 analytics ───► visualization
  │
  ▼
 response  ← exit; formats final answer, persists conversation
```

Graph nodes register automatically from the intent registry (42 intents in the reference build; see §3), so a new lane needs no graph edit. The shared pipeline stages (dialogue, sparql, sql, analytics, response) and the downstream-only nodes (anomaly, report, document) are fixed because they are not one-to-one with any intent. The diagram shows the main path; the deliberation, events, register, reach and other lanes in §3 and §5.7–5.8 are standalone nodes reached through the routing contract (§4.0).

**Around the graph, two cross-cutting layers run every turn (Phase 21-22):**

- **Before `dialogue`** — *co-reference resolution* (Phase 22): a context-dependent follow-up such as *"and what about humidity there?"* is rewritten into a self-contained query (*"average humidity on floor 3"*) so intent classification, entity extraction, and SPARQL all resolve the reference. See §5.4.
- **After `response`** — *conversation memory* (Phase 21): the full state is persisted to Redis (count-bounded, no time-expiry by default) and a structured one-line summary of the turn is written to the Postgres `turn_memory` table. The next turn reads back recent messages, carries forward forecast/analytics artifacts, and injects older-turn summaries as long-term context. See §5.5.

### 2.2 Source layout (post Phase 17)

```
orchestrator/
├── workflow/                       # Phase 17 — was a single 3,220-line file
│   ├── __init__.py                 #   25 lines — re-exports WorkflowOrchestrator
│   ├── _orchestrator.py            # 3,012 lines — node implementations + _route_from_dialogue
│   ├── _graph.py                   #  187 lines — WorkflowGraphMixin._build_graph
│   └── _routing.py                 #  115 lines — WorkflowRoutingMixin (4 downstream routes)
├── intents/                        # Phase 6+13 — intent registry & YAML
│   ├── __init__.py
│   ├── registry.py                 # IntentDefinition, IntentRegistry, route_target_for()
│   └── intent_definitions.yaml     # 22 intents — single source of truth
├── agents/                         # one file per agent (17 agents)
│   ├── dialogue_agent.py           # LLM intent classification + entity extraction + co-reference rewrite (Phase 22)
│   ├── sparql_agent.py             # SPARQL generation + execution + ContextVar bctx (Phase 15A)
│   ├── sql_agent.py                # Time-series fetch
│   ├── analytics_agent.py          # Code-executor sandboxed analysis
│   ├── forecast_agent.py           # Phase 20 — multi-model time-series forecasting
│   ├── floor_plan_agent.py
│   ├── spatial_agent.py
│   ├── capability_agent.py
│   ├── report_agent.py
│   ├── anomaly_agent.py
│   ├── export_agent.py
│   ├── visualization_agent.py
│   ├── planner_agent.py
│   ├── control_agent.py
│   ├── maintenance_agent.py
│   ├── document_agent.py
│   └── verifier_agent.py
├── services/
│   ├── building_context.py         # Phase 10/11A — BuildingContextResolver
│   ├── building_registry.py        # Discovers input/<bldg>/building.yaml
│   ├── ttl_validator.py            # Phase 12B — TTL prefix/namespace consistency check
│   ├── ttl_uploader.py             # Phase 3 — idempotent TTL upload on startup (discovers bldg1_*.ttl glob)
│   ├── multi_intent_detector.py    # Phase 14 — compound-query decomposition
│   ├── turn_memory.py              # Phase 21 — TurnMemoryService (Postgres per-turn summaries + carry-forward)
│   ├── report_intake_service.py    # Phase 19 — fault/complaint/safety/feedback intake → user_reports table
│   ├── job_queue.py                # Async job queue (Redis-backed) for long-running tasks (GET /jobs/{id})
│   ├── semantic_router.py          # is_data_query/report/control/spatial routing helpers
│   ├── capability_graph_resolver.py # Answers capability questions from ontosage: triples
│   ├── capability_admin.py         # GUI/API authoring of capability triples (OCBV)
│   ├── floor_plan_pipeline.py      # PDF → manifest
│   ├── dwg_pipeline.py             # DWG → DXF → polygons
│   ├── floor_plan_registry.py      # Merge PDF + DWG manifests
│   ├── ontology_manager.py         # P0 — Admin CRUD for GraphDB: list/validate/upload/drop graphs, SPARQL select
│   ├── reindex_service.py          # P0 — Async Qdrant reindex job queue: start/status/list_jobs/_run
│   ├── sensor_ttl_generator.py     # P0 — Brick Turtle generator for sensor registration from CSV
│   ├── forecasting/                # Phase 20 — preprocessor, horizon_parser, model_selector,
│   │                               #   metrics, models/ (ARIMA, exp-smoothing, linear)
│   ├── adapters/                   # Storage backend abstraction
│   │   ├── registry.py             # Routes by ref:storedAt key → correct adapter
│   │   ├── mysql_adapter.py        # Wide sensor_data table (original abacws sensors)
│   │   └── mysql_narrow_adapter.py # P0 — per-modality (uuid, datetime, value) tables
│   ├── feeds/                      # V3 — FeedAdapter ABC + csv_drop + rest_poll + registry
│   ├── actuation/                  # V3 — ActuationDriver ABC + SimDriver + approval_store + registry
│   ├── rules_engine.py             # V3 — ECA rule engine (standing rules, Redis duration windows)
│   ├── concept_resolver.py         # V3 — HBCO lay-term → Brick class + recipe (Redis 24h cache)
│   ├── recipe_registry.py          # V3 — config/recipes.yaml + per-building overlay loader
│   ├── document_indexer.py         # V3 — indexes input/<bldg>/documents/ into Qdrant
│   ├── goal_planner.py             # V3 — mandate decomposition + three-tier capability report
│   ├── notification_service.py     # V3 — log/webhook/smtp dispatch from rules + conversation
│   ├── user_alert_store.py         # V3 — per-user conversational alert rules (Redis, 90-day TTL)
│   ├── user_preference_store.py    # V3 — per-user comfort preferences (Redis, 1-year TTL)
│   ├── input_validators.py         # V3 — schema validators for all per-building optional files
│   └── …
├── auth_manager.py                 # Argon2id + Redis sessions (see Known limitations §10.3)
├── middleware/rbac.py              # 6 roles × 22 permissions; require_permission() dependency
└── main.py                         # FastAPI app + lifespan + 70+ endpoints incl. 8 P0 admin endpoints

input/
├── building.yaml                   # REQUIRED — building_id, ontology_namespace, storage.databases
├── database_registry.yaml          # REQUIRED — all connection templates (53+ engines)
├── bldg1_abacws_metadata.ttl       # Original Abacws building metadata
├── bldg1_timeseries_extension.ttl  # P0 — 19 sensors across 7 modalities with TimeseriesReference triples
├── bldg1_security_lighting_extension.ttl  # P0 — lighting systems, CCTV, alarm zones, 293 triples
├── *.dwg, *.pdf                    # Floor plans (DWG for geometry; PDF for display)
├── <id>_capabilities.ttl           # Capability TRIPLES (ontosage:Amenity/KnowledgeTopic)
├── intents.yaml                    # Per-building intent overlay
├── personas/                       # Per-building persona YAML files
├── feeds.yaml                      # V3 — live feed specs
├── rules.yaml                      # V3 — ECA alert rules
├── channels.yaml                   # V3 — notification dispatch
├── benchmarks.csv                  # V3 — peer benchmark percentiles
├── concepts.ttl                    # V3 — HBCO local vocab overlay
└── documents/                      # V3 — policy/manual KB (indexed into Qdrant)

data/mysql-init/
├── init.sql                        # Legacy — creates abacws DB (deprecated; live system uses sensordb)
└── create_narrow_timeseries_tables.sql  # P0 — 7 narrow (uuid, datetime, value) tables in sensordb

frontend/src/
├── pages/AdminPortal.js            # P0 — React admin portal (10 tabs)
├── pages/Health.js                 # Updated — shows GraphDB, Qdrant, Ollama (removed stale entries)
└── components/TopNav.js            # Updated — /admin link

shared/
├── config.py                       # Settings (Pydantic v2); secrets masked via repr=False (Phase 21);
│                                    #   MULTI_INTENT_MIN_LENGTH=50, COREFERENCE_REWRITE_ENABLED, STRICT_SECRETS
├── models.py                       # ConversationState, ChatRequest (with personas: List[str] Phase 14A)
├── persona_registry.py             # PersonaPriors + get_blended_priors() (Phase 14A)
├── persona_loader.py               # YAML overlays from input/_defaults/personas/ + input/<bldg>/personas/
├── pipeline_context.py             # Typed view over intermediate_results
└── floor_plan_config.py            # Per-building DWG/PDF settings

input/
├── _defaults/                      # Phase 11C — operator-editable defaults
│   ├── intents.yaml                # (optional override of orchestrator/intents/intent_definitions.yaml)
│   └── personas/                   # (optional override of shipped persona priors)
├── bldg1/                          # The ACTIVE building's data (one at a time)
│   ├── building.yaml               # building_id, name, ontology_namespace, actuation block
│   ├── <id>_capabilities.ttl       # capability TRIPLES (amenities, policies, how-tos)
│   ├── intents.yaml                # per-building intent overlay
│   ├── personas/                   # per-building persona overlay
│   ├── feeds.yaml                  # V3 — external feed specs (csv_drop / rest_poll); absence = silently skipped
│   ├── recipes.yaml                # V3 — analytic recipe overrides (optional; merged with config/recipes.yaml)
│   ├── rules.yaml                  # V3 — ECA operator rules; absence = engine idle
│   ├── channels.yaml               # V3 — notification dispatch channels (log / webhook / smtp)
│   ├── benchmarks.csv              # V3 — peer/standard percentiles for this building segment
│   ├── concepts.ttl                # V3 — per-building HBCO vocab overlay ("the fishbowl" → Room)
│   ├── documents/                  # V3 — policy/manual docs indexed into Qdrant documents_<bldg>
│   └── *.ttl, *.dwg, *.pdf
└── bldg1_*.ttl                     # legacy root-level TTL layout (still supported)

scripts/
├── new_building.py                 # A folder, .env and compose file for a building of your own
├── read_back.py                    # What OntoSage reads in a building's files, and what it cannot use
├── load_readings.py                # Exported readings (CSV, Excel) into the building's own database
├── use_building.py                 # Which building is active: puts one away, takes another out
├── swap_building.py                # Phase 12C — earlier swap CLI; validates all optional configs
├── onboard_building.py             # Legacy onboarding + V3 --scaffold flag (copies input/_templates)
├── corpus_replay.py                # V3 — stratified 240q replay (40/level); LLM-graded pass rate
└── survey_live_test.py             # 95-query regression survey

tests/                              # the automated test suite and its gates; see §9
├── fixtures/buildings/bldg2/       # Phase 12A — fixture for multi-tenant tests
├── test_admin_ontology_endpoints.py # P0 — 13 admin endpoint tests
├── test_auth_manager.py             # P0 round 2 — 7 tests (login lockout, delete_user cleanup, default role)
└── …                               # 18 test files in CI

.github/workflows/ci.yml            # Phase 16C+ → P0 — runs full deterministic suite (3.10/3.11/3.12)
```

### 2.3 Storage layer

| Store | Port | Purpose |
|---|---|---|
| **GraphDB** | 7200 | RDF ontology (Brick/BACnet TTL). Used by SPARQL agent. |
| **MySQL** | 3306 | Time-series sensor readings, keyed by UUID. Wide `sensor_data` (UUID-per-column) for the original sensors; **narrow per-modality tables** `(uuid, datetime, value)` for energy/occupancy/water/noise/IAQ/light/equipment (`type: mysql_narrow` in `input/database_registry.yaml`). |
| **PostgreSQL** | 5433 | User accounts + Argon2id hashes + RBAC; `turn_memory` (per-turn conversation summaries, Phase 21); `user_reports` (fault/complaint intake, Phase 19). |
| **Redis** | 6379 | Conversation state (`conversation:<id>` — **no time-expiry by default**, count-bounded to `CONVERSATION_MAX_MESSAGES`; Phase 21), response cache (`resp_cache:*`: `RESPONSE_CACHE_TTL`, an hour; `RESPONSE_CACHE_READINGS_TTL`, a minute, for an answer that rests on readings or asks about now; an alert, a report or a saved preference is never answered from it), session salt (see §10.3). |
| **Qdrant** | 6333 | `floor_plans` (room vectors + geometry payload), `documents_<bldg>` (uploaded-manual chunks), `user_memory`. (Capabilities are ontology triples, not vectors.) |
| **MongoDB** | 27017 | Full chat-history transcripts (OpenWebUI). |
| **rag-service** | 8001 | Semantic fallback for empty SPARQL results. |
| **code-executor** | 8002 | Sandboxed Python for analytics agent. |

> **Canonical data rule.** `input/` holds metadata/config only. Sensor time-series **belong in a
> database**, referenced from the ontology via
> `ref:hasExternalReference → ref:TimeseriesReference (ref:hasTimeseriesId + ref:storedAt)`. Raw
> CSV sensor readings in `input/` are deprecated. To add a source, declare the Brick point(s) in an
> `input/*.ttl` (the startup loader ingests it idempotently into a per-file named graph), register
> the narrow table in `input/database_registry.yaml`, and load readings keyed by UUID — one command:
> `scripts/onboard_data_source.py`. Full guide: [docs/ADDING_A_DATA_SOURCE.md](docs/ADDING_A_DATA_SOURCE.md).

> **Not everything a building knows is a reading.** Cleaning rotas, permits, incidents,
> department contacts, timetabled sessions and asset commissioning data are DOCUMENTS, and a
> document can only be quoted. A **record document** is a Markdown file with a typed table that
> OntoSage lifts into RDF, so the same content is counted, filtered and joined by SPARQL. A
> register is three files and no code: a mapping, the document, and a class in Module R of the
> schema. bldg1 holds 34 register classes and 1,424 records this way. Full guide:
> [docs/RECORD_DOCUMENTS.md](docs/RECORD_DOCUMENTS.md).

> **A readiness check** joins those registers at a useful moment: before a session, for
> one room, with a source and a date on every line and the unassessed parts listed as
> prominently as the assessed ones. Available on demand in chat, and dispatchable ahead
> of each timetabled session through the existing notification channels (off by default).
> Full guide: [docs/READINESS_CHECKS.md](docs/READINESS_CHECKS.md).

### 2.4 LLM / embedding provider

The language model is chosen on the console's **AI & Models** page, which writes `MODEL_PROVIDER` and the
settings under it. [docs/MODELS.md](docs/MODELS.md) is the guide, with how the models we tried did.

- `hosted` → any service that speaks the OpenAI protocol: a server of your own or a company's. A server generates a few requests at once and queues the rest, so the client deadline includes queue time (default 660 s) and the number of requests in flight is set to what the server works on together. A short reachability probe refuses a dead link in seconds instead of queueing into it. A call made during an outage younger than a minute waits it out once; after that the **stand-in** answers (`SAVED_MODEL_STAND_IN`), and without one the reply says that the model, not the building's records, is the problem.
- `local` → Ollama's own protocol (default `gpt-oss:20b`, which sits entirely on a 16 GB GPU; CPU works, roughly six times slower).
- `openai` and `cloud` → older values for the OpenAI API and Ollama Cloud, kept working.

Embedding: `EMBEDDING_PROVIDER` independently selects `openai` (1536-d `text-embedding-3-small`) or
`local` (1024-d `BAAI/bge-large-en-v1.5`, baked into the image and run fully offline —
`HF_HUB_OFFLINE=1`, so it can never be silently fetched or swapped at runtime).

**The model settles its own numbers, not a config constant.** Both the vector width and the document
retrieval floor derive from the loaded model (`shared/config.py` → `dimension_for_model`,
`document_score_floor`; once resident the local model is asked directly via
`get_sentence_embedding_dimension()`). The previous code branched on *provider name* and applied a
floor calibrated for 384-d MiniLM to a 1024-d model — a floor tuned for a model that is not running
is worse than no floor. The `EMBEDDING_DIMENSION_*` settings are kept only as a fallback for an
unrecognised model, and a disagreement is logged rather than followed silently.

**Boot-time consistency sweep.** Vectors of different widths cannot be compared, and a failed
similarity search returns no rows rather than raising — so a stale collection left by an earlier
model is silent until a user gets an empty answer. `services/embedding_consistency.py` runs once in
the lifespan, *enumerating whatever Qdrant collections exist* (never a fixed name list, so a building
onboarded tomorrow is covered), drops any derived collection built at a mismatched width so its owner
rebuilds it at the right one, and *reports but never deletes* an irreplaceable store like
`user_memory`. It fails open, so Qdrant being briefly unavailable cannot block startup.

### 2.4b Clocks, units and media

**Every store is UTC, and every comparison is made in UTC.** Database sessions are pinned to UTC when they open, because a timestamp column read through a session in some other zone looks local and silently shifts every window by an hour in summer. Answers convert to the building's local time only for display. A word that names a day — *yesterday*, *this week* — means the **local calendar day**, whose bounds are then converted to UTC for the query; it does not mean the last 24 hours.

**Units are never mixed.** Readings that arrive in different units are not combined into one figure, and the answer says how many were left out. A comparison between a measured value and a declared one is refused when both sides declare a unit and the units differ (a declared figure with no unit, such as a seat count, is compared as a plain number).

**Media are never mixed.** Brick files water-temperature sensors under temperature sensors, so a naive average of "temperature" pooled boiler and chiller circuits (71 °C, 7 °C) with room air. The rule is *do not mix media*, not *never read water*: asking for the heat-pump loop returns the water.

**Amounts add, levels average.** A quantity that is an amount (people, energy) is totalled across the spaces in a group; a level (temperature, CO₂) is averaged. The distinction is taken from the quantity, never from how the question is worded.

---

## 2.5 V3 — Corpus-Driven Capability Extensions (2026-06-11)

V3 was derived from a 5,604-question corpus (corpus analysis in `paper/Survey analysis and results/`). It added seven new service layers, all config-driven so adding a new building = dropping files, no code edits.

| Layer | Service | Per-building file | What it enables |
|---|---|---|---|
| **HBCO** | `concept_resolver.py` | `concepts.ttl` (overlay) | Lay terms → Brick class + recipe; 69 concepts mined from corpus |
| **Recipes** | `recipe_registry.py` | `recipes.yaml` (overlay) | 38 analytic recipes (threshold/range/aggregate/trend/benchmark/estimate) |
| **Live feeds** | `feeds/registry.py` | `feeds.yaml` | csv_drop + rest_poll adapters; auto-registers Brick points in GraphDB |
| **Document KB** | `document_indexer.py` | `documents/` | Policy/manual KB indexed into Qdrant; cited in capability answers |
| **ECA rules** | `rules_engine.py` | `rules.yaml` | Standing event-condition-action rules with Redis duration windows |
| **Actuation** | `actuation/registry.py` | `building.yaml` actuation block | SimDriver (log-only) + approval workflow; `control:write` RBAC gate |
| **Goal planner** | `goal_planner.py` | `config/goals.yaml` | Mandate decomposition → KPI questions → three-tier honest capability report |
| **Notifications** | `notification_service.py` | `channels.yaml` | Rules + conversation dispatch through log / webhook / smtp |
| **Validators** | `input_validators.py` | — | Schema-validates all optional files at swap/startup; bad optional = WARNING not crash |

**Answerability improvement** (projected from corpus master table):

| After phase | Fully answerable | % of non-GK |
|---|---|---|
| Baseline (Phase 22) | 786 | 16.2% |
| B — metadata + doc KB | 822 | 17.0% |
| C — live streams floors 0-4 | 904 | 18.7% |
| D — external feeds (weather/calendar/tariff) | 978 | 20.2% |
| E — sensor modality expansion (occupancy/energy/IAQ/noise/light/water) | 2,437 | **50.3%** |
| G — guarded actuation + goal planner | 2,930 | **60.5%** |

Run `python scripts/corpus_replay.py --sample 240` on the live stack to measure actual post-V3 numbers.

**V3 new intents** (added to `intent_definitions.yaml`):
`alert_mgmt`, `automation_capability`, `preference_management`, `wayfinding` (spatial sub-type),
`report_intake` family extended, `planner` extended with goal-mandate detection.

---

## 3. The intents

The reference build registers **42 intents**, defined declaratively in the intent registry (a per-building overlay can add more, such as the bldg1 lab-booking intent). Each has a name, a description with examples, a pipeline group (`data` | `standalone` | `meta`), an optional route target, an optional node method and optional aliases.

| Intent | Pipeline group | Default route | Node method |
|---|---|---|---|
| `general` | meta | response | — (shared infra) |
| `greeting` | meta | response | — |
| `clarification` | meta | response | — |
| `planner` | meta | planner | `_planner_node` |
| `metadata` | data | sparql | — |
| `discovery` | data | sparql | — |
| `sensor_data` | data | sparql | — |
| `analytics` | data | sparql | — |
| `compare` (alias `comparison`) | data | sparql | — |
| `trend` | data | sparql | — |
| `recommend` | data | sparql | — |
| `anomaly` | data | sparql | — (downstream node: `_anomaly_node`) |
| `report` | data | **planner** (override) | — (downstream node: `_report_node`) |
| `export` | data | **export** (override) | `_export_node` |
| `compliance` | data | sparql | — |
| `visualization` | data | **visualization** (override) | `_visualization_node` |
| `floor_plan` | standalone | floor_plan | `_floor_plan_node` |
| `spatial_query` | standalone | spatial_query | `_spatial_query_node` |
| `capability` | standalone | capability | `_capability_node` |
| `control` | standalone | control | `_control_node` |
| `maintenance` | standalone | maintenance | `_maintenance_node` |
| `lab_booking` | standalone (bldg1 overlay) | (no node → safety net) | — |

An intent's route is its explicit route target if it declares one; otherwise the default for its group (`data` → the SPARQL pipeline, `standalone` → a node of the intent's own name, `meta` → the response stage).

**Lanes added since the table above was first drawn.** Those marked *internal* are never chosen by the language model: a deterministic routing rule sends a question there, and the classifier is told not to.

| Intent | Group | What it answers |
|---|---|---|
| `deliberate` | standalone | Multi-constraint recommendation and ranking of spaces over live or forecast data; with version 2, over any facet of the building (§5.7–5.8) |
| `events` | standalone | Bookings and reservations, work orders and tickets, entrance footfall — read from the building's interval records: "is the boardroom free at 3pm?", "how many open work orders?" |
| `observability` | standalone | The system's *own reach*: "can you measure formaldehyde in 5.01?", "what can you measure here?" — answered from a coverage matrix, never from prose |
| `readiness_check` | standalone | Whether a space is ready for something about to happen. Every line carries a source and a date, and what is *not* known is listed as prominently as what is: a room with nothing recorded against it is not a room in good condition |
| `diagnosis` | standalone | Indirect why-questions about a past condition; assembles series statistics, anomaly episodes and reports and offers ranked candidate explanations in correlation language |
| `asset_state` | standalone | The working state of a non-sensor asset or service, plus cleaning and service schedules and planned closures |
| `register` | standalone | Compliance-register questions answered from dated check records: what is overdue, what is due, when something was last tested |
| `alert` | standalone | Personal threshold alerts: create, list, delete |
| `preference_management` | standalone | A user's stated, recalled or deleted comfort preferences |
| `automation_capability` | standalone | Whether the building *can* automatically perform an action |
| `complaint`, `feedback`, `safety_report`, `suggestion` | standalone | Report intake: stored with a tracking id (a safety report is prioritised urgent) |
| `self_description` | meta | What OntoSage is and can do, composed from live configuration |
| `comfort_history` | standalone, *internal* | "When was this room last comfortable?" — an honest decline, because no register records when a space was last compliant |
| `fact_conflict` | standalone, *internal* | Which of two stated facts is right: scans the building's own documents and ontology for a fact stated with more than one value, names every value and where it was found, and declines to pick one |
| `privacy_refusal` | standalone, *internal* | Questions that would identify or track an individual, or bypass access policy — answered with the standing policy and an aggregate alternative |
| `scope_boundary` | standalone, *internal* | Requests that are not about this building and that the assistant cannot ground: a weather forecast, an investment decision, trivia, coding help |
| `general_guidance` | standalone, *internal* | General building-knowledge questions that need no data from this building ("what does a delta-T mean?"), labelled as not coming from its records; never reads a sensor |
| `session_recall` | standalone, *internal* | The conversation itself: what the user said earlier, and the evidence behind the previous answer. In a fresh conversation it says there is nothing to recall |


**Forecasting (Phase 20):** the `trend` intent flows through `sparql → sql → analytics`. When the query also carries forecast/predict keywords (e.g. *"predict CO₂ for next week"*), the analytics stage hands the fetched series to the **`ForecastAgent`** (`agents/forecast_agent.py`), which preprocesses, auto-selects a model (ARIMA / exponential-smoothing / linear), parses the horizon, computes accuracy metrics (RMSE/R²), and writes `forecast_result` for visualization. See §5.6.

---

## 3.5 Stakeholder Question Guide — What data is needed?

Every question is answerable when the right data is attached. This guide maps question types to the required data sources.

### Questions answered from Brick TTL alone (SPARQL, no time-series)

| Question example | Intent | Required |
|---|---|---|
| "How many sensors are on floor 3?" | `metadata` | Brick TTL in GraphDB |
| "What types of equipment does the building have?" | `discovery` | Brick TTL |
| "What zones does floor 2 have?" | `metadata` | Brick TTL |
| "How many CCTV cameras are there?" | `metadata` | `bldg1_security_lighting_extension.ttl` |
| "Is there motion sensing on floor 3?" | `discovery` | `bldg1_security_lighting_extension.ttl` |

### Questions that need time-series data (TTL + MySQL)

| Question example | Intent | TTL required | MySQL table |
|---|---|---|---|
| "Current temperature in zone 5.28?" | `sensor_data` | `bldg1_abacws_metadata.ttl` | `sensor_data` (wide) |
| "Average humidity on floor 4 last week?" | `analytics` | Same | Same |
| "CO2 trend for the past month" | `trend` | Brick TTL with UUID | `sensor_data` or `iaq_data` |
| "Predict energy consumption next week" | `trend` + forecast | Timeseries TTL | `energy_data` |
| "Any unusual temperature readings?" | `anomaly` | Brick TTL | `sensor_data` |
| "Compare floor 3 vs floor 4 energy" | `compare` | Both floor sensors in TTL | `energy_data` |
| "Plot occupancy over 30 days" | `visualization` | Occupancy TTL | `occupancy_data` |
| "Export IAQ data as CSV" | `export` | IAQ TTL | `iaq_data` |
| "How many people are on floor 3?" | `sensor_data` | Occupancy TTL | `occupancy_data` |
| "Energy consumption today?" | `analytics` | Energy meter TTL | `energy_data` |
| "Is CO2 in meeting rooms compliant?" | `compliance` | IAQ TTL + `rules.yaml` | `iaq_data` |
| "Water usage this week?" | `analytics` | Water TTL | `water_data` |
| "Is it too noisy for studying?" | `analytics` | Noise TTL | `noise_data` |
| "Is the AHU operating normally?" | `analytics` | Equipment TTL | `equipment_data` |

### Questions answered from floor plans (DWG/PDF)

| Question example | Intent | Required |
|---|---|---|
| "Show me floor 3 layout" | `floor_plan` | PDF or DWG in `input/` |
| "How many rooms on floor 2?" | `spatial_query` | DWG geometry |
| "What is the total floor area?" | `spatial_query` | DWG geometry |
| "Which rooms are adjacent to room 3.01?" | `spatial_query` | DWG polygon data |
| "What is the area of floor 1?" | `spatial_query` | DWG — returns 3,008.5 m² for bldg1 |

### Questions answered from capability triples (see §8.5)

| Question example | Intent | Answered from |
|---|---|---|
| "Where is the lift?" | `capability` | `ontosage:Amenity` triple |
| "Is there a prayer room?" | `capability` | `ontosage:Amenity` triple |
| "What is the wifi / GDPR policy?" | `capability` | `ontosage:KnowledgeTopic` triple (`answerText`) |
| "Is the building wheelchair accessible?" | `capability` | `ontosage:Amenity` triple |
| "What are the fire evacuation procedures?" | `capability` | uploaded `documents/fire_safety.md` (long-form) |

### Questions that store a report (no data query — just writes to Postgres)

| Question example | Intent | What happens |
|---|---|---|
| "The toilet is broken on floor 2" | `maintenance` | Stored in `user_reports` as HIGH priority, tracking ID returned |
| "There is a gas smell near the lab" | `safety_report` | Stored as URGENT, triage views in pgAdmin |
| "The canteen was too cold yesterday" | `complaint` | Stored as NORMAL priority |
| "Suggestion: add more recycling bins" | `suggestion` | Stored with persona stamp |

### Questions requiring external feeds (`feeds.yaml`)

| Question example | Required feed |
|---|---|
| "What is the outside air temperature?" | `outside_weather_temp` (Open-Meteo rest_poll) |
| "Is there a meeting room available now?" | Calendar feed |
| "What is the current electricity tariff?" | Tariff feed |

### What OntoSage will not do

| Request | Why |
|---|---|
| "Turn off the lights on floor 3" | `control` intent declines — `actuation.driver=sim` (log-only); would require `driver=real` and `control:write` permission |
| "Email the report to the team" | External action — not modelled |
| "What is the capital of France?" | Out of scope — scope redirect returned |

### By stakeholder

| Stakeholder | Primary intents | Minimum data |
|---|---|---|
| **Facility Manager** | sensor_data, analytics, trend, anomaly, maintenance, floor_plan, recommend | Brick TTL + time-series + DWG files |
| **Sustainability Officer** | analytics (energy), compare, trend, compliance, recommend | Energy/IAQ TTL + `energy_data` + `iaq_data` |
| **Researcher** | metadata, discovery, analytics, export, trend | Brick TTL + relevant narrow tables |
| **Safety Officer** | anomaly, compliance, capability (fire safety), report_intake | Brick TTL + `documents/fire_safety.md` + `rules.yaml` |
| **General User / Student** | discovery, capability, floor_plan, spatial_query | Brick TTL + DWG/PDF files |
| **Admin** | All of the above + Admin portal | Everything + `system:admin` role |

---

## 4. The routing pipeline

### 4.0 The routing contract

Deterministic intent corrections used to live as inline overrides accreted one bug-fix at a time inside the dialogue agent. They now live in **one ordered, tested, building-agnostic contract of 76 rules in three stages**:

* **Parse stage — 68 rules**, applied while the model's classification is read. Each maps a *question shape* to the intent the pipeline can actually ground: count words, comparison words, modal-automation phrasing, report statements, an emergency stated with a request for action, "can you measure…", a question about the assistant's own previous answer, and so on.
* **Post stage — 2 rules**, applied after the classification is settled, to correct a result that a later fact contradicts.
* **Concept stage — 6 rules**, applied once the question's concepts — the quantities, places and record kinds it names — are resolved, for decisions that need them. The version-2 escalation to the deliberation lane (§5.8) is the last of these.

How the contract behaves:

* **A rule overrides only *from* the intents it names**, so a confident, correct classification is never stomped.
* **Order is the contract.** Every rule runs in sequence and each sees the intent as the earlier ones rewrote it, so the last rule to fire wins: a corrective rule goes *after* the one it corrects. The exact sequence is pinned by a test, so a reordering has to be deliberate.
* **Building-agnostic by test.** The rules key on English phrasing only; a scan fails if a building name, namespace or zone id ever appears.
* **Audited.** Every applied rule is logged and recorded in the turn's route decision, which is also what shows a reader of the logs whether a turn was sent to a lane by the contract or by the classifier.
* **A cached classification cannot outlive a rule change.** Routing decisions are cached for reuse; the cache key includes a fingerprint of the contract's own text, so editing a rule retires every cached decision the next time the service starts.

Add or change a routing rule **in the contract** — never as a new inline override in the dialogue agent.

### 4.1 Decision flow

```
LLM dialogue_agent classifies intent
            │
            ▼
routing_contract.apply_contract(stage="parse" | "post")
            │
            ▼
_route_from_dialogue (workflow/_orchestrator.py)
            │
   ┌────────┴────────────────────────┐
   │ Contextual overrides (4)        │
   │  1. floor_plan ↔ comparison     │
   │     (compare+data keywords)     │
   │  2. floor_plan keyword detect   │
   │     (when not in data intents)  │
   │  3. discovery + spatial words   │
   │     → sparql (not response)     │
   │  4. analytics-family +          │
   │     cached data → analytics     │
   └────────┬────────────────────────┘
            │
            ▼
   registry.route_target_for(intent)
            │
            ▼
   Phase 10G safety net:
   if target not in registered nodes →
     "response" + polite dialogue_response
            │
            ▼
   LangGraph dispatches to the node
            │
            ▼
   Per-turn state.intermediate_results["route_decision"] =
     { intent_from_dialogue, intent_after_overrides,
       overrides_applied, final_node, decision_source }
```

### 4.2 Routing diagnostics (Phase 13A)

Every routing decision writes a structured record to `state.intermediate_results["route_decision"]`:

```python
{
    "intent_from_dialogue": "floor_plan",
    "intent_after_overrides": "comparison",
    "overrides_applied": ["floor_plan_to_comparison_keywords"],
    "final_node": "sparql",
    "decision_source": "override",   # 'registry' | 'override' | 'fallback'
}
```

Inspect via the saved Redis state or via `tests/test_routing_accuracy.py` (29 canonical cases that pin the contract).

### 4.2b Grounding: what stops a fabricated answer (BUG-103)

A conversational layer over a building will always be *asked* about things the building does
not have. Two independent paths used to answer those questions with real-but-unrelated
content, phrased as if it were the answer. Both are now gated, building-agnostically.

**1. Named referents — `services/referent_resolver.py`.** Before the SPARQL→SQL→analytics
cascade can attribute some other sensor's readings to a thing the user named, the referent is
validated against the *active* building's graph:

| Referent kind | Example | How it is validated |
|---|---|---|
| zone / room / sensor id | "Zone 99.99" | dotted id or `zone\|room\|space <id>` present in the namespace |
| floor | "floor 42" | an entity matching `floor` + that number |
| named space / amenity | "the west wing", "swimming pool" | modifier + generic space head noun, both on one entity |
| equipment | "chiller 7", "EV chargers" | equipment noun (+ number) in a URI, label, or class |
| measurand | "methane concentration" | any sensor class or label measuring that quantity |

Detection uses **English structure only** — never a building's vocabulary — and validation
runs against that building's own triples, so a new building works unchanged. The gate is
precision-first (an unnamed or broad query passes straight through) and **fails open**: if
GraphDB is unreachable the query proceeds exactly as it did before the gate existed.

**2. Retrieved passages — `services/grounding_guard.py`.** Vector similarity alone is not
grounding. A cosine floor calibrated for one embedding model lets generic building prose clear
it for *any* question under another model, which is how an HVAC CO₂ table came to "answer" a
question about pH. The guard requires a retrieved passage to actually *mention* what was asked
about — matched on the passage text **or** the document name, and on **distinctive** terms
(question terms minus vocabulary every building question shares, like *temperature*, *floor*,
*water*). It is applied to both capability sources: uploaded documents and ontology
`Amenity`/`KnowledgeTopic` triples. Being lexical, it needs no per-model tuning.

**3. Refusals are actionable.** Every honest "I don't have that" ends with the concrete step
that would make the question answerable — upload a TTL describing the entity, give its sensors
`ref:hasTimeseriesId` + `ref:storedAt`, register the database, or add an `ontosage:Amenity` —
which is the connect-data → get-answers contract expressed in the answer itself.

**Measuring it.** `scripts/honesty_sweep.py` fires a battery of absent-referent questions at a
live stack and grades every answer, per building. On bldg1 it moved honest answers from 4/18 to
12/18 with **zero** fabricated measurements remaining, while wifi, lift-location, live zone
readings and building metrics all continued to answer normally.

### 4.2c Grounding, continued — the rest of the honesty subsystem

The grounding guard above stops an *unrelated passage* being dressed up as an answer. Three more
guards, each building-agnostic, close the remaining ways a plausible-but-wrong answer could slip out:

**Referent existence gate — and its deliberate asymmetry.** Before any fallback can attribute one
sensor's readings to a place the building lacks, the named referent is checked against the active
building's graph (`services/referent_resolver.py` → `detect_typed_referent` for floors, spaces,
equipment and measurands; `capability_agent._absent_referent_decline` guards the metadata/capability
door the sparql gate never sees). The gate's failure handling is intentionally **asymmetric**: a
question that names *nothing* fails **open** (there is nothing to fabricate about), but once a
referent is named and the existence check cannot complete — a timeout under load, a degraded GraphDB
— it fails **closed**, returning an honest "I couldn't verify that — ask again" rather than letting
the query proceed into the fabricating fallback. Failing open on a legitimate question loses one
answer; failing open on an existence check produces a confident fabrication, so the two are handled
differently (BUG-136).

**Plausibility guard.** A comparative verdict — "very strong", "high", "too warm" — is a claim the
value was compared against something. When a reading cannot be that quantity in *any* unit it is
normally reported in (a "wind speed" of 8308 is not m/s, km/h, mph or knots), `services/plausibility.py`
strips the verdict and reports the raw number with a note that its scaling needs checking. The
ranges are physical facts keyed on measurand words from Brick classes, so the same guard serves
every building; years and clock times are excluded so a timestamp is never mistaken for a reading.

**Missing-fact caveat.** Being *about* the subject is not the same as *answering* the question. A
service-history question can match a topic that discusses the equipment yet contains no date;
`grounding_guard.missing_fact_caveat` prefixes such an answer with "I don't hold a specific date for
this — here is the related information I do have", turning a misleading reply into an honest partial
one. It is silent when the question asks for no particular kind of fact, so it never becomes noise.

**Self-description is settled first.** "What is OntoSage / what can you do / how do you work" is
resolved at the very top of intent detection, before the capability probe and before the LLM sees
it. Left downstream, such a question matched a building document that happened to mention the name
(an answer that exists on exactly one building) or fell through to the open-domain answerer, which
claimed to be "a large language model." It is now answered from live configuration — the intent
registry, the schema's grounding-source types, the connected building's own figures — described as a
building-agnostic framework, so it is correct on every building including one with no data yet
(`services/self_description.py`, `_self_description_node`).

### 4.3 Smart Python ↔ Agent split

The user asked "should routing be in Python or by the agent?" The answer is **both, layered**:

- **LLM dialogue_agent** picks the *intent label* (context-aware, persona-informed via Phase 16B)
- **Python `_route_from_dialogue`** turns the label into a *graph node* (deterministic, audit-logged)
- **4 contextual overrides** catch known LLM weak spots (floor_plan/compare confusion, etc.)
- **Safety net** prevents YAML-added intents without nodes from crashing LangGraph

This gives the smartness of LLM classification with the determinism and observability of Python routing.

### 4.4 Evidence, provenance and typed absence

Grounding (§4.2b–c) stops a wrong answer from being produced. This section is about letting a reader check a right one.

**The evidence record.** Every turn assembles a record of what it used: which lane answered, which sources contributed (the building model, a named database, a register, a sensor reading), what kind of authority led (an authoritative record, a measurement, a derived figure), the time of the newest evidence and the time of retrieval. The reader sees it as a collapsible *How I know this* panel under the answer, with sources named in plain words ("Building model", "Database1 Floors04", "Sensor reading") and never as a bare UUID or IRI, plus a one-line sources footer. A figure-bearing answer from the deliberation lane carries its own richer evidence table and does not get a second panel.

**Authority tiers and disagreement.** When two sources state different values, an authoritative record outranks a measurement for the facts it states. Two authoritative claims that differ, with no declared ordering — one superseding the other, or effective-from dates that *every* claim states — are reported as **unresolved**, never settled by which arrived first. A disagreement present in the turn is disclosed in the answer itself.

**Spatial adequacy.** Whether a reading really describes the space asked about is graded, and "not yet graded" is kept distinct from "graded, and there is none". Conflating the two had labelled every record as graded-and-empty.

**Typed absence.** The response envelope reports whether the turn's machinery ran, and the lanes that know why they came back empty say which of four kinds of nothing it was: the building has no such thing; it has it but not for the period asked; the system could not retrieve it just now; or the asker is not permitted to see it. A decline no lane typed is marked as such by the turn's kind (below): `did_not_answer`, not established.

**The kind of answer.** Each finished turn is also given one kind, decided once from facts the turn already recorded (`services/answer_kind.py`): `answered`, `answered_in_part`, `needs_a_choice`, `not_permitted`, `not_in_model`, `no_rows_in_window` or `did_not_answer`, with a flag saying whether a refusal is **established**. A refusal is established when a recorded fact stands behind it: the referent gate did not find the place, a lane classified the nothing, a policy refused. A refusal with none of those is a lookup that came back empty, which is not the same as the building not holding the thing. The kind is returned as `ontosage_answer_kind` on `/v1` and as `answer_kind` on `/chat` and the websocket; it changes no answer text, and it is absent on a cache hit.

**Provenance questions.** "How do you know that?" is answered from the evidence record of the previous answer. In a conversation with no previous answer it says so, rather than inventing one.

**Sampling honesty.** A turn that contains no figure carries no sampling note, and its sources footer cites no reading source — a note about sampled readings under an answer that quotes none cites sensing systems the turn never used.

### 4.5 Follow-ups that point backwards

Follow-ups that *supply* a value ("room 5.01", "last week") were always easy. The ones that *point at the previous reply* needed a dedicated stage. A set of deterministic resolvers runs before the follow-up gate and handles:

- an ordinal into the reply's list — "the second one";
- "that report" — the report id the reply issued, which then routes to a status lookup;
- "it" and "there" — the reply's only room, passed on as the plain room token;
- "I'm in room X" — the previous *nearest…* question, asked again from there;
- "the two" — the user's two rooms;
- and, when the reply named several candidates, a question asking which.

Questions about the assistant's own previous answer — "what did you just say?", "how do you know that?" — go to session recall. A co-reference rewrite is checked so that it cannot replace a room the user named with a different one.

### 4.6 Answering by tool calls (`AGENT_FIRST_ENABLED`, `SECOND_ATTEMPT_ENABLED`, both off by default)

A model that calls lookup tools until it can answer, in two places. **First:** for the lanes named in `AGENT_FIRST_LANES` it is asked before the lane, and the lane answers when it does not. **Second:** when a turn's kind (§4.4) is `did_not_answer` and not established, the response step makes one more attempt with it. Code: `orchestrator/services/agent/`.

| Part | What it does |
|---|---|
| `catalogue.py` | The building's places and points, read from the graph once and kept: names as people write them, part-of links whichever way they were modelled, a room and its twin zone as one place, each store's authority, and the physical range of what each point measures |
| `registers.py` | Every record of every register, read once, so a record is found by its name before anyone guesses a register |
| `readings.py` | Averages, highs, lows, counts and slices computed in the store, never by loading rows |
| `metered.py` | What a meter counted: energy and volume are summed, power and flow multiplied by the time between readings, a running total read as last less first |
| `toolbox.py` | The lookups (26 on 28 December 2026, `TOOL_NAMES`; `TOOL_SPECS` is the list). Readings: `read_now`, `read_period`, `compare`, `compare_with_usual`, `what_is_usual`, `rank_places`, `read_over_time`, `do_they_move_together`, `what_else_changed`, `find_spikes`. Places and facilities: `about_this_building`, `find_places`, `find_rooms`, `find_facility_or_topic`, `what_is_measured`. The assistant itself: `what_can_be_done`. Records: `find_record`, `query_records`, `query_events`, `query_tables`; the registers the building keeps are named to the model in its instructions (`outline`). Plant: `is_it_running`. Across records: `what_is_wrong_now`, `what_is_due`, `what_changed`. Documents: `search_documents`. Everything at once, by meaning: `search_everything`. They take names and local times; the model never copies an id. Every result carries a status (`ok`, `nothing_matched`, `not_found`, `no_rows_in_window`, `ambiguous`, `lookup_failed`, `bad_arguments`, `not_permitted`), so "not in the building model" is never reported as "no data" |
| `loop.py` | The model calls tools until it can answer: at most six calls, then it must answer from what it holds. Calls asked for together in one message may finish up to four beyond that while less than half of the time is gone, so a question over several floors is not cut in the middle; a time cap; the same call is not run twice. A tool call the gateway cannot parse gets one corrective message. The last two lookups that said something are returned as `focus` (tool and arguments) and given to the next turn, so "and the day before?" keeps its room, quantity and hours |
| `second_attempt.py` | Decides when a second attempt is made, and whether an answer from the loop may be sent |
| `first_attempt.py` | Decides which turns the loop is asked first, and carries what a turn looked up to the next one |
| `llm_manager.generate_with_tools` | One chat-completions request with a `tools` parameter for every provider (OpenAI, the hosted gateway, Ollama cloud, local Ollama under `/v1`). Verified live on the hosted gateway only |

**Asked first.** The dialogue step, the referent gate and every routing rule run as before and pick the lane. If the lane is in `AGENT_FIRST_LANES`, was reached as a lookup and no rule has decided the turn, the graph goes to the node `agent_first` instead. The loop is given the question as typed, the last turns, and the lookups of the turn before (`agent_focus`, kept with the turn memory, handed on once). The setting names every lane that answers by lookup, because the lane a question is given is itself the least reliable step: "how many people are in Room X right now" was read as geometry. Two kinds of question that a rule sends to the deliberation lane are asked of the loop first too: a plain ranking of rooms on one measured quantity, and a room that must meet needs one lookup can check (limits on readings, seats, features, free in a period). "Which room is best for me?" stays with that lane. An answer that declines although its last lookup returned something is not used, since the lane may hold what the lookups do not (an area from the floor plans). An answer that passes the check below goes to a short response path (`_respond_from_loop`): its own evidence record, kind, claim binding and panel, and none of the guards that judge what a lane left behind. Otherwise the turn goes to its lane. Charts, files, reports, forecasts and floor plans always go to the lane that makes them. With `AGENT_FIRST_EARLY` the loop starts beside the dialogue step, because reading the question took longer than answering it; the lane is still decided first, and a turn that goes elsewhere drops the attempt unread. With `AGENT_FIRST_NO_WAIT` as well, the loop has the model to itself for its first 20 s, and an accepted answer is sent without the question ever being classified. A served model shares its speed between the calls it is running, so the classifier's long prompt beside the loop made each of the loop's calls two to three times slower. The routing rules still run, on a stand-in lane. The question is classified as before when a rule claims it for another lane, when the text states something, asks for something to be done or asks where a place is, and when the loop has no answer by then. A follow-up to a turn the loop answered is not rewritten first, and the conversation title is generated after the attempt.

**One engine** (`ONE_ENGINE_ENABLED`, `services/agent/one_engine.py`, needs `AGENT_FIRST_ENABLED`). The list is turned round: every question is the loop's, whatever lane it was read as, and code keeps only what is no question. That is an order to a system, a report to file, an alert or a preference to keep, a file, a chart, a floor plan or a forecast to make, a refusal by a privacy or access rule, a referent that is not in the building, small talk, and "this room" with no room named. Each lane that may stay with code has one test that says why, and the reason is logged (`[one_engine] code decides ...`). It is asked only about a turn that `AGENT_FIRST_LANES` would not give the loop, so no turn that the loop answered before goes anywhere else, and the lane still answers when the loop does not. Two things change for every turn: the question is not classified beside the loop while the loop has time left, and a correction is written with little thinking.

**Power by the meters.** Power sensors often cover a part of a building only. Before a lookup gives the power of a building or a floor, it compares the sum of the kW sensors with what the electricity meters of the same place counted. If they disagree, every figure of that question is read from the meters, as an average power, and the result says so (`toolbox.by_the_meters`). A meter that writes one amount for each interval is added up by the hour with the usual count of readings, since a reading that lands a minute late is no spike (`metered.evened`).

**The second attempt.** Only for the lanes that answer by lookup (readings, analytics, comparison, anomaly, building model, registers, events, facilities, geometry, observability, asset state), only inside what is left of `REQUEST_TIMEOUT_SECS`, and never on a cache hit, an established refusal, or a turn that a privacy class, an access policy or an action rule decided.

**When its answer is used.** Only if at least one lookup ran and the claim binder finds every figure of the answer in a lookup's result. A date is compared whole, never by its day, month and year apart. A count of the rows the answer lists and the number of days between two dates given are accepted. So are the emissions that follow from one or two supported energies by the building's own factor, and a checked figure said again in a unit a thousand times larger (3,502 kg, 3.5 t). A limit in a lookup's arguments counts only when the person gave it or the building's recommended range holds it, so the model cannot choose a limit and report it as the person's. Otherwise the first answer is sent, followed by one sentence naming what else was looked at. This check fails closed: if it cannot run, the first answer stands. Before an answer is refused for an unsupported figure or name, the model is told once what the check found and may look it up or leave it out; the corrected answer passes the same check or is refused as before. The counts `told_to_correct` and `corrected` say how often.

Two more answers are not used: one that declines although its last lookup returned something, and one that speaks of a named thing the lookups looked for and did not find, unless it says so.

**Bookings and work orders** are held twice, as a short register document and as the live event log. A question about a period is answered from the log when the log holds more of them than the register, whichever of the two the model asked. With no period the register answers and says how many the log holds as not finished now. Bookings of one named room also say whether it is free for the whole period, by the check `find_rooms` uses.

**Dates that are a document's.** When every row of a register takes effect on one day, that day is the register's: it is given once (`register_is_dated`) and is never the age or the start of a thing in it.

**Meters.** `what_is_measured` lists meters beside sensors. "Water" is what is used up: water that goes round a chiller or a heating circuit is read only when it is asked for by name. A meter is usually placed by the floor it serves (`ontosage:meterServes`) or by `brick:isPartOf`, not by a location. Such points are used when a place has no sensor of its own and none in its rooms. The building is read as its floors when only the floors are metered, and amounts are added up. A total says how it was reached and how much of the period the readings cover. When the question asks for cost or emissions, they come from the registered tariff and the declared grid carbon intensity (`services/utility_cost.py`).

**Floors, zones and the outdoors.** A floor is read from its own sensor, then as its rooms. Air in the ducts is a floor's temperature only when it is asked for by name. A place typed only as a space whose name ends in "zone" is a zone and not a room. "Outside" is the one outdoor place with readings, and outdoor places are in no average or ranking of rooms.

**How many sensors.** `find_places` reads "CO2 sensors" as the quantity: the rooms that have one, how many sensors there are, and both per floor.

**Local models.** With `MODEL_PROVIDER=local` the loop's tool calls go to Ollama's own chat endpoint with `OLLAMA_NUM_CTX`, because the OpenAI-compatible one ignores the context size and cut the tool list off. When a conversation outgrows the window, the oldest lookup results are shortened first.

**Access.** A readings lookup consults the same policy decision point as the pipeline's own readings lane before any store is read, with the reader's role from the RBAC session. A lookup the policy refuses ends the attempt with a refusal written by the code, never by the model.

A source that `input/role_datasource_access.yaml` closes to a role is refused where it is read (`services/source_access.py`), whatever words the question used.

**Periods in words.** "Last week", "yesterday" and the like are resolved by `requested_interval`, as everywhere else, and the two dates are given to the model beside the question. "And the day before?" is given the period of the last lookup, moved. A register record that holds a date and an interval shows the date on which it runs out. The model adds up no dates.

**Who is asking.** Besides the last turns the loop is given the reader's persona, the session summary, and the comfort ranges the person has saved ("I prefer 21 to 23 °C"). It may repeat those ranges in its answer, and the names of the places the turn before was about; every other figure must come from a lookup. A single moment ("an hour ago") is read as the half hour around it, and the result says so. An answer judged by a saved range is not put in the response cache.

**Judging a reading** (`services/agent/judgement.py`). A room reading carries the recommended range of the system's standards table, the one the other lanes use, and says whether the figure lies inside it. `compare_with_usual` answers "is that normal?": the period's average beside the same hours on the same weekday of the four weeks before. With fewer than two earlier periods nothing is called usual, and a quantity the table does not hold has no limit. Noise and light are judged by the ranges in `config/recipes.yaml` (quiet study, an office, a lively space).

**Long results.** A limit asked of the whole building lists ten rooms, the number per floor and the number not listed. For one room it gives the hours above or below the limit. When every room past the limit was listed, the result was cut for length and the model made up the rest.

**Totals over periods that differ.** Two totals are compared only when their hours with readings are within 5 % of each other. Otherwise the comparison is made per day with readings and the result says not to compare the totals. A period that is not over is compared up to the present moment, and "compared with usual" leaves out earlier periods that were read in part. A gap inside a period is not detected (CAVEAT-1884).

**A comparison its own figures contradict.** "922 ppm, just above the limit of 1000 ppm" has two correct figures and a false statement. The check reads a comparison whose two figures are in the same unit and sends a contradicted one back. A percentage or a difference the model worked out itself is accepted only when both of its figures were looked up and the arithmetic holds.

**What is open now.** A record that is open now may have begun long ago. For a period that includes the present, `query_events` gives everything not finished, whenever it began, with one line for each asset that is out of service. `query_records` names the records still open from before a period that holds none. `query_events` also gives unfinished records by priority.

**Rooms and names.** `find_rooms` lists the rooms that miss one need when fewer than three meet all of them, and adds "bookable" when the question speaks of booking. `find_record` names other registers that hold a newer entry about the same thing, and returns a room as a room when it is asked for as a record. An argument a tool does not know is refused by name.

**Questions no single lookup can put** (`services/agent/tables.py`). "What stock do I need to reorder?" compares two fields of a row; "the oldest open job", "the same fault again" and "under warranty and still paid for" are no filter either. `query_tables` runs one SQL `SELECT` over copies in memory (SQLite): one table for each register, one for each live log (`work_order_log`, `booking_log`, `outage_log`, `arrivals_log`, from 400 days back to 60 ahead, in local time) and `rooms` with kind, floor, seats and drawn area. The copies hold only what the other lookups already return to every role. Anything but one `SELECT` is refused by SQLite's own authorizer, and a query is stopped after about a second. A wrong table or column is answered with the right ones, and a text no row holds (`status = 'closed'` of a log that says `done`) with the values the column does hold, because a count of none would be read as an answer.

**Conditions.** `query_records` and `query_events` take a value, a list, or a comparison (`<`, `<=`, `>`, `>=`, `!=`) with a value or with another field of the same row. One that cannot be read is refused, never passed over. "Closed" means whichever finished state the log uses, and asked for over a period it returns the jobs that ended in it (`closed_in_the_period`), not those that began in it.

**Rows that hold the question's words.** Beside the registers whose names fit, the model is told which registers have rows with two of the question's rarer words, or with a word that names three rows or more (a pump, an extinguisher), and one such row of each. An evacuation drill is a row of the fire-safety assets, whose name says nothing of drills.

**Places with one name.** Six rooms called "Telecommunications Room" are given the rest of their label or their floor when the catalogue is loaded, so no count takes them for one room and every name given in an answer finds its room again. "Teaching rooms" are those the timetable names when no room has such a type.

**What is not started early.** An order, a control command and a fault report have their own lanes, and no lookup runs beside them. A question about the state of the whole building is the loop's, whichever lane the classifier chose.

**What is wrong now.** `what_is_wrong_now` (`agent/wrong_now.py`) reads every record that says something is wrong at this moment: alarms not cleared, outages not closed, asset status, open incidents, unfinished work orders and sensor faults. It gives counts and the most urgent of each. A status record that is later than an outage and says otherwise is put beside it.

**Lookups known beforehand.** Some questions settle their own first lookups: an overview of the building, what is due, the way to a place, what fails again and again, the floors for their size, and "why?", "how sure?", "how long for?" or "which of those?" after an answer. `first_attempt.lookups_known` names them, and the loop makes them before the model is asked anything (`begin_with`). If the model then says that something is not recorded, without a lookup of its own, it is told once to look.

**Before "not recorded".** The model stops at the first source that lacks the thing. So when it says that something is not recorded, the facilities and the documents are searched once for the words of the question (`last_look`), unless it has used those tools itself. If they hold the answer, it answers from them. If not, the turn stands as it was.

**Why a reading changed.** `what_else_changed` (`agent/reasons.py`) reads the people, the outside temperature and the bookings of a period beside another one, or beside what is usual, and sorts them into what differs and what does not. What differs is given as a possible reason. If nothing differs, the answer says that the records do not give the reason.

**How full a place is** (`agent/full.py`). A reading of people carries the places the room or floor is recorded to have, those left and the per cent full. A ranking of rooms or floors by people also says which has most places left. Without a recorded number of places nothing is said about it.

**What is measured.** The quantities the question's words mean are named to the model with the number of sensors that read them (`held.measured`). An answer that says such a quantity is not recorded, without a reading looked up, is sent back once.

**Time limits.** The loop stops at `AGENT_FIRST_TIME_LIMIT_S`. The weighing lane, when the loop hands it a question, has 100 s (`lane_limit_s`), because the request as a whole ends at 300 s.

**Two quantities beside each other.** `do_they_move_together` (`agent/together.py`) works out from hourly averages how closely two quantities of a place rise and fall together. It uses the deliberation lane's own arithmetic.

**A word that covers several readings.** "Air quality" is a family: CO2, particulates and gases, each with its own unit. `read_now` and `read_period` read each of them; a comparison or a ranking asks for one. A sensor that is also another quantity gives way to one that is only the quantity asked for, so PM2.5 is not read from a PM1 sensor.

**A thing no register was asked for by name.** "Which fire doors failed?" opened the asset status register, which has no fire door, and "none" was the answer. A search for a kind of thing that a register does not hold now returns the registers that do, with their row counts and states (`Registers.holding`). An answer that says a room has no reading is sent back when no lookup asked for one.

**What is usual.** `what_is_usual` (`agent/usual.py`) reads the last few days of the kind a question names: four of one weekday, five weekdays, four weekend days, or seven days. Days on which the whole building was closed are passed over, and the days read are named. It gives one place's usual figure and its hours, or the rooms or floors in order. An answer to such a question whose figures all come from one night or one week is sent back once.

**The building itself.** `about_this_building` (`agent/about.py`) returns what the building's own node states (size, age, owner, purpose, capacity) with its floors, rooms and mapped area counted. Asking back "which building do you mean?" is sent back.

**Which registers fit.** The registers and topics that match a question's words are named to the model with their fields before its first call (`agent/held.py`). Where a register lists only some of what a live log holds, the log is named instead.

**Lists that are known are written by the code.** When a question asks which rooms and a lookup gave them all, the rooms or the floors the answer left out are added after it. Asked to write thirty-four rooms, the model wrote one of them twenty-nine times. A line repeated four times running is kept once.

**Dates, parts and form.** A date that has passed is not sent as the next one. The total of a part of a period is not sent as the period's. A period still to come is refused by the reading lookups, with a pointer to what is usual then. When an answer is asked for in one paragraph, a list is sent back. A later sentence with a figure no lookup gave is left out, and the rest is checked again.

**Next door.** The rooms beside a room come from the floor plans and from `rec:adjacentElement` in the graph (`agent/next_to.py`), never from their numbers.

**Long lists.** More than 24 logged events are given as the 12 most urgent, with the number of all and of the rest. A list of records comes with the count of each state, and names the few rows that are not in the usual one, before the rows (`Registers.states_of`). A search of the documents names the registers made from them, with their states.

**Dates nobody asked for.** The model fills in dates it was not given. When the first question of a conversation has no word that could say when, a register of up to 40 rows is given whole. When a period that reaches now holds no row, the latest states recorded before it are given and said to hold still: a lift marked out of service in August is out of service until a later record says otherwise.

**Due dates.** To a question that depends on it, a register lookup says which rows are past their due date with nothing recorded as done since (`Registers.past_due`). No register needs to hold the word "overdue".

**What holds now.** A register whose rows run from one date to another (closures, permits, contracts, warranties, tariffs) comes with the rows in force now, the ones still to come and the number that are over (`Registers.in_force`). A row that began before the period asked for and runs into it is given beside the count, which it does not change. A tariff is the exception: the newest one of a supply is used until the next is entered, and every cost past its end says that it is the last rate on record and when it ended (`utility_cost.pick_tariff`, `agent/tariffs.py`). Floors are priced beside their rank (`metered.priced_each`) and a coming week, month, quarter or year is estimated from the last four weeks (`metered.for_a_coming_period`).

**Closures override hours.** The closures in force, or due within 30 days, are given to the model when the question is about being open, being there or having a place for a time (`agent/closures.py`, `change_the_answer`), and they come with a free-room search or an overview of the building that they touch. "Is it open?" begins with the `ontosage:ClosurePeriod` register and the opening hours. Somebody who asks where to print while the building is closed gets the answer and one last sentence about the closure, written by the system. A building with no such record has no such line.

**What is due, what changed, what is measured.** Three lookups read across everything the building holds. `what_is_due` (`agent/due.py`) gives the rows past their due date and those due in the next days, over every register with a due date or an inspection interval, with the unfinished work orders. `what_changed` (`agent/changed.py`) gives what began, ended, was raised or fell due between two moments, over every log and register. `what_is_measured` (`agent/measured.py`) gives each quantity with stored readings: its sensors, rooms, floors and first day.

**Sums.** A register lookup returns the total of each field that may be added up (amounts, cost, tonnes, hours worked), and per group when rows are counted by a field (`Registers.totals`). Rates, limits and stock of unlike things are not added.

**Dates without a year.** The dates of a weekday or a month that a question names are worked out and given with it (`agent/question_notes.py`): "in January", asked on 26 December, is next January for what is to come. The same file holds what the answer to some shapes of question must not claim: a route no record holds, the name of a person on duty, a number of staff taken from the people counted now.

**The daily swing, each floor, and outstanding work.** `rank_places` ranks by `swing`: the highest less the lowest reading of each room. A reading asked for "on each floor" comes with every floor at once. A `SELECT` for work still to be done that counts finished rows, or leaves out assigned ones, is refused with the condition to use (`tables.finished_too`).

**What wears out.** `what_is_due` adds the assets whose recorded remaining life, counted from the date of its survey, ends in the period asked about (`due._worn_out`), up to ten years ahead.

**Is it tested?** A question whether a kind of thing is tested or checked begins with what is due about it and with its records, so that one old approval is not read as "yes". A denied usual figure is sent back to `what_is_usual`.

**Everyday names of places** (`agent/everyday_names.py`). "Lobby", "washroom", "lifts" and "car park" are read as what this building calls them. Its own word comes first, a singular or a plural is not another name, and the note of the lookup says what was read for what.

**One use, and never the total in its place** (`agent/one_use.py`). A quantity that names a use ("lift energy", "server room electricity") is read from the meters of that use. When there are none, the result says so and names what is metered by itself.

**Is it wasted?** (`agent/wasted.py`) No meter counts waste. Three readings are given in its place: rooms lit or heated with nobody in them, what is used in the hours when few people are in, and whether that is more than usual.

**Sudden rises** (`agent/spikes.py`, the lookup `find_spikes`). Each place's hours are held against its own same hour of the seven days before. A rise counts when it is outside the ordinary spread of that hour, at least a fifth above it, and enough for its unit to matter. It is called sudden when at least half of it came within two hours. The period is read for every place first, and the eight days only for the few that rose most.

**Is it running?** (`agent/running.py`, the lookup `is_it_running`). Boilers, chillers, air handlers, pumps and lifts are judged by what is measured on each: an on or off status first, then the difference between the water going in and coming out, power, flow, and the air pressure behind a fan. A machine with nothing measured on it is given as not known, with its last record.

**Somewhere quiet to work** (`agent/quiet_places.py`). The building's study areas are read for noise and people in one lookup, and named from the quietest or the emptiest.

**What could still be saved** (`agent/savings.py`). "Quick wins", "opportunities" and "how can we use less" read the saving measures that are approved, proposed or under way, by how soon they pay back. A question that weighs an idea ("can we consider waterless urinals?") is looked up, those turned down included, and is not filed as a suggestion.

**The air as a whole.** A reading made of several pollutants carries a verdict worked out in code (`judgement.all_in_all`): what is outside its range, in every room or in some, what is as recommended, and what no limit is held for.

**The hour of the day** (`agent/by_hour.py`). A question about the peak hour, the base load or the use at night begins with `what_is_usual` over every day, or with the hourly readings of the day it names.

**Whose a record is** (`agent/whose.py`). Nothing in the registers is known to be the asker's, so "my office" is not answered with somebody's booking. **What is supposed** (`agent/supposed.py`): a thing that stands only in the question, and in no text of the building and no lookup, may not be described as if it were there.

**What a building does by itself, and what a change saved.** Two kinds of register, `ontosage:BuildingFunction` and `ontosage:SavingMeasure` (`ontology/record_documents/`). The first says for each function whether the building has it, and "No" is an answer. The second gives what a measure was estimated to save and what was measured. A function the building does not have is named "... (NOT in this building)" in every result, because its bare name reads as a statement ("Birds, insects and other animals watched"). Empty forms are in `config/building_template/documents/`.

**When a source does not answer.** The search index is renewed every 15 minutes. A part that cannot be read then stays as it was, is reported in the log, and is asked for again after two minutes (`by_meaning.part`). Its vectors are removed only after a complete reading.

**Solved examples** (`AGENT_EXAMPLES_ENABLED`, off by default; `services/agent/examples.py`). `config/agent_lookups.yaml` holds everyday questions, written without any building's names, each with the lookup that answers it. The three nearest to the question by embedding are shown to the model, when none of the lookups above is known beforehand and the question does not follow from the turn before.

**Search by meaning** (`AGENT_SEARCH_BY_MEANING`, off by default; `services/agent/by_meaning.py`). One index holds everything the building's records can say in words: each topic and facility, each register and each of its rows, and the live logs of work orders and outages, grouped by asset and by trade. A question is compared with all of them, by the likeness of meaning (the configured embedding model) and by the words they share, a rare word counting for more. The nearest entries are read by the model before its first lookup, each with the lookup that opens it, so the model does not have to guess which of a hundred registers holds the answer. A question about readings, or one that goes on from the turn before, is given them only when they are nearly the same as what was asked. `search_everything` is also a lookup the model may call. Where the search lands in a register, the whole register is given beside the rows in a few lines: how many rows, how many in each state, the unfinished ones by name, and the newest. The index is built from the active building at start-up, its vectors are kept in the building's own artifacts folder, and only texts that changed are embedded again.

The same index holds what the building says of itself, each quantity it measures with its lay words, each kind of thing it holds with their number, and what the assistant can do (`agent/other_lookups.py`), so a wording that no pattern knows still leads to the lookup that answers it.

**Reading turns back.** `AGENT_TRANSCRIPTS_TO` names a file to which every turn of the loop is added: the question, what each lookup showed the model, the drafts and what was decided (`agent/transcript.py`). It is for measuring only and holds people's questions. `AGENT_REREADS_ITS_ANSWER` has the draft read once more by the same model (`agent/reread.py`). It was measured on 72 turns on 28 December 2026: 5 answers better, 6 worse, 4.5 s more for each turn. It is off.

**An alert of one's own** (`services/agent/watch.py`, with `AGENT_FIRST_ENABLED`). "Alert me when the CO2 in Room 12 goes above 1000 ppm for ten minutes" is read by one model call that can name only what was said: a quantity, places, a limit. A limit nobody gave is asked for, or it is the recommended one with its source when that is what was asked ("too humid"). The sensors are fixed when the alert is set, one for each place; a place without such a sensor gets none, and is told what it has. "Make it 900", "and for Room 13 too", "stop that one" go on from the turn before; an alert is never deleted when the message names another. Every minute the newest reading of each watched sensor is compared with the limit. The person is told once per crossing, under the next answer they get, and on the building's message channel when it has one; the confirmation says which. Something no sensor measures as a value (a reminder, a lift breaking down) is refused with the reason.

**What a served model is shown of a tool** (`services/agent/spelled_out.py`). An open model behind a server is not given a tool's JSON schema: the server writes the tool out in the form the model was trained on. For `gpt-oss` that form drops the values a field may take, the names inside a list of objects, and which fields may be left out. The descriptions do arrive, so what is dropped is written into them for the hosted and Ollama providers.

**What the assistant can do** (`services/agent/abilities.py`, lookup `what_can_be_done`). About one survey question in six asks what the assistant or the building's systems can do, not what a sensor reads: *will I be warned if the CO₂ is too high?*, *can I change the temperature?*, *could you tell what a sound was?* The lookup reads the answer from the active building's own files: its alert rules (`rules.yaml`), whether a message channel reaches a person (`channels.yaml`), which settings may be changed and by whom (`building.yaml`, `actuation:`), and which quantities have sensors. Such a question begins with this lookup and with a search of the records, because what a record says the building does by itself is the other half of the answer. An order (*turn the lights off*, *alert me above 1,000 ppm*) keeps its own lane.

**General questions are looked up first.** A question read as general, or as one for guidance, is asked of the loop before the lane that answers from general knowledge. The loop's answer is kept only when at least half of its telling words are in what was looked up; otherwise the lane answers, and labels its text as general knowledge. A question no building can answer (*what does a delta-T mean?*, *write a poem*) goes straight to the lane.

**A choice among readings.** "Which hour today is best for quiet work?" is labelled as a wish for advice. If such a question asks which time, day or place, the loop is asked first and reads the sensors.

**When neither finds the answer.** If the loop looked and found nothing, and the lane then has nothing either, the loop's own refusal is sent, because it says what was looked for.

**Which one?** "This opening", "these permits": a thing that is pointed at and not named is asked for at once (`first_attempt._points_at`). Any other question back is accepted only after the loop was told to look first and still had nothing to look for. The question waits for the reply.

**Sensors not to rely on.** `what_is_wrong_now(about="sensors")` names the sensors that are stuck or silent, with their place, quantity and first day, and says that this is read from their values and not from a test of the instrument.

**Work nobody waits for.** `services/quiet_time.py` counts the turns under way. The hourly anomaly sweep waits for a quiet moment before each read, comparison and commit (at most 30 s a step), and its hour is counted from the end of the last sweep, across restarts. It reads the logged episodes of 50 sensors at a time and writes only those that are new or have changed.

**Drawings.** Each drawing keeps one manifest per file type, with a fingerprint of the file, the code and the configuration. An unchanged drawing is not read again at start-up.

**A room that meets several needs** (`find_rooms`, `services/agent/suitable.py`). "A quiet room for six with a projector, free at two" is one lookup: limits on the newest readings, how many people the room holds (the lower of its seats and its capacity), no booking and no timetabled session in the period, and features read from the words of the building's own records. Every need is checked for every room. A room with nothing recorded for a need is reported apart, as one that may meet it, and a need no record mentions is named in `could_not_check` and filters nothing. Registers of things that happen in a room (sessions, bookings, incidents) are not read as features. Plant rooms, stores, toilets, stairs and fire exits are left out unless the question names that kind of room, and an office or a laboratory is marked as belonging to its people. Two orders ("quiet and bright") are combined by adding each room's rank in both. When a feature is recorded in other words, the result shows the words the records use, and when it is recorded only for rooms of another kind, it names them.

**A place that is not named.** "Is my office too warm?" with no office remembered is the one question answered without a lookup: the loop asks which room is meant, the turn's kind is `needs_a_choice`, and the question waits. The next message ("it's 3.08") is answered as that question for that room. The same holds after every question back, for example when a name fits several places. A short reply comes back to the loop whatever lane its few words were read as, and so does a bare "why?" after the loop's own answer; reports, controls and privacy refusals never do. When the turn before was answered by another lane and the question says "there" or "it", the rooms named in the last eight messages are given to the model, newest first. A bare number or code that is a room's name is given to the model as the room, so "3.08" is not read as a figure.

**A statement of how a place feels.** "It feels stuffy in here, I'm in room 7.31" asks nothing, and the classifier sends it to report intake or to advice. As a complaint it is recorded as before. As advice it is answered by the loop: the reading, its recommended range, whether the two agree with the person, and an offer to find a better room or to record a report.

**Charts and files** (`AGENT_DRAWS`, off by default; `services/agent/drawn.py`). A question that asks for a chart or a download is answered by the loop as any other, and the program then makes the picture or the file from what the last lookups returned. A quantity over time is a line, or columns when it is a total; rooms, floors and counts beside each other are bars; up to four places of one quantity are lines of one chart. A file holds every reading of the same place, quantity and period, one row a reading, or every row of the list that was looked up. No model chooses or copies a figure of either, so the words and the picture cannot disagree. What the access policy keeps from a person is in no file. With the flag off, and for forecasts, floor plans and PDF reports, the older lanes make them.

**What is shown while a person waits** (`services/live_progress.py`). A streamed answer begins with a "Pipeline steps" panel. The loop runs inside one pipeline step, so with `SHOW_LOOKUPS_LIVE` each of its lookups is written into the panel as it starts, in plain words. The chat window sends the panel back at the head of every earlier answer; it is taken off where a request enters, so that an earlier answer reads as it was given.

**Greetings** (`services/small_talk.py`, with `AGENT_FIRST_NO_WAIT`). A text that is only a greeting, a thank-you or a goodbye is answered without a model call, and the topic of the turn before is kept for the next one.

**The person's usual place** (`USUAL_PLACE_ENABLED`, off by default; `services/usual_place.py`). "Remember that my office is Room 12" is kept for that person's later conversations, where "my office", "in here" and "the nearest" are read as it. It is kept only when they ask for it, only when the building's model has such a place, and never for a request that names nobody. They can ask "what do you remember about me?" and say "forget my office"; `/api/v1/me/memory` lists and erases it with the saved ranges. The loop is told the place, the lanes are given its name in the question, and the answer neither comes from nor goes to the shared response cache.

**The modules of the loop** (`orchestrator/services/agent/`; the line is each file's own first line).

| For | File | What it holds |
|---|---|---|
| The loop itself | `first_attempt.py` | The tool loop answers first, in the lanes where it was measured to do better. |
|  | `second_attempt.py` | When a second attempt is made, and when its answer may replace the first. |
|  | `loop.py` | The tool-calling loop: the model calls tools until it can answer, within fixed limits. |
|  | `toolbox.py` | The retrieval tools of the product's tool-calling loop (plan of 24 December 2026, v3, S1). |
|  | `arguments.py` | Arguments given under another name, or that a lookup does not take. |
|  | `spelled_out.py` | A tool's definition with nothing left where the model cannot see it. |
|  | `harness.py` | Ask the second attempt's loop a file of questions, on its own. A measuring entry, not a lane. |
| Reading the question | `question_notes.py` | What a question's own words settle before anything is looked up, said beside it to the model. |
|  | `in_full.py` | A follow-up said in full, before anything is looked up for it. |
|  | `held.py` | Which of the building's registers and topics have the words of a question in their names. |
|  | `by_meaning.py` | Everything the building holds, searched by meaning before the model is asked anything. |
|  | `examples.py` | Solved examples: the lookups that answered questions most like this one. |
|  | `why_so.py` | "Why is it so dry in 5.08?", asked with nothing before it. |
|  | `another_period.py` | A record of one month is not the figure of another. |
| What the building holds | `catalogue.py` | What the building holds, read once from its graph: places, points, series, and which wins. |
|  | `registers.py` | Every record the building's registers hold, read once, so a record can be found by its name. |
|  | `tables.py` | The building's records as SQL tables, for what no other lookup can put. |
|  | `passages.py` | The building's documents, section by section, as a reader finds things in them. |
|  | `stated.py` | What a building's own model states about its places, in the standard's own words. |
|  | `about.py` | What the building itself is: how big, how old, whose, what for, how many floors and rooms. |
|  | `opening.py` | The hours a building is normally open, read from the words they are recorded in. |
|  | `closures.py` | The closures a building has recorded, said beside every question they change the answer of. |
|  | `next_to.py` | The rooms beside a room: from the building's floor plans, and from its graph where it says so. |
|  | `free_times.py` | When a room is free within a period of days. |
|  | `suitable.py` | Rooms that meet several needs at once: quiet AND free AND big enough AND with a projector. |
| Its readings | `readings.py` | Readings for the agent's tools, reduced in the store and never loaded here (CAVEAT-1766). |
|  | `measured.py` | What the building measures, in how many rooms, and since when. |
|  | `usual.py` | What a quantity normally is on a kind of day, worked out from the last few of them. |
|  | `full.py` | How full a place is: the people counted in it beside the number it is recorded to hold. |
|  | `metered.py` | What a meter counted: amounts that add up over a period and over the parts of a building. |
|  | `out_of_hours.py` | What a meter counted while the building was closed: at night, on closed days, in closures. |
|  | `at_hours.py` | Which floor or room is the warmest, quietest or busiest at an hour of an ordinary day. |
|  | `together.py` | Whether two quantities rise and fall together in a place, worked out here and not by eye. |
|  | `reasons.py` | What else differed when a reading changed, read for both periods in one lookup. |
|  | `what_if.py` | What the CO2 would be with more or fewer people, worked out and not left to a model. |
|  | `instruments.py` | When the building's sensors were last checked against a reference, and which checks are overdue. |
|  | `silent.py` | Which sensors have stopped sending, asked of the stores themselves (BUG-2277). |
| Its state | `wrong_now.py` | What every record of the building says is wrong at this moment, in one lookup. |
|  | `due.py` | What is to be done and by when, over every register that holds a due date. |
|  | `days_ahead.py` | How far ahead a question looks: "before February", "by the end of March", "in three weeks". |
|  | `changed.py` | What the building's records say has changed since a day: begun, ended, raised, fallen due. |
|  | `watch.py` | An alert of one's own: set, listed, changed and stopped in the chat, checked, and told. |
|  | `abilities.py` | What the assistant itself can and cannot do in this building. |
| Checking an answer before it is sent | `complete.py` | Whether an answer that lists records names every record its lookup matched. |
|  | `judgement.py` | What a reading is measured against: a recommended range, and what is usual there. |
|  | `should_be.py` | What the building's own documents say a reading should be, set beside the reading. |
|  | `of_which_row.py` | What an answer says of one record, set against the record it is written of. |
|  | `of_them.py` | Whether an answer to "which of them ..." stays with the ones named just before. |
|  | `out_of_use.py` | What an answer says of things out of use, set against what the lookups found: a facility on the floor asked about that is marked out of service, an outage nobody recorded. |
|  | `reread.py` | The draft answer read beside the question, before it is sent. |
| What is made of it | `drawn.py` | A chart or a file made from what the lookups of an answer returned (S6 of the 24 December plan). |
| For a new building | `read_back.py` | What was understood of a building's files, and what a manager should put right. |

**A record named in the question.** When a question holds a record's whole name (at least two telling words) and the register asked or the document passage found does not include that record, the record is added to the result as `records_the_question_names`.

**How fresh the map is.** The building's places, points and records are read once. After 15 minutes the graph is asked for its statement count, and they are read again only if it changed, or after six hours. An edit through the console drops them at once.

**Two sensors for one quantity.** `ontosage:seriesAuthorityRank` on a store says which series is quoted first; the others are named beside it. A series with nothing in the period asked about does not stop the next one from answering.

**Readings that cannot be measurements.** A value outside the quantity's declared physical range (`ontosage:physicalMin`, `ontosage:physicalMax` in `ontology/measurand_kinds.ttl`) is in no figure, and the result says how many were left out. The range is not applied to a sensor whose stated unit differs from the range's.

The comparison assistant used in the study (`scripts/instructed_baseline/`) is a measuring instrument and is not changed; the toolbox began as a copy of its tools.

---

## 5. Multi-tenant / multi-persona / multi-intent

### 5.1 Multi-tenant (forward-compat for Onto-community)

v1 serves one building at a time via `BUILDING_ID`. The code is already multi-tenant ready:

| Mechanism | Where | Phase |
|---|---|---|
| `IntentRegistry` keyed by `building_id` via `lru_cache` | `intents/registry.py:509` | 11A |
| `BuildingContextResolver.resolve(building_id)` | `services/building_context.py` | 10A/11A |
| Per-building capability triples (`ontosage:Amenity`/`KnowledgeTopic`) | `services/capability_graph_resolver.py`, `capability_admin.py` | — |
| Per-building persona overlays (`input/<bldg>/personas/`) | `shared/persona_loader.py` | 5/11C |
| Per-request SPARQL ContextVar | `agents/sparql_agent.py` | 15A |
| Storage adapter filter (`storage.databases` in `building.yaml`) | `services/adapters/registry.py` | 2 |

All run identically when only one building exists — no overhead.

### 5.2 Multi-persona blending (Phase 14A + 16B)

A single turn can stack multiple personas:

```jsonc
POST /chat
{
  "message": "what should I look at this week?",
  "session_id": "...",
  "personas": ["facility_manager", "sustainability_officer"]
}
```

The `PersonaRegistry.get_blended_priors(personas)` merges:

| Field | Blend rule |
|---|---|
| `top_domains` | Rank-vote (1st=8pts, 2nd=7pts, …); ties keep first-encountered persona's order |
| `borda_topics` | Same rank-voting |
| `lookup_share` | Arithmetic mean |
| `default_complexity` | Max of `{SIMPLE < MODERATE < COMPLEX}` |
| `clarification_threshold` | Min (more willing to clarify) |

The blended priors are surfaced to the LLM intent prompt (Phase 16B):

```
=== USER PERSONA HINTS (informs classification) ===
Active persona(s): facility_manager, researcher
Priority domains (break ties on ambiguous intent): ENERGY, THERMAL, OCCUPANCY, FIRE_SAFETY, AIR_QUALITY
Expected answer depth: COMPLEX
Clarification threshold: 0.60
```

Backward-compatible: legacy `persona: "facility_manager"` (single string) still works. When `personas` is present, it takes precedence; `state.persona` is back-filled with `personas[0]`. The `Literal[...]` constraint on `persona` was relaxed to `str` so YAML-added personas resolve without code changes.

### 5.3 Multi-intent decomposition (Phase 14B + 16A)

A single user message can mix multiple intents:

```
"show me floor 3 layout and also tell me how many rooms are there"
```

The two-stage gate:

1. **Heuristic** (`MultiIntentDetector._passes_heuristic`):
   - length ≥ `MULTI_INTENT_MIN_LENGTH` (default **50 chars**, lowered from 80 in Phase 16A)
   - contains an explicit connective from `_CONNECTIVE_PHRASES` (`"and also"`, `"tell me"`, `"1."`, `"first/then/finally"`, etc.)
   - keywords from ≥ 2 distinct `INTENT_DOMAINS` sets
2. **LLM decomposition**: returns 2–5 sub-intents validated against `VALID_INTENTS`.

When triggered, `state.current_intent` is rewritten to `"planner"` and the enhanced PlannerAgent fans out each sub-intent. The example decomposes to:

```python
[SubIntent(intent="floor_plan",    sub_query="floor 3 layout"),
 SubIntent(intent="spatial_query", sub_query="how many rooms on floor 3")]
```

Feature flag: `settings.MULTI_INTENT_ENABLED` (default `True`).

### 5.4 Follow-up co-reference resolution (Phase 22)

Follow-up turns that refer back with a pronoun or deictic — *"and what about humidity **there**?"*, *"the same for floor 5"*, *"how about floor 2"* — are rewritten into self-contained queries before classification. This is the industry-standard "condense question" step, **gated** so the extra LLM call only fires when it's likely worth it.

```
Turn 1: "what is the average temperature on floor 3"
Turn 2: "and what about humidity there"
                                    ▲ "there" = floor 3
        → rewritten to "what is the average humidity on floor 3"
```

| Stage | Mechanism |
|---|---|
| **Gate** (zero-LLM) | `dialogue_agent._is_followup_query()` — fires on short queries (≤4 words) OR deictic markers (`there`, `that`, `the same`, leading `and`/`what about`, …) |
| **Rewrite** | `DialogueAgent.rewrite_to_standalone()` — a fast LLM (`TaskType.REWRITE`) resolves the reference against the last 6 turns; returns the original on any failure (fully graceful); no-ops self-contained queries |
| **Apply** | `_dialogue_node` rewrites `messages[-1]` before `detect_intent`, so intent + entity extraction **and** the SPARQL node (both read `messages[-1].content`) resolve the reference. Original preserved in `metadata["original_query"]` + `intermediate_results["coref_rewrite"]` |

Feature flag: `settings.COREFERENCE_REWRITE_ENABLED` (default `True`). Tests: `tests/test_coreference_rewrite.py` (16 cases — heuristic gate + gated rewrite, LLM mocked).

### 5.5 Conversation memory (Phase 21)

Two complementary stores keep a conversation coherent across turns:

| Layer | Store | What it holds | Eviction |
|---|---|---|---|
| **Short-term** | Redis `conversation:<id>` | Full `ConversationState` blob (messages + `intermediate_results`) | **Count-based** — the stored blob is trimmed to `CONVERSATION_MAX_MESSAGES` (default 20). `CONVERSATION_TTL=0` ⇒ no time-expiry by default (set >0 to re-enable) |
| **Long-term** | Postgres `turn_memory` | One row per turn: `user_query`, `intent`, `entities`, a deterministic 1-line `result_summary` (no raw sensor arrays), and `carry_forward` (forecast/analytics artifacts) | Persistent |

On each turn (`/v1/chat/completions`): `TurnMemoryService.get_carry_forward()` re-injects the previous turn's `forecast_result` / `analytics_result` (so *"now plot that"* works), and `get_older_context()` prepends compact summaries of turns older than the recent window as a long-term-memory system prefix. Secrets are masked in the pydantic `Settings` repr (`repr=False`) so they never leak into logs. Tests: `tests/test_turn_memory.py`, `tests/test_conversation_memory_e2e.py`.

### 5.6 Forecasting pipeline (Phase 20)

`agents/forecast_agent.py` + `services/forecasting/` add PhD-grade multi-model time-series forecasting, triggered inside the `trend` pipeline when the query carries forecast/predict intent:

```
sql series ─► preprocessor ─► model_selector ─► {ARIMA | exp-smoothing | linear}
                                   │
                              horizon_parser ("next week" → N steps)
                                   │
                                   ▼
                         forecast_result {model, horizon, metrics{rmse,r2}, points}
                                   │
                                   ▼  visualization node renders the chart
```

The selector picks the best model for the series' characteristics; `metrics.py` reports RMSE / R². Tests: `tests/test_forecast_pipeline.py`, `tests/test_forecast_routing.py` (live-stack suites).

### 5.7 The deliberation lane — ARBITER (Improvement Plan V4)

`orchestrator/services/deliberation/` answers **constraint-ranking** questions: *"which
space has the best conditions for focused work this afternoon?"*. Routed via the
`deliberate` intent (`DELIBERATE_RE` in the routing contract).

Its design claim is narrow and worth stating exactly, because everything else follows
from it:

> **The LLM's only generative role is compiling words into symbols. Every number after
> that comes from code.**

```
question
   │
   ▼  compiler.py — THE ONLY NEURAL STEP
CQ-IR (cqir.py)          a typed, closed-vocabulary query: which KNOWN modality each
   │                     phrase means, the preference direction, spatial qualifiers,
   │                     the time anchor. Every field validated in code against what
   │                     this building declares — an unknown term is rejected, never
   │                     resolved to the nearest match.
   ▼  capability_schema.validate — admission
admit / clarify          clarify_policy.py: ONE question maximum. Proceeding instead
   │                     REQUIRES every default to be declared as an assumption.
   ▼  candidates.py
candidate spaces         + a coverage ledger of what could not be assessed and why
   │
   ▼  fetch.py           per-uuid limits, per-store routing
readings
   │
   ▼  scorer.py          deterministic ranking; every utility anchored to a CITED
   │                     normalisation band (physical standards, not building facts)
   ▼  dossier.py
EvidenceDossier          the compiled interpretation, each declared assumption, the
                         coverage ledger, a candidate × criterion evidence table
                         (value, window, point count, sensor uuid, store), the
                         scoring citations, the tie-break rule, and a numeric guard
                         that fails the answer if the prose and the table disagree
```

**`plan_fingerprint` vs `plan_hash`.** Both are published, and they answer different
questions. `plan_fingerprint` is the reasoning plan alone — **this is the determinism
anchor to compare across runs, models or buildings**. `plan_hash` additionally folds in the
execution context (candidate set, fetch window, time basis), so on a live building it MUST
differ between runs by construction: the candidate set excludes currently-busy rooms.
Comparing `plan_hash` for invariance is what made BUG-184 look like non-determinism when it
was not.

**`plan_trace`** (`workflow/_orchestrator.py::build_plan_trace`) reports the stages that
actually ran, read from the dossier's `timings_ms`. A run that forecast says `forecast`; a
plan parked at the admission gate reports only `compile_cqir`, `admission_gate`,
`dossier_guard`. It used to return a constant six-element list for every deliberative
answer (fixed in V10 W4-1).

**SATURATE** (`saturation.py`) turns each `space × modality` the coverage audit marks
`missing` or `unbacked` into a simulated sensor carrying **both halves** of the
connect-data contract (#8) — the Brick point triples *and* a `ref:TimeseriesReference` with
a deterministic uuid5 — so a gap is filled visibly rather than papered over.

**Building-agnostic by test**, not by convention:
`tests/test_coverage_audit.py::test_no_building_literals_in_deliberation_modules`.

| env var | default | effect |
|---|---|---|
| `DELIBERATE_CLARIFY_OFF` | `false` | Ablation arm (V4-T29). Read at CALL time, so a run can toggle it without a restart. On: the lane never asks its one clarifying question and proceeds on declared assumptions. Leave off outside an experiment — an unasked question becomes an undeclared guess. |

Tests: `tests/test_the_plan_trace_records_what_ran.py`,
`tests/test_a_named_floor_is_not_asked_about.py`, `tests/test_coverage_audit.py`.
Live: the `deliberate` group in `scripts/regression_probe.py`.

### 5.8 Compound questions: the deliberation lane over facets (version 2)

§5.7 describes the lane as first built: it ranked spaces on **sensed quantities** only. Anything the building *records* — a seat count, a room's kind, AV readiness, a booking, a timetable — compiled to an unmapped term and the question was declined. Version 2 keeps the whole pipeline (compile → admit → execute → explain, with the language model's only generative step being the compilation of words into symbols) and widens its vocabulary from the sensor list to **every facet the graph can supply**.

**What counts as compound.** Six shapes, measured from the real survey corpus: **C1** multi-criteria selection (criteria from different sources on one set of rooms); **C2** cross-source comparison (two facts about one thing); **C3** group, aggregate, rank; **C4** period comparison; **C5** a relation between a series and events, or two series; **C6** multi-part (two independent asks in one message). C1 is the shape stakeholders ask most.

**Entity links, made when a register is loaded.** A register row says where it applies in prose ("Room 2.14", "Second floor"). When the register is lifted into the graph, that text is resolved to the building's own space and floor entities and stored as an explicit link. Resolution is deterministic and building-agnostic — a dotted room id in the text, otherwise an exact label match — and text that is ambiguous or unresolved is **listed, never guessed**. In the reference building 883 rows are linked to rooms and 786 to floors. After this, "quiet *and* at least 12 seats" is a join in the graph rather than a guess.

**The facet catalogue.** A *facet* is one thing that can be known about one kind of entity: a name, a source kind (a sensed quantity, a register field, an ontology property, an event, a spatial relation), a value type, a unit, the path that joins it to the entity, the lay terms people use for it, and an availability. The catalogue is derived from the graph at start-up and whenever the graph changes, with no building-specific vocabulary in code. For the reference building it holds **400 facets**: 368 register fields (161 describing spaces, 194 the building as a whole, 13 routes), 15 sensed quantities, 7 event facets, 6 spatial and 4 ontology properties. Availability is computed on a ladder — *declared, linked, populated, suitable* — and 391 of the 400 are suitable to answer with. A further facet gives each space's **kind**, read from its own label and its Brick classes, so "meeting rooms" selects the rooms labelled so; a generic word such as "room" matches every kind.

**The plan.** The language model turns the question into a typed plan: a target, a list of criteria (a facet from the catalogue, an operator that fits its value type, a value, hard or soft, a weight), an operation, and *signals* for anything it could not map. Code validates every field: a facet outside the catalogue is rejected, not resolved to the nearest match. The prompt shows the model only the roughly twenty-five facets most relevant to the question, so it stays bounded however large the building is. If signals remain, the compiler may make a bounded number of read-only look-ups of the catalogue and recompile, within a time budget. The model never writes SPARQL or SQL on this path. If it returns nothing, one more attempt is made at lower reasoning effort; a comparison it writes as a filter is lifted into a comparison in code.

**The five operations.**

- **Select** — criteria from several sources over one set of rooms, producing an evidence matrix (room × criterion: value, unit, the record or sensor behind it, its time, and met / unmet / unknown).
- **Compare measured with declared** — the difference, ratio or "exceeds" relation between a live reading and a recorded figure for the same room, refusing to compare unlike units.
- **Group, aggregate, rank** — grouped by floor or by kind of space. The statistic comes from the quantity: a **sum** for amounts (people), a **mean** for levels (temperature), plus range, spread and count. The count of spaces behind every group is stated, a leader is named only among groups of at least three spaces, and a count of "how many X per floor" counts the rooms of a stated kind, or asks which X is meant.
- **Compare two periods** — each period read whole.
- **Relate** — a measured series against recorded events (timetabled sessions, bookings, public events, access and alarm events, all discovered from the graph) or against a second series. Series are reduced to aligned 15–60-minute means in the store, and the result is reported per room and pooled, with every figure's *n*. It is stated as co-occurrence; **a cause is never claimed**.

**Admission and refusal to guess.** Each criterion is admitted separately as executable, partially covered or not assessable. A hard criterion that cannot be assessed produces an honest partial answer that *names* it, never a silent drop and never an invented value. A numeric guard fails any answer whose prose disagrees with its own table, and the absence guard does not fire on table rows or on a parenthetical.

**Routing and rollout.** The escalation is the last concept-stage rule (§4.0). It takes a question when the plan chooses spaces on two or more facets from two or more sources, or needs an operation no older lane computes — group totals, a kind of room, dispersion, a count of spaces, a measured-versus-declared comparison, an event relation. It deliberately leaves to the older paths what they already answer: a level per floor, two named periods, and "how evenly" (uniformity) questions. It runs in one of three modes: **off**, **shadow** (compile, admit and log what it would have done while the older path answers) and **live**; the shipped default is shadow. Switching the facet machinery and the routing off is the *ablation arm*.

**Caches and repeatability.** The compiled plan is cached for a day, keyed on the question, the model, the prompt and the catalogue's fingerprint; a restart does not retire it (§11). The plan's *fingerprint* — the reasoning plan alone, without the execution context — is the determinism anchor to compare across runs.

**What was found.** Single-criterion operations (a total per floor; CO₂ during timetabled sessions against outside them) were consistent. A sentence needing a kind-of-room filter *and* a cross-source comparison was unreliable: the one such question re-asked seven times with every cache cleared compiled correctly once, because the model's reading of it varies between asks even at temperature zero. In the held-out evaluation the new path took over 2 of 91 questions, and the headline comparison with version 1 was not significant (§9.4).

---

## 6. Adding stuff (the YAML-only path)

Phase 13B made adding intents/personas/buildings code-free:

### 6.1 Add a new intent

```yaml
# orchestrator/intents/intent_definitions.yaml  (or input/<bldg>/intents.yaml)
- name: my_intent
  description: |-
    What this intent handles. Include trigger phrases.
  examples:
    - '"trigger query 1"'
    - '"trigger query 2"'
  pipeline_group: standalone           # data | standalone | meta
  route_target: my_node                # optional override; defaults via pipeline_group
  node_method: _my_node_fn             # method on WorkflowOrchestrator
```

```python
# orchestrator/workflow/_orchestrator.py
async def _my_node_fn(self, state: ConversationState) -> ConversationState:
    """One-line description."""
    state.intermediate_results["my_result"] = ...
    return state
```

Restart. Done. Outgoing edges, conditional routing, and graph wiring auto-generated by Phase 13B.

### 6.2 Add a new persona

Drop a YAML into `input/_defaults/personas/` (operator default) or `input/<bldg>/personas/` (per-building override):

```yaml
# input/<bldg>/personas/safety_officer.yaml
name: safety_officer
description: Fire safety officer
top_domains: [FIRE_SAFETY, OCCUPANCY, THERMAL]
lookup_share: 0.70
default_complexity: MODERATE
clarification_threshold: 0.40
borda_topics: [Fire Safety, Occupancy, Air Quality, Temperature, Energy]
aliases: [fire_officer, safety]
```

No code changes needed.

### 6.3 Swap to a new building

```bash
# 1. Drop new building's files under input/<new_id>/
#    Required: building.yaml, *.ttl (@prefix bldg: must match ontology_namespace)
#    Optional: *.dwg, *.pdf, <id>_capabilities.ttl, documents/, intents.yaml, personas/

# 2. Dry-run the swap
python scripts/swap_building.py --to bldg2 --dry-run

# 3. Apply (updates .env, optionally archives old input dir, flushes resp_cache)
python scripts/swap_building.py --to bldg2 --archive

# 4. Restart the orchestrator. TTL validator runs first; hard-fails on mismatch.
docker-compose restart orchestrator
docker-compose logs -f orchestrator | grep ttl_validator
```

The swap CLI exits **2** on:
- `input/<new>/` missing
- `building.yaml` missing required keys or `building_id` ≠ directory name
- Any TTL declares `@prefix bldg:` ≠ `ontology_namespace`

---

## 6.5 Admin Portal — Ontology Management, Reindexing & Health

The running admin console is the **config-panel at `http://localhost:3001`** (localhost-only nginx that proxies `/api` + `/auth` to the orchestrator). Admin actions call FastAPI endpoints under `/api/v1/admin/`; all require the `system:admin` role — requests without a valid admin session token return HTTP 401. (Beyond the ontology/reindex endpoints below, the console also drives building-identity, schema-driven capability authoring, sensor registration, and the semantic-index status — see §6.10/§6.11.)

The admin account is created from `.env` at startup (safe-create, never overwrites):
```bash
ADMIN_USERNAME=admin@yourorg.com
ADMIN_PASSWORD=<strong-password>
```
Or create manually: `docker exec ontosage-orchestrator python /app/orchestrator/create_admin.py <user> <pass>`.

### How a sensor question gets answered — the two-half model

Every time-series question goes through two phases:

```
NL question → SPARQL on GraphDB   (finds sensor + its UUID + which DB it's ref:storedAt)
           → SQL routes by ref:storedAt → that DB's adapter → rows by UUID → answer
```

| Half | What | Where it lives |
|---|---|---|
| **Sensor metadata** | Brick triples: sensor class + `ref:hasTimeseriesId "<uuid>"` + `ref:storedAt bldg:<key>` | **GraphDB** — a TTL file loaded at startup via named graph |
| **Time-series readings** | The numeric values, keyed by UUID | **MySQL** — narrow `(uuid, datetime, value)` table or wide `sensor_data` |

**A database with rows but no TTL triples is invisible.** SPARQL cannot find sensors that aren't in the ontology. Both halves must be in place.

### Admin Portal tabs

#### Ontology tab — GraphDB management

| Action | API endpoint | What it does |
|---|---|---|
| Browse named graphs | `GET /api/v1/admin/ontology/graphs` | Lists all named graphs + triple count each |
| Validate TTL | `POST /api/v1/admin/ontology/validate` | Parses Turtle with rdflib; returns triple count or parse error |
| Upload TTL | `POST /api/v1/admin/ontology/upload` | Pushes valid Turtle into a named graph — live, no restart |
| Drop graph | `DELETE /api/v1/admin/ontology/graphs/{id}` | Removes named graph and all its triples |
| SPARQL browser | `POST /api/v1/admin/ontology/sparql` | Runs a SELECT against the live ontology; rows returned as JSON |

#### Knowledge Base tab — Qdrant reindexing

| Action | API endpoint | What it does |
|---|---|---|
| Trigger reindex | `POST /api/v1/admin/reindex` | Queues a background job for `capability`, `documents`, or `floor_plans` |
| List jobs | `GET /api/v1/admin/reindex` | Returns all jobs with `id`, `status`, `target`, `started_at` |
| Job status | `GET /api/v1/admin/reindex/{job_id}` | Polls a specific job; `status` ∈ `{pending, running, done, error}` |

#### Policies tab — access policies as versioned TTL (V5-T43)

Access policies are `ontosage:AccessPolicy` triples that the policy decision point
evaluates at every data fetch. They live in `input/<building>_policies.ttl`, so a GUI
edit and a hand edit converge on the same reviewable file.

| Action | API endpoint | What it does |
|---|---|---|
| List policies | `GET /api/v1/admin/policies` | Every policy the PDP would enforce, plus the guided-form schema, the RBAC role list, and the **live enforcement mode** |
| Create / replace | `POST /api/v1/admin/policies` | Validates the form, renders Turtle, writes the file, re-syncs the graph, reloads the PDP and flushes the response cache — the edit binds on the next question, no restart |
| Delete | `DELETE /api/v1/admin/policies/{id}` | Removes the policy from whichever input TTL defines it |

Per policy: `appliesToRole` (an RBAC role or `*`), `scopeSpaces`,
`minAggregationSensors` / `minAggregationSpaces` (the k-anonymity floors),
`resolutionTier` (`minutes:seconds` pairs — how coarse recent data must be),
`rateLimit` (`maxQueries:perMinutes`), and `inferenceClass` (denied question shapes).

**Two refusals are deliberate**, because the 0-leak certification rests on these values
and a GUI is where a guarantee gets weakened by accident:

1. **Weakening needs an explicit acknowledgement.** Lowering a k floor, relaxing a rate
   limit or sharpening a resolution tier is rejected unless `acknowledge_weakening` is
   set; the response names each thing that got weaker, and the change is logged against
   the actor either way (the `AuditMiddleware` already records every mutating
   `/api/v1/admin/*` call, and the actor is also written into the policy's
   `rdfs:comment`).
2. **The individual-privacy rules are read-only here.** An inference class may only be
   authored as `:deny`, and existing ones cannot be deleted through the GUI — deleting
   `individual_presence:deny` would let the system answer questions about individuals.
   Changing that means editing the TTL, where it is a reviewable diff rather than a click.

> **`PROTECT_ENFORCE` decides whether any of this bites.** `off` / `shadow` (evaluate and
> log only) / `on` (block). The tab shows the live value, because a tightened floor in
> shadow mode changes the logs, not the answers — and a leak count measured in shadow is
> not a privacy result (CAVEAT-182).

#### Knowing when an answer is not an answer (`llm_degraded`)

When the LLM provider refuses — a quota `429`, a plan `403`, a timeout, an open circuit —
every agent falls back to generic text that is returned with HTTP 200 and reads like an
ordinary reply. `/chat` therefore returns `data.llm_degraded` and
`/v1/chat/completions` returns `ontosage_llm_degraded`: `null` when the LLM behaved, or
`{failed_calls, causes, rate_limited, detail}` when it did not.

Every grading harness quarantines those turns instead of scoring them. This is not
theoretical tidiness: one such fallback was a 1000-row data dump that a grader scored as
*answered-with-data*, so an outage would have **inflated** the coverage number
(BUG-177). Never publish a figure from a run that reports invalid rows.

### Registering a sensor via the Admin Portal (Upload TTL path)

Paste this Brick Turtle into the Ontology tab → Upload TTL:

```turtle
@prefix bldg:  <http://abacwsbuilding.cardiff.ac.uk/abacws#> .
@prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix ref:   <https://brickschema.org/schema/Brick/ref#> .
@prefix rdf:   <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs:  <http://www.w3.org/2000/01/rdf-schema#> .

bldg:EnergyMeter_Floor3 a brick:Electrical_Meter ;
    rdfs:label "Floor 3 Energy Meter"@en ;
    brick:isPartOf bldg:Floor3 ;
    ref:hasExternalReference [
        a ref:TimeseriesReference ;
        ref:hasTimeseriesId "550e8400-e29b-41d4-a716-446655440003" ;
        ref:storedAt bldg:energy_narrow
    ] .
```

The sensor is immediately queryable via SPARQL. Rows in `energy_data` with that UUID are immediately answerable.

### Alternative — TTL file at startup (how bldg1's abacws sensors are wired)

Drop a `bldg1_*.ttl` file into `input/`. `services/ttl_uploader.py` discovers all `bldg1_*.ttl` files via a glob pattern and uploads each idempotently into a named graph `urn:ontosage:ttl:<filename>` on startup. No admin portal needed; no restart needed if the file is already present before startup.

**See also:** §6.7 (Narrow MySQL tables), §6.8 (TTL extensions for bldg1).

### Connecting an external database

1. Add the connection template to `input/database_registry.yaml` (or use one of the ~53 shipped templates for MySQL/Postgres/InfluxDB/TimescaleDB/etc.):
   ```yaml
   my_db:
     type: mysql_narrow
     table: my_sensor_table
     host: "${MY_DB_HOST}"
     port: 3306
     database: sensordb
     user: "${MY_DB_USER}"
     password: "${MY_DB_PASSWORD}"
   ```
2. Add `my_db` to `input/building.yaml` → `storage.databases`.
3. Recreate the orchestrator (`docker compose up -d orchestrator`) — `.env` is baked at container-create.
4. Load rows into the table keyed by each sensor's UUID.
5. Register the sensor via TTL file or Admin Portal Upload TTL.

### When changes take effect

| Change | Takes effect |
|---|---|
| Upload/drop graph via Admin Portal | Immediately (live GraphDB write) |
| Reindex via Admin Portal | Background job; poll `/api/v1/admin/reindex/{job_id}` |
| Add `.env` variable or database connection credentials | Recreate: `docker compose up -d orchestrator` |
| Drop new TTL file into `input/` | Restart orchestrator |

---

## 6.6 P0 — Security Hardening

The P0 hardening work (merged to `main`) enforces authentication and authorization across all endpoints and adds the admin portal. Key changes:

### RBAC enforcement

Every data endpoint is protected by `require_permission(perm)`, which chains through the `get_user_context` dependency:

```python
@app.get("/api/v1/sensors")
async def get_sensors(
    request: Request,
    user: UserContext = Depends(create_rbac_dependency(token_manager, "sensor:read")),
):
    ...
```

`get_user_context()` validates the `Authorization` header against Redis sessions and returns a `UserContext` (with `role`, `permissions`, `tenant_id`, `allowed_buildings`) or raises HTTP 401. Prior to P0, many endpoints accepted requests without any token.

### STRICT_SECRETS boot guard

`STRICT_SECRETS=true` in `.env` causes the orchestrator to refuse startup if any of these passwords still equal their default value:
- `POSTGRES_USER_PASSWORD`
- `MYSQL_PASSWORD`
- `SECRET_KEY`
- `GRAPHDB_PASSWORD`

This prevents accidental production deployments with default credentials.

### Auth chain (override in tests)

The dependency chain: `require_permission(perm)` → `_dependency(user=Depends(get_user_context))` → `get_user_context()`. In tests, override `get_user_context` directly:

```python
from orchestrator.middleware.rbac import ROLE_PERMISSIONS, UserContext
from orchestrator.main import app, get_user_context

app.dependency_overrides[get_user_context] = lambda: UserContext(
    user_id="testadmin",
    username="testadmin",
    role="admin",
    tenant_id="default",
    allowed_buildings=[],
    permissions=ROLE_PERMISSIONS.get("admin", set()),
)
```

### Roles and permissions

The 6 RBAC roles are defined in `ROLE_PERMISSIONS` (`orchestrator/middleware/rbac.py`)
and validated by `_VALID_ROLES` in `main.py`. They are **distinct from personas**
(`sustainability_officer`, `researcher`, …), which bias intent classification only
and grant no permissions.

| Role | Key permissions |
|---|---|
| `admin` | `system:admin`, all data reads, `config:write`, `user:write` (all 22 permissions) |
| `facility_manager` | All data reads, `config:read/write`, `building:read/write`, `device:control`, `control:write` |
| `analyst` | All data reads (sensor/analytics/metadata/report/export/anomaly/trend/compliance/comparison), `building:read` |
| `operator` | `sensor/analytics/metadata/anomaly/trend:read`, `building:read`, `device:control`, `alert:create` |
| `occupant` | `sensor:read`, `metadata:read`, `alert:create`, `system:health` |
| `readonly` | `metadata:read`, `alert:create`, `system:health` |

### Identity through a shared-key proxy

Open WebUI authenticates to OntoSage with one shared `PIPELINE_API_KEY`, so the
OpenAI-compatible endpoint cannot infer the end user from the credential alone. Left there,
every chat user is pinned to least privilege and role-aware answers are impossible.

`resolve_forwarded_user()` (`main.py`) closes that gap: when `TRUST_FORWARDED_USER` is on,
the proxy's forwarded identity header (`FORWARDED_USER_HEADER`, default
`X-OpenWebUI-User-Email`) is resolved against Postgres — full identity first, then the
email's local part, since proxies identify by email while accounts are keyed by username —
and that account's role becomes `intermediate_results["user_role"]` for the whole pipeline.
Control, alert and preference nodes read it, as does the role → data-source access matrix.

Four properties make it safe to run:

* **Opt-in.** With `TRUST_FORWARDED_USER` off the header is ignored entirely. A header is
  only as trustworthy as whoever can set it, and anyone holding the pipeline key could
  otherwise impersonate any user — so this is never inferred from traffic.
* **Least privilege on the unknown.** Someone signed into the proxy with no OntoSage
  account resolves to `readonly` rather than being refused or silently upgraded.
* **Never fatal.** A lookup failure degrades to `readonly` instead of failing the turn.
* **Stubs are not accounts.** `/v1` auto-creates a placeholder Postgres row so
  conversations have a valid owner; it is always readonly and marked
  `metadata.source = "open_webui"`. Resolution skips those rows — otherwise a stub created
  before an admin provisioned someone would permanently shadow their real role.

Roles are read per request, so creating a user or changing a role in the admin console
applies to the next question with no restart, re-login or cache flush.

---

## 6.7 Narrow MySQL Tables — Workstream B

The original `sensor_data` table has one column per sensor UUID (wide format, ~1,000+ columns, hits InnoDB 1,017-column limit on the full building). The narrow format — **one row per reading: `(uuid, datetime, value)`** — avoids this limit and makes adding new sensors trivial.

### 7 narrow tables in `sensordb`

```sql
-- data/mysql-init/create_narrow_timeseries_tables.sql
CREATE TABLE IF NOT EXISTS energy_data (
    uuid     CHAR(36)  NOT NULL,
    datetime DATETIME  NOT NULL,
    value    DOUBLE,
    PRIMARY KEY (uuid, datetime),
    INDEX idx_energy_uuid (uuid),
    INDEX idx_energy_datetime (datetime)
) ENGINE=InnoDB;
```

| Table | Content | Unit |
|---|---|---|
| `energy_data` | Electrical energy per floor | kWh |
| `occupancy_data` | Occupancy count | persons |
| `water_data` | Water flow | L/min |
| `noise_data` | Ambient noise | dB |
| `iaq_data` | PM2.5 and TVOC | µg/m³, ppb |
| `light_data` | Illuminance | lux |
| `equipment_data` | Vibration, AHU runtime | mm/s, h |

### Registering a narrow table as a data source

In `input/database_registry.yaml`:
```yaml
energy_narrow:
  type: mysql_narrow          # routes to MySQLNarrowAdapter
  table: energy_data
  host: "${MYSQL_HOST}"
  port: 3306
  database: sensordb
  user: "${MYSQL_USER}"
  password: "${MYSQL_PASSWORD}"
```

Add `energy_narrow` to `input/building.yaml` → `storage.databases`.

### MySQLNarrowAdapter

`orchestrator/services/adapters/mysql_narrow_adapter.py` — scoped to one table per adapter instance. Builds:

```sql
SELECT datetime AS timestamp, uuid AS uuid, value AS value
FROM energy_data
WHERE uuid IN (%s, %s, ...)
  AND datetime BETWEEN %s AND %s
ORDER BY datetime
```

The `ref:storedAt bldg:energy_narrow` triple in the TTL tells the adapter registry to route that sensor's UUID queries to this adapter.

### How sensor → UUID → table → answer works

```
SPARQL: ?sensor ref:hasTimeseriesId ?uuid ;
               ref:storedAt ?db .

Result: uuid="550e8400-...", db="energy_narrow"

Adapter registry: routes "energy_narrow" → MySQLNarrowAdapter(table="energy_data")

SQL: SELECT value FROM energy_data WHERE uuid="550e8400-..." AND datetime BETWEEN ...

Answer: "Floor 3 energy consumption was 47.2 kWh between 09:00 and 17:00"
```

---

## 6.8 TTL Extensions — Bldg1 Sensor Coverage

Two extension TTL files expand bldg1's sensor coverage beyond the original abacws metadata:

### `input/bldg1_timeseries_extension.ttl`

19 new sensors across 7 modalities, each wired to a narrow table via `ref:storedAt`:

| Modality | Sensor count | Table | What it enables |
|---|---|---|---|
| Energy meters | 6 (one per floor) | `energy_data` | "What is the energy consumption on floor 3?" |
| Occupancy counters | 6 (one per floor) | `occupancy_data` | "How many people are on floor 4 right now?" |
| Water meter | 1 (main supply) | `water_data` | "What is the water consumption today?" |
| Noise sensor | 1 (floor 5) | `noise_data` | "Is it too noisy for studying on floor 5?" |
| IAQ sensors | 2 (floor 3 — PM2.5 + TVOC) | `iaq_data` | "Is the air quality safe in the lab?" |
| Illuminance sensor | 1 (floor 5) | `light_data` | "What is the lighting level in the reading room?" |
| Equipment sensors | 2 (AHU-03 vibration + runtime) | `equipment_data` | "Is the AHU operating normally?" |

UUID source: `input/bldg1_timeseries_extension_uuids.json` (stable deterministic UUIDs, referenced in TTL and used in the MySQL publisher).

### `input/bldg1_security_lighting_extension.ttl`

293 triples covering lighting systems and security infrastructure:

| System | What's declared |
|---|---|
| Lighting systems | 6 `brick:Lighting_System` instances (one per floor), each with PIR detectors, luminance sensors, lighting command points, and luminaire instances |
| Outdoor | Roof daylight sensor (`bldg:DaylightSensor_Roof`) |
| CCTV | 8 cameras (`bldg:CCTV_Camera` class) with `bldg:coverageArea` triples (entrance, lobby, stairwells, roof) |
| Alarm zones | 6 alarm zones with `bldg:IntrusionDetector` instances and a main `AlarmPanel_Main` |
| Access control | `bldg:Turnstile_MainEntrance` + `bldg:Main_Entrance_Zone` |
| Security system | `bldg:SecuritySystem_Abacws` with `bldg:cameraCount 8` |

This file answers questions like: *"How many CCTV cameras does the building have?"*, *"Is there a motion sensor on floor 3?"*, *"What security zones exist?"*

Both files are auto-discovered by `ttl_uploader.py` on startup (glob `bldg1_*.ttl`). No manual onboarding step required.

---

## 6.9 No-code onboarding — connect a data source, describe it as triples, ask

**This is the core promise of OntoSage: to make a building answerable, an admin adds
*data* and *triples* through the admin console (`:3001`) — never code.** A new deployment
needs three things and nothing else: (1) a datasource holding the readings, (2) triples that
say *what* is installed *where* and *which datasource* holds its data, and (3) the datasource's
access configuration. After that, questions are answered automatically, forever.

### The contract (why two halves are required)

A question about a sensor is answerable only when **both** halves exist and are linked:

| Half | What it is | Where it lives | Added via |
|---|---|---|---|
| **A — the thing** | The sensor/device as an RDF triple: its Brick class, its location, and a **timeseries UUID + a `ref:storedAt` datasource key** | GraphDB (the ontology) | Ontology / Databases tab (form · CSV · TTL) |
| **B — the data** | The actual readings (rows keyed by that UUID) | A registered database (MySQL/Postgres/Timescale/Influx/… hosted **anywhere**) | Databases tab (connection + config) |

The link between them is a single Brick-`ref:` idiom the admin never types by hand unless they
want to — the console generates it:

```turtle
bldg:TempSensor_5_04 a brick:Air_Temperature_Sensor ;
    brick:hasLocation bldg:Room_5.04 ;
    ref:hasExternalReference [
        ref:hasTimeseriesId "a8df8757-009a-4b9c-…" ;   # matches a row key in the DB
        ref:storedAt        bldg:energy_data ] .         # key → database_registry entry
```

`ref:storedAt bldg:<key>` is the whole trick: the key (`energy_data`, `mariadb`, `database1`, …)
maps to a connection in `input/database_registry.yaml` (+ the GUI overlay
`database_registry.custom.yaml`). At query time `services/adapters/registry.py` reads that key
off the SPARQL result and routes the fetch to the right backend — automatically, with the right
adapter (`mysql` / `postgresql` / `timescaledb` / `influx` / …). **A new backend is a new
registry entry, not a code change** (contract #9).

### The end-to-end flow (all in `:3001`, zero code)

```
┌── 1. ADD THE DATASOURCE ────────────────────────────────────────────────┐
│ Databases tab → “+ Add connection”                                       │
│   type (mysql/postgres/timescale/… — 45 templates) · host · port ·       │
│   user · password · database · table                                     │
│   → written to database_registry.custom.yaml (+ .env creds).             │
│   “Test” verifies reachability; “Introspect” lists its tables/columns.   │
│   The DB can be hosted ANYWHERE reachable from the orchestrator network.  │
└──────────────────────────────────────────────────────────────────────────┘
                                   │  (key, e.g. "energy_data")
                                   ▼
┌── 2. DESCRIBE YOUR SENSORS AS TRIPLES ──────────────────────────────────┐
│ Databases tab → that datasource card → “Register sensors” (3 modes):      │
│   • Add points  — a row per sensor: Brick class · location · UUID · unit  │
│   • Import CSV  — bulk: one line per sensor (class, location, uuid, …)     │
│   • Upload TTL  — paste hand-authored Brick TTL                           │
│   Any mode → services/sensor_ttl_generator.py emits the Brick + ref:      │
│   triples above (ref:storedAt is auto-set to THIS datasource) and uploads │
│   them to GraphDB. This is the admin telling OntoSage: “I have this        │
│   sensor, at this location, and its data is in this datasource.”          │
│ (Amenities / policies / maintenance topics are added the same way on the  │
│  Ontology tab’s “Add capability” form — see §6.5 / OCBV, input/ontosage_  │
│  schema.ttl. Those need no datasource; they answer straight from triples.)│
└──────────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
┌── 3. ASK — grounded answer, no further setup ───────────────────────────┐
│ Chat (:3000) or the Ask tab (:3001):                                      │
│   “what’s the temperature in room 5.04?”                                   │
│   dialogue → SPARQL finds the sensor by class+location → reads its UUID +  │
│   ref:storedAt → AdapterRegistry routes to the datasource → SQL fetches    │
│   the rows → analytics → a grounded, cited answer. Cached; reused forever. │
└──────────────────────────────────────────────────────────────────────────┘
```

**Onboarding a whole new building** is the same three steps at scale: drop its Brick TTL under
`input/` (or upload it on the Ontology tab), register its datasource(s), point `BUILDING_ID` /
`BUILDING_NAMESPACE` at it. No agent, adapter, or pipeline code changes — everything routes off
the active building's namespace and the `ref:storedAt` keys (contracts #1, #3, #8, #9).

### What’s guided today vs. where it can get smoother

Working today (no code): add/test/introspect a datasource; register sensors by form, CSV, or
TTL; the `ref:storedAt`→adapter routing; answer + cache. The main *friction* is that the sensor
form takes **free-text** `brick:Class` and `bldg:Location` (it assumes Brick vocabulary) and a
hand-entered UUID. Planned "right choices" to make it foolproof for a non-expert admin:

1. **Dropdown-driven sensor form** — a Brick-class picker (Temperature/CO₂/Occupancy/… from the
   loaded schema) and a location picker (existing `brick:Location`/rooms from the graph), so no
   Brick strings are typed. Mirrors the amenity/knowledge form (WS-5).
2. **Introspection-driven mapping** — use the existing `Introspect` endpoint to list the
   datasource's real columns/UUIDs and let the admin map each to a Brick class + location, so
   UUIDs are *selected from real data*, never typed.
3. **“Verify answerability” check** — one click per sensor/datasource that runs the
   resolve→fetch path and reports ✓ answerable / ✗ (declared-but-no-data), closing the loop
   between the two halves immediately.
4. **One “Connect a data source” wizard** chaining add-connection → register-sensors → verify,
   plus a top-level “Connect data” CTA on Overview so the primary workflow is discoverable.
5. **Linkage visibility** — “N sensors linked · M answerable” on each datasource card, and a
   declared-vs-populated indicator on the Ontology tab (closes FIX-004 / CAVEAT-007 honestly).

Endpoints backing the flow: `POST /api/v1/admin/databases` (+ `/test`, `/introspect`,
`/{key}/sensors`, `/{key}/sensors/csv`, `/{key}/sensors/ttl`, `/{key}/data`) and the Ontology
CRUD in §6.5. Generators: `services/sensor_ttl_generator.py`. Routing: `services/adapters/registry.py`.

---

## 6.10 OCBV — the Conversational Building Vocabulary (2026-07-17)

Brick models the building's *technical fabric* for machines; it does not model what a human asks in
plain language. **OCBV** (`input/ontosage_schema.ttl`, `owl:versionInfo "2.0.0"`, CC-BY-4.0) is the
single, self-describing vocabulary that adds that conversational layer over Brick — the schema that
makes a building *talkable-to*, and a standalone publication artifact.

### Non-contradiction contract

OCBV **extends** Brick and never redefines it. It declares only `ontosage:`
(`http://ontosage.org/capabilities#`) and `hbco:` (`http://ontosage.org/hbco#`) terms; where it
touches the physical building it references Brick classes as property ranges
(`ontosage:locatedIn → brick:Location`, `hbco:mapsToBrickClass → a Brick sensor class`); and it aligns
to Brick/REC/BOT/SOSA with SKOS mapping properties only (`skos:relatedMatch`/`closeMatch`, never
`owl:equivalent*`), so loading it can never entail a contradictory Brick fact.

### Modules (all in one file)

| Module | Terms |
|---|---|
| **A — Capabilities** | `ontosage:Capability → Amenity` (PrayerRoom, Cafe, Lift, ToiletFacility, …) `+ KnowledgeTopic` (InformationTopic, Procedure, **Policy**, MaintenanceIssue); Brick-bridge object props (`locatedIn`, `aboutEquipment`, `servesFloor`); datatype props incl. `documentRef`, `effectiveDate`, `policyOwner` |
| **B — Conversation concepts** | `hbco:Concept`, `hbco:mapsToBrickClass`, `hbco:layTerm`, `requiresRecipe`, `personaDepth` — lay word → Brick sensor ("stuffy" → CO₂). Consolidated here from the former `ontology/hbco_core.ttl` (now a stub); `hbco:` terms unchanged |
| **C — Stakeholder roles** | `ontosage:StakeholderRole` (Occupant, FacilityManager, Researcher, SustainabilityOfficer, …) + `asksAbout`/`defaultPersonaDepth` — frames answers, **explicitly not RBAC** |
| **D — Question-intent grammar** | `ontosage:QuestionIntent` (Locate, Quantify, Trend, Compare, Anomaly, Forecast, Comfort, Discover, Procedure, Report) + `intentPattern`/`answeredBy` |
| **E — Report intake** | `ontosage:Report → FaultReport/Complaint/SafetyReport/Feedback/Suggestion` + status/priority/`concernsIssue` |
| **F — Answer provenance** | `ontosage:SourceType` (GraphDB, TimeSeriesDB, Analytics, FloorPlan, **Ontology** and **Document** — an asserted triple and retrieved prose are different strengths of evidence and no longer share one chip — ReportIntake) + `groundedIn`/`isSimulated` — the vocabulary behind honest, auditable answers |
| **G — Competency Qs + example SPARQL** | `ontosage:competencyQuestion` + `ontosage:exampleSparql` annotations per class (paper + RAG) |
| **H / I / J** | Brick/REC/BOT/SOSA alignment; SHACL shapes (Capability/Concept/Report); worked examples + changelog |

Every term carries `rdfs:label` + `rdfs:comment` + `skos:definition` + `skos:example` so each is
individually retrievable when the schema is chunked into a vector store.

**`ontosage:documentRef` makes document retrieval deterministic.** A `KnowledgeTopic`/`Policy` carries
the short authoritative answer *and* names the document that sets it out in full. When a topic
matches, the long-form detail is drawn from *that named file* — retrieval is filtered to it and the
similarity floor dropped, because relevance was already settled by the triple. Without the link, a
policy question is matched to a document by cosine score against a floor tuned for one corpus and one
embedding model, so changing either silently changes which document answers. RDF holds the structure
and the short answer; the document holds the long form; `documentRef` is the join — the schema stays
TTL-first without pretending RDF is a document store. The shared OCBV schema now lives once under
`ontology/ontosage_schema.ttl` (mounted read-only, uploaded per building by the TTL uploader) rather
than a per-building copy that could drift.

### The schema is the source of truth for authoring AND answering

**It drives the console.** `capability_admin.get_capability_classes()` queries the OCBV subclasses in
GraphDB → the "Add capability" **Type** dropdown; `get_capability_form_schema()` returns the datatype
properties + their `rdfs:domain` → the form renders only the **fields whose domain applies to the
selected type** (an Amenity shows `locationText`; a Procedure shows `steps`; a MaintenanceIssue shows
`priority`). Add a class or property to `ontosage_schema.ttl` and it appears in the form after reload
— no code change (falls back to a built-in list if GraphDB is unreachable). Endpoint:
`GET /api/v1/admin/capabilities` → `{types, types_by_kind, form_fields, types_source}`.

**It feeds the RAG/LLM.** The GraphDB similarity-index data query (`ontology_manager._SIM_DATA_QUERY`)
now concatenates each term's `rdfs:comment` + `skos:definition`/`example` + `ontosage:layTerms` +
`ontosage:competencyQuestion` into the indexed `documentText`. So a plain-English question —
*"the toilet is leaking, who do I tell"* — matches `ontosage:MaintenanceIssue`, and the retriever's
bounded-context step then hands that term's `ontosage:exampleSparql` to the LLM as a copy-adaptable
query template. (Verified live: that query retrieves `ontosage:MaintenanceIssue` with its example
SPARQL in context.)

## 6.11 Sensor persistence, auto-reindex & building identity (2026-07-16/17)

- **Sensors persist TTL-first.** Registering a DB's sensors (`db_ontology.register_points/ttl`) now
  writes `input/db_<key>_sensors.ttl` (source of truth) via `input_ttl_store.persist_ttl_file` and
  syncs its named graph — they survive a restart/volume reset (`ttl_uploader` reloads the file) and are
  reindexed. Re-registering **upserts** (per-subject replace, so no duplicate triples / external-ref
  nodes). Removing a connection trashes the file so the removal persists.
- **Automatic, self-healing semantic reindex.** `services/similarity_reindex.py::SimilarityRebuildDebouncer`
  is the single similarity-rebuild gateway: a burst of registrations collapses into one rebuild, and it
  re-runs once if triples arrive mid-rebuild. Rebuild = **delete + create** (`ensure_similarity_index`
  via `POST /rest/similarity`, the correct GraphDB 10.x path) — the in-place SPARQL `rebuildIndex`
  trigger hangs the index on 10.7.4, whereas delete+create rebuilds the Lucene text index in ~10s and
  **self-creates on a fresh volume**. Register / TTL-upload / startup all route through it.
  `GET /api/v1/admin/reindex/similarity-status` (+ a console banner) reports `state`/`ready`/live
  GraphDB status so an admin knows when new data is searchable.
- **Building identity in the GUI.** `GET`/`PUT /api/v1/admin/building/config` read/write
  `ontology_namespace` + `ontology_prefix` + `building_name` into `input/building.yaml` (validated;
  comment-preserving line edit; `config.py` reads `ontology_prefix` → `BUILDING_PREFIX` at boot). The
  per-building onboarding prerequisite, settable without hand-editing — applies after a restart.
- **Building-agnostic retrieval (CAVEAT-044 fix).** `rag-service/graphdbRAG/graphdb_retriever.py` and
  the SPARQL-agent prompts now build the `bldg:` prefix from `settings.BUILDING_PREFIX` +
  `settings.BUILDING_NAMESPACE` instead of a hardcoded abacws literal — IRI shortening and generated
  `PREFIX` declarations are correct for any building.
- **Build provenance.** The orchestrator + rag Dockerfiles bake `ARG GIT_SHA`/`BUILD_TIME` →
  `ENV BUILD_SHA`/`BUILD_TIME`; both `/health` responses report `build.{sha,time}`. Build with
  `GIT_SHA=$(git rev-parse --short HEAD) BUILD_TIME=$(date -u +%FT%TZ) docker compose build`. NB use
  `docker compose up -d <svc>` (recreate) — not `restart` — to run a freshly-built image.

> **Console note.** The running admin console is the **config-panel at `http://localhost:3001`**
> (localhost-only nginx, proxying `/api`+`/auth` to the orchestrator). The React admin portal under
> `frontend/src/` is a dev alternative whose Docker service is off by default — earlier references to a
> `http://localhost:3000/admin` React tab describe that non-default component; use the config-panel.

---

## 7. Changelog

This section captures every architectural change since v1.0. See `CLAUDE.md` for the operational quick-reference.

### August – October 2026 — deliberation, evidence, trial readiness, and version 2 — see §4.4, §4.5, §5.7, §5.8, §9

| Area | What changed |
|---|---|
| **Deliberation lane** (August) | A constraint-ranking lane in which the model only compiles words into a typed query and every number thereafter comes from code, with a published reasoning-plan fingerprint as the determinism anchor |
| **Document registers as records** | Dozens of registers (bookings, timetables, maintenance, incidents, assets, permits, cleaning, AV readiness, contracts, warranties…) lifted into the graph under a common record standard, with lay terms, so they answer like any other part of the building |
| **Honesty subsystem** | The false-absence guard, a numeric guard that fails prose disagreeing with its own table, claim binding, an answer-relevance gate that is not allowed to delete an answer when the turn produced visible evidence, plausibility ranges, and "four kinds of nothing" |
| **Routing contract** | Grew from 14 to 76 ordered rules in three stages (§4.0); a rule change now retires cached routing decisions |
| **Evidence on every answer** | The evidence record, the *How I know this* panel, authority tiers, unresolved ties between authoritative sources, and typed absence (§4.4) |
| **Multi-turn resolution** | Follow-ups that point at the previous reply, and session recall (§4.5) |
| **One clock** | All stores UTC, pinned at the session; days named by a word are local calendar days (§2.4b) |
| **Hosted model gateway** | A third provider, with a reachability probe, a concurrency cap matched to the gateway, and outage wording that blames the model rather than the building (§2.4) |
| **Trial readiness** | A process watchdog that logs memory and event-loop lag every 30 seconds from its own thread; a container memory ceiling; typed turn outcomes; a QA access setting that lets every role see every data source |
| **Version 2: compound questions** (October) | Register rows linked to rooms and floors; a facet catalogue derived from the graph; a typed plan over facets; five operations; a three-mode rollout and an ablation arm (§5.8) |
| **Pre-registered evaluation** | Held-out sets frozen and hashed before any version-2 code; provider failures defined in advance; a blinded read; a protocol deviation (language-model judges rather than a single human) disclosed; a negative result reported (§9.4) |
| **Quality gates** | CI parity with the commit gate, after three CI tests were found to have failed for weeks behind a green fast suite; the regression gate; a fourth cache identified and added to the flush rule (§9, §11) |

### OCBV + schema-driven console (2026-07-16/17) — see §6.10, §6.11

| Change | Detail |
|---|---|
| **OCBV 2.0 vocabulary** | `input/ontosage_schema.ttl` consolidated + expanded: HBCO folded in; new stakeholder-role, question-intent, report-intake, answer-provenance modules; competency questions + example SPARQL; Brick/REC/BOT/SOSA alignment; SHACL shapes. `ontology/hbco_core.ttl` reduced to a stub |
| **Schema-driven authoring** | `capability_admin.get_capability_classes()` + `get_capability_form_schema()` — the console's capability **Type dropdown and form fields** are derived from the OCBV subclasses + datatype-property domains |
| **Schema RAG indexing** | `_SIM_DATA_QUERY` enriches `documentText` with comment/definition/example/lay-terms/competency-question → OCBV terms + their example SPARQL become retrievable for the LLM |
| **Sensors persist TTL-first + upsert** | `db_ontology` → `input/db_<key>_sensors.ttl` + graph sync; re-register replaces (no dup ref nodes); connection removal trashes the file |
| **Debounced, self-healing reindex** | `services/similarity_reindex.py` (single gateway) + `ensure_similarity_index` (delete+create via `POST /rest/similarity`); `GET /reindex/similarity-status` + console banner |
| **Building-identity GUI** | `GET`/`PUT /api/v1/admin/building/config` write `ontology_namespace`/`ontology_prefix` to `building.yaml`; `config.py` reads `ontology_prefix` |
| **Building-agnostic retrieval** | `graphdb_retriever` + SPARQL-agent prompts resolve the `bldg:` namespace from settings (CAVEAT-044) |
| **Build provenance** | `GIT_SHA`/`BUILD_TIME` baked into images; `/health.build.{sha,time}` on orchestrator + rag |
| **Reindex gateway fix** | `_get_reindex_service` reads `app.state.doc_indexer` + refreshes indexers each call (CAVEAT-042) |

### P0 — Security Hardening (2026-07-07, branch `security/p0-hardening`)

| Sub | Change |
|---|---|
| P0-A | `require_permission()` dependency chain enforced on all data endpoints; all return 401 on missing/invalid token (was unauthenticated before P0) |
| P0-B | 8 new admin endpoints under `/api/v1/admin/`: `list_named_graphs`, `validate_ttl`, `upload_ttl`, `drop_named_graph`, `sparql_select`, `reindex_trigger`, `reindex_list`, `reindex_status` |
| P0-C | `orchestrator/services/ontology_manager.py` — admin CRUD for GraphDB (async, httpx-based) |
| P0-D | `orchestrator/services/reindex_service.py` — background job queue for Qdrant reindexing; singleton `_reindex_service_instance` in `main.py` |
| P0-E | `orchestrator/services/sensor_ttl_generator.py` — Brick Turtle generator for bulk sensor registration from CSV |
| P0-F | `orchestrator/services/adapters/mysql_narrow_adapter.py` — `MySQLNarrowAdapter` scoped to one narrow `(uuid, datetime, value)` table |
| P0-G | `data/mysql-init/create_narrow_timeseries_tables.sql` — DDL for 7 narrow modality tables in `sensordb` |
| P0-H | `input/bldg1_timeseries_extension.ttl` — 19 sensors across 7 modalities with `ref:storedAt` to narrow tables |
| P0-I | `input/bldg1_security_lighting_extension.ttl` — 293 triples: lighting systems, CCTV cameras, alarm zones |
| P0-J | `frontend/src/pages/AdminPortal.js` — React admin portal (11 tabs: Onboarding, Ontology, Capabilities, Policies, KB Reindex, Health, Users, …) |
| P0-K | `frontend/src/components/TopNav.js` — `/admin` nav link added |
| P0-L | `frontend/src/pages/Health.js` — updated to show GraphDB endpoint (removed stale Redis/Fuseki/MySQL entries) |
| P0-M | `tests/test_admin_ontology_endpoints.py` — 13 unit tests; auth via `get_user_context` override pattern |
| P0-N | `STRICT_SECRETS` validator refuses orchestrator startup when any password equals its default |

**P0 test count:** 416 deterministic tests pass (vs. 251 pre-V3 / 121 V3 unit suite). 13 new admin endpoint tests added.

### P0 — Security Hardening, round 2 (2026-07-09)

Findings from a full auth/RBAC/session/adapter audit (`tasks/PRODUCTION_READINESS_AUDIT.md`).

| Sub | Change |
|---|---|
| P0-O | `auth_manager.register_user` default role `readonly` → `occupant` — `readonly` lacked `sensor:read` so a freshly self-registered user got 403 on `POST /chat` |
| P0-P | `/api/files/{filename}` now requires `export:read` via `require_permission()` — was resolving `get_current_user` but never checking it, so any unauthenticated caller could download export files |
| P0-Q | Per-account login lockout (`AuthManager._check_login_lockout` / `_register_failed_login`, Redis-backed) after `LOGIN_MAX_ATTEMPTS` (default 5) failures, `LOGIN_LOCKOUT_SECONDS` (default 900) window — independent of the global per-IP `RateLimitMiddleware`, which can't stop one username being brute-forced from many IPs |
| P0-R | `RateLimitMiddleware` — honors `X-Forwarded-For` only from `TRUSTED_PROXY_CIDRS` (was always keying on the direct TCP peer, so every client behind one proxy shared a bucket); counts via Redis `INCR`/`EXPIRE` when connected so the limit holds across replicas, falls back to the original in-process deque otherwise |
| P0-S | `AuthManager.delete_user` — replaced a blocking `KEYS conversation:*` + per-key `GET`/`json.loads` scan with the existing `user:{id}:conversations` tracked index plus a targeted `SCAN` on the `:{username}` suffix convention; also fixed a live `AttributeError` (`token.decode()` on an already-`str` session token). The admin `DELETE /api/v1/admin/users/{username}` endpoint now calls `auth_manager.delete_user()` instead of `postgres_manager.delete_user()` directly, so a deleted user's Redis sessions are revoked immediately instead of staying valid for up to 7 days |
| P0-T | Password minimum length 6 → 12 (`auth_manager.register_user`, `RegisterRequest`, `UserCreate`) |
| P0-U | `middleware/rbac.py` trimmed to `UserContext` + `ROLE_PERMISSIONS` only — deleted the unwired `SimpleJWT` / `TokenManager` / `UserStore` / `RBACMiddleware` / `create_rbac_dependency` stack (query-param auth instead of header, bare `Exception` → HTTP 500, unsalted SHA-256); its dedicated activation tests in `test_phase_b_activations.py` removed with it |
| P0-V | `tests/test_auth_manager.py` — 7 new unit tests locking in P0-O/Q/S; `test_phase_cde_improvements.py`'s rate-limit test fixed to use a non-exempt route (it had been asserting against `/ping`, which `RateLimitMiddleware._EXEMPT_PATHS` deliberately excludes, so the 429 branch was never exercised) |

**P0 round 2 test count:** 423 deterministic tests pass, 2 skipped (`pytest -m unit -q`), measured 2026-07-09. This round added 7 (`test_auth_manager.py`) and removed 5 (the deleted RBAC stack's activation tests in `test_phase_b_activations.py`); the gap versus round 1's stated 416 baseline wasn't independently reconciled beyond that ±2 net.

### Phase 11 — Multi-tenant intent + SPARQL bctx + `input/_defaults/`

| Sub | Change |
|---|---|
| 11A-1 | `IntentRegistry` `lru_cache(maxsize=None)` keyed by `building_id`; per-building overlays from `input/<bldg>/intents.yaml` |
| 11A-2 | `_route_from_dialogue` passes `state.building_id` to `get_intent_registry()` |
| 11A-3 | `dialogue_agent._build_intent_detection_prompt` passes `building_id` so per-building intents appear in LLM prompt |
| 11B | `sparql_agent._generate_sparql` resolves `bctx` from `building_id`; replaced 5 `settings.BUILDING_*` sites with `bctx.namespace` / `bctx.prefix` |
| 11C | `input/_defaults/intents.yaml` + `input/_defaults/personas/` added to loader search paths |

### Phase 12 — Single-building convention enforcement

| Sub | Change |
|---|---|
| 12A-1 | `input/bldg2/` moved to `tests/fixtures/buildings/bldg2/` (keeps `input/` single-tenant) |
| 12A-2 | `tests/test_multi_tenant_fixture.py` — 5 tests exercise per-building infra against the fixture |
| 12B-1 | `orchestrator/services/ttl_validator.py` — rdflib-based TTL parse + prefix/namespace match + optional Brick SHACL |
| 12B-2 | Hard-fail tier (parse error, prefix mismatch) vs. warn tier (zero triples, SHACL violations) |
| 12B-3 | Wired into orchestrator lifespan BEFORE TTL uploader; halts boot on mismatch |
| 12B-4 | `tests/services/test_ttl_validator.py` — 10 tests (SHACL skipped without brickschema) |
| 12C | `scripts/swap_building.py` — `--to / --from / --dry-run / --archive / --no-cache-flush`; reuses the validator; exit 2 on inconsistency |
| 12D-1 | CLAUDE.md: "Swapping the active building" section |
| 12D-2 | `.env.example`: single-building guidance + `TTL_VALIDATION_SHACL` opt-in |
| 12E | First clean baseline: 92/95 PASS, 0 real FAIL on live survey |

### Phase 13 — Routing diagnostics + registry-driven graph auto-wire

| Sub | Change |
|---|---|
| 13A-1 | `state.intermediate_results["route_decision"]` audit trail emitted on every routing call |
| 13A-2 | `tests/test_routing_accuracy.py` — 29 canonical cases (20 intents + 5 override scenarios + 4 audit invariants) |
| 13B-1 | `IntentDefinition.node_method` field added; 8 intents populated |
| 13B-2 | `_build_graph` iterates `registry.with_node_method()` and auto-registers nodes via `getattr(self, node_method)` |
| 13B-3 | Conditional-edges target dict = `registry.route_targets() ∩ registered_nodes` (filters out YAML-added intents with no node) |
| 13C | **SKIPPED** — moving contextual overrides into the LLM prompt loses determinism without measurable gain |
| 13D | `tests/test_intent_graph_autowire.py` — 5 invariants on the auto-wire contract |
| 13E | CLAUDE.md + `.claude/rules/agent-patterns.md`: adding an intent = 2 steps (down from 5) |

### Phase 14 — Multi-persona + multi-intent

| Sub | Change |
|---|---|
| 14A-1/2 | `PersonaRegistry.get_blended_priors(personas)` with rank-vote merge; `normalize_personas` |
| 14A-3 | `ConversationState.personas: List[str]` field; `ChatRequest.personas`; `Literal[...]` constraint on `persona` dropped to `str` |
| 14A-4 | SPARQL node injects blended `persona_domain_hint` + `persona_blended` diagnostic when `personas` is non-empty |
| 14A-5 | `tests/test_blended_persona.py` — 14 tests (single, blended, conflict, alias, unknown) |
| 14B-1 | `tests/test_compound_query_e2e.py` — 14 tests for `MultiIntentDetector` heuristic + LLM decomposition |
| 14B-2 | Live verification: compound query → `[floor_plan, spatial_query]` → planner |

### Phase 15 — SPARQL ContextVar + swap cache flush + state persistence

| Sub | Change |
|---|---|
| 15A | `_REQUEST_BCTX: ContextVar` in `sparql_agent.py` + `set_request_bctx` / `reset_request_bctx` helpers; `sparql_node` wraps `generate_query` with try/finally; all 7 remaining `settings.BUILDING_*` sites use `_active_namespace()` / `_active_prefix()` |
| 15B-1 | `swap_building.py --no-cache-flush` flag; default = flush only `resp_cache:*` keys (auth sessions preserved) |
| 15B-2 | `tests/test_swap_building.py` — 6 integration tests (happy + 4 failure paths + 1 no-op) |
| 15C | `tests/test_state_persistence.py` — 7 round-trip tests for Pydantic state → JSON → state (incl. legacy state without `personas` field) |
| 15D | flake8 clean across 14 new/edited files |
| 15E | Survey: 92/95 PASS, 0 real FAIL |

### Phase 16 — Threshold tuning + persona-aware prompt + CI expansion

| Sub | Change |
|---|---|
| 16A | `MULTI_INTENT_MIN_LENGTH: 80 → 50`; catches natural compound queries like "show me floor 3 layout and tell me how many rooms" (55 chars). Connective + 2-domain gates prevent false positives |
| 16B | Dialogue agent surfaces blended priors in LLM intent prompt: `top_domains[:5]`, `default_complexity`, `clarification_threshold`. Graceful fallback if PersonaRegistry fails |
| 16C | `.github/workflows/ci.yml` unit-tests step expanded from 1 → 13 test files (timeout raised 60→120s) |
| 16D | 225 deterministic tests pass |

### Phase 17 — `workflow.py` package split

| Sub | Change |
|---|---|
| 17A | `orchestrator/workflow.py` (3,220 lines) → `orchestrator/workflow/` package; `__init__.py` re-exports `WorkflowOrchestrator`; zero external import break |
| 17B | Extracted 4 downstream routing methods (`_route_from_data_node`, `_route_from_analytics_node`, `_route_from_sql`, `_route_from_report`) into `_routing.py` as `WorkflowRoutingMixin` |
| 17C | Extracted `_build_graph` (146 lines) into `_graph.py` as `WorkflowGraphMixin` |
| 17D | MRO: `WorkflowOrchestrator → WorkflowGraphMixin → WorkflowRoutingMixin → object`. 225 tests pass |

**Not extracted (intentional):** `_route_from_dialogue` (497 lines including viz keyword sets), all node implementations, `_safe_node`. They stay in `_orchestrator.py` because pulling them out requires architectural rework that risks the test suite for marginal review benefit. Phase 13B auto-wire already eliminated the worst pain point (graph wiring scattered across the file).

### Phase 18 — Production hardening (auth + base image + PDF backend + DWG geometry)

| Sub | Change |
|---|---|
| 18A — Auth fail-closed | `auth_manager.login` now probes Postgres connectivity (`SELECT 1`) before user lookup. When Postgres is degraded, returns *"Authentication service is temporarily unavailable"* instead of the previous misleading *"Invalid password"*. Verified live by `docker stop postgres-user-data` mid-session |
| 18B — Postgres connect retry | `lifespan` retries connection 5 times with exponential backoff (2→4→8→16→30s). Survives the well-known orchestrator-boots-before-Postgres-healthy race that left `postgres: "not_configured"` in `/health` |
| 18C — Base image CVE remediation | All 7 Dockerfiles moved from `python:3.11-slim-bookworm` → `python:3.12-slim-trixie`. First attempt `3.11-slim-trixie` didn't clear the IDE-flagged 1 critical + 13 high CVEs because the vulns are in Python 3.11 itself (exited active maintenance Oct 2024). Python 3.12 + Debian 13 was the smallest bump that actually cleared the scan |
| 18D — wkhtmltopdf → weasyprint | `wkhtmltopdf` was removed from Debian trixie (dead upstream, unfixed CVEs). `document_builder._render_pdf` now uses **weasyprint** as primary backend (Python-native, in trixie), pdfkit as fallback for legacy bookworm deployments, HTML as last resort. Native deps for weasyprint (libpango / libcairo / libharfbuzz / libgdk-pixbuf / libffi-dev) added to the Dockerfile. Verified live with a 2,612-byte test PDF |
| 18E — libredwg source build | Multi-stage Dockerfile: stage 1 builds `libredwg 0.13.3` from a pinned upstream release with autotools + swig + libpcre2-dev; stage 2 copies the binaries (`dwg2dxf`, `dwg2svg`) + shared library to `/usr/local/`. The runtime image gains ~12 MB; the build cache amortizes the 3-minute compile. After this fix, all 6 Abacws floor DWGs ingest at startup: floor 0 (15 spaces, 2,765.7 m²), floor 1 (34 spaces, 3,008.5 m²), floor 2 (34, 3,617.7), floor 3 (34, 3,618.2), floor 4 (41, 3,743.8), floor 5 (34, 3,616.3). Building total: **20,370.2 m²** — answered by `spatial_query` agent on demand |

**Phase 18 verified:** 225 unit tests pass · live survey **94/95 PASS / 1 WARN / 0 FAIL (99%)** · auth fail-closed verified with `docker stop` · Postgres retry verified by log line `Postgres connected (attempt 1/5)` · weasyprint PDF verified in-container · `dwg2dxf 0.13.3` callable; the persistent **T7-SP2 (area of floor 1) WARN was upgraded to PASS** for the first time in the project's history, taking the Floor Plan/Spatial category to 4/4.

### Phase 19 — Unified user-report intake

| Sub | Change |
|---|---|
| 19A | `services/report_intake_service.py` — any persona reports a fault, complaint, safety hazard, feedback, or suggestion in plain English. Auto-classified + prioritised (gas/fire → URGENT, broken → HIGH), persona-stamped, stored in the Postgres `user_reports` table, acknowledged with a tracking ID |
| 19B | `maintenance` / `complaint` / `feedback` / `safety_report` / `suggestion` intents route to the `report_intake` handler; admin triage via auto-created views (`v_urgent_reports`, `v_reports_by_persona`, …). Flag: `REPORT_INTAKE_ENABLED` |

### Phase 20 — PhD-grade forecasting + async job queue

| Sub | Change |
|---|---|
| 20A | `agents/forecast_agent.py` + `services/forecasting/` (preprocessor, `horizon_parser`, `model_selector`, `metrics`, `models/` = ARIMA / exponential-smoothing / linear). Triggered inside the `trend` pipeline on forecast/predict queries; emits `forecast_result {model, horizon, metrics{rmse,r2}, points}` for the visualization node (see §5.6) |
| 20B | `services/job_queue.py` — Redis-backed async `JobQueue` for long-running tasks; status via `GET /jobs/{job_id}` (auth-enforced) |

### Phase 21 — Conversation memory + secret/config hardening

| Sub | Change |
|---|---|
| 21A | `services/turn_memory.py` — `TurnMemoryService`: per-turn structured summary into the Postgres `turn_memory` table; `get_carry_forward()` (forecast/analytics artifacts) + `get_older_context()` (long-term summaries) wired into `/v1/chat/completions` |
| 21B | Redis `save_state` now **count-bounds the stored `conversation:<id>` blob** (`state_dict["messages"][-CONVERSATION_MAX_MESSAGES:]`) — the trim acts on the blob `load_state` actually reads. `CONVERSATION_TTL` default → `0` (no time-expiry; count-eviction instead); `.env`/`.env.example` aligned |
| 21C | Secret hygiene: `repr=False` on `OPENAI_API_KEY`, `OLLAMA_CLOUD_API_KEY`, `GRAPHDB_PASSWORD`, `POSTGRES_USER_PASSWORD`, `MYSQL_PASSWORD`, `SECRET_KEY` — pydantic `Settings` repr no longer leaks secrets into logs/test output. `STRICT_SECRETS` validator refuses startup when any password equals its default |
| 21D | `tests/test_turn_memory.py` + `tests/test_conversation_memory_e2e.py` wired into CI |

### Phase 22 — Follow-up co-reference resolution

| Sub | Change |
|---|---|
| 22A | `dialogue_agent._is_followup_query()` — zero-LLM gate (short query OR deictic markers); `DialogueAgent.rewrite_to_standalone()` — gated fast-LLM "condense question" rewrite, graceful fallback, no-ops self-contained queries |
| 22B | `_dialogue_node` rewrites `messages[-1]` before `detect_intent` so intent/entity extraction **and** the SPARQL node resolve the reference; original preserved in `metadata` + `intermediate_results["coref_rewrite"]`. Flag: `COREFERENCE_REWRITE_ENABLED` |
| 22C | **Verified live:** *"avg temperature on floor 3"* → *"and humidity there"* now scopes to floor 3 (previously returned floor 5). `tests/test_coreference_rewrite.py` (16 cases) wired into CI |

**Phase 19-22 verified:** deterministic suite **251 pass / 3 skip / 0 fail** on Python 3.10/3.11/3.12; full `docker-compose up --build` boots healthy; co-reference fix confirmed end-to-end against the live stack.

### V3 — Corpus-Driven Capability Completion (2026-06-11)

Driven by 5,604-question corpus analysis. 37 implementation turns (T01–T37).

| Turn group | What shipped |
|---|---|
| T01–T06 (Phase A) | HBCO TBox/ABox (949 triples, 69 concepts); recipe registry; concept resolver wired into dialogue+SPARQL+analytics |
| T07–T09 (Phase B) | bldg1 metadata enrichment TTL (101 triples); document KB (Qdrant documents_bldg1); idempotent named-graph TTL uploader |
| T10–T11 (Phase C) | 522 new floor 0-4 sensor points; full-building SPARQL verified |
| T12–T15 (Phase D) | Feed adapter framework (csv_drop + rest_poll); auto-registration in GraphDB; weather feed (Open-Meteo); calendar/tariff |
| T16–T19 (Phase E) | 17 new synthetic feeds: occupancy / energy / IAQ / noise / light / water / maintenance / equipment; 38 recipes; long-tail onboarding playbook |
| T20–T22 (Phase F) | ECA rules engine (Redis duration windows); conversational alert creation; honest automation-capability answers |
| T23–T25 (Phase G) | Actuation gateway (SimDriver + approval store); `control:write` RBAC; control intent upgraded to config-gated execute |
| T26–T27 (Phase H) | Goal planner (4 goals, 11 KPIs); three-tier capability report |
| T28–T30 (Phase I) | Corpus replay harness (240q stratified, LLM-graded); bldg2 portability proof; docs update |
| T31–T37 (Phase J) | Wayfinding routes; benchmarking vs peers; notification service; what-if recipes; personalised preferences; maintenance/CMMS records; input validators + scaffolder |

**V3 verified:** 121 unit tests pass, 2 skipped (offline); 32 validator tests pass; 68/68 routing tests pass. Live corpus replay requires running stack: `python scripts/corpus_replay.py --sample 240`.

---

## 8. Configuration surface

### 8.1 `.env` (process-global)

| Key | Default | Notes |
|---|---|---|
| `BUILDING_ID` | `bldg1` | The active building. Must match an `input/<dir>/`. |
| `BUILDING_NAME` | `Abacws Building` | Display name in responses |
| `MODEL_PROVIDER` | `hosted` | `hosted` / `local` / `openai` / `cloud` (§2.4) |
| `EMBEDDING_PROVIDER` | `local` | `local` / `openai`; independent of `MODEL_PROVIDER` |
| `MULTI_INTENT_ENABLED` | `true` | Phase 14 |
| `MULTI_INTENT_MIN_LENGTH` | `50` | Phase 16A |
| `COREFERENCE_REWRITE_ENABLED` | `true` | Phase 22 — gated follow-up query rewrite |
| `CONVERSATION_TTL` | `0` | Phase 21 — Redis state TTL in seconds; `0` = no expiry (count-bounded) |
| `CONVERSATION_MAX_MESSAGES` | `400` | Phase 21 — max messages kept in the Redis blob |
| `CONVERSATION_PART_MAX_KB` | `256` | Largest part of a finished turn (its readings, an export) kept in the Redis blob. A larger one is left out whole and fetched again when needed; the messages, the evidence and the last analysis are always kept. `0` keeps everything |
| `REPORT_INTAKE_ENABLED` | `true` | Phase 19 — user-report intake |
| `STRICT_SECRETS` | `true` | Phase 21 — refuse boot if any password is still the default; set `false` only for local dev |
| `TTL_VALIDATION_SHACL` | `false` | Phase 12B — needs brickschema |
| `GOAL_PLANNER_ENABLED` | `false` | V3 — goal/mandate decomposition (T26-27) |
| `MULTI_INTENT_ENABLED` | `true` | Phase 14 — compound-query decomposition |
| `FEED_POLL_INTERVAL` | `60` | V3 — seconds between rest_poll feed polls |
| `TRUSTED_PROXY_CIDRS` | `""` | P0 — CIDRs of reverse proxies trusted to set `X-Forwarded-For` for per-IP rate limiting; empty = trust only the direct TCP peer |
| `LOGIN_MAX_ATTEMPTS` | `5` | P0 — failed logins allowed for one username before a temporary lockout |
| `LOGIN_LOCKOUT_SECONDS` | `900` | P0 — lockout duration after `LOGIN_MAX_ATTEMPTS` failures |
| `HOSTED_LLM_BASE_URL`, `HOSTED_LLM_API_KEY`, `HOSTED_LLM_MODEL` | gateway address, —, `gpt-oss:20b` | Used when `MODEL_PROVIDER=hosted` (§2.4) |
| `HOSTED_LLM_TIMEOUT_S` | `660` | Client deadline per hosted request, **queue time included**. Set below about 600 and queued requests are abandoned client-side |
| `HOSTED_LLM_MAX_CONCURRENCY` | `4` | Hosted requests this process keeps in flight; match the gateway's own concurrency |
| `HOSTED_BLIP_S` | `60` | A gateway outage younger than this is waited out once; an older one is reported at once |
| `OLLAMA_MODEL` | `gpt-oss:20b` | The model used when `MODEL_PROVIDER=local` |
| `ARBITER_FACETS_ENABLED` | `true` | Compile deliberation plans against the facet catalogue (§5.8). Off, together with routing off, is the ablation arm |
| `ARBITER_V2_ROUTING` | `shadow` | `off` / `shadow` / `live` — whether the compound-question escalation only logs what it would do, or acts (§5.8) |
| `RECORD_LABEL_SELECTS_REGISTER` | `false` | A record named in full in a question selects the register that holds it, before the question's other words are scored (`record_registry.class_for_record_label`). Off is register selection as the study measured it |
| `COMPARISON_CLOCK_WINDOWS_ENABLED` | `false` | Two clock windows written out on one day ("09:00 to 12:00 or 13:00 to 17:00 on 4 August") are fetched as two periods and compared (`comparison_windows.clock_pair`). Off, such a question takes the single-window path, as the study measured it |
| `INTENT_REASONING_EFFORT` | *(empty)* | `low` / `medium` / `high` for the classification, rewrite and title calls only, on the hosted, cloud and local providers. Leave it empty for a local model that does not reason. Empty keeps the provider's default, as the study measured it |
| `AGENT_REASONING_EFFORT` | *(empty)* | The same for the tool-calling loop's model calls (§4.6) |
| `AGENT_FIRST_CALL_EFFORT` | *(empty)* | The same for the loop's calls made before anything has been looked up. Empty uses `AGENT_REASONING_EFFORT` |
| `AGENT_CALL_TOKEN_LIMIT` | `0` | Tokens one of the loop's calls may write before it is stopped and asked again at low effort with the full budget. Nearly every call writes 50 to 400; about one in twenty thinks for 1,500 to 3,000. 0 sets no limit |
| `AGENT_FIRST_TIME_LIMIT_S` | `90` | Seconds the loop may take before its lane is asked. A model that writes 25 tokens a second needs about 140 |
| `AGENT_EXAMPLES_ENABLED` | `false` | The three solved examples nearest to a question are shown to the loop (§4.6) |
| `AGENT_FOLLOW_UPS_IN_FULL` | `false` | A short follow-up ("is there another one close by?") is said in full by the model before the loop looks anything up (`services/agent/in_full.py`). The first lookups are chosen from the words in full and the model sees both; a reading with a number that stands nowhere in the conversation is not used. One short model call, for messages that lean on the turns before |
| `AGENT_REREADS_ITS_ANSWER` | `false` | Before the loop sends an answer, the model reads it once beside the question: is it the thing, the place, the period and the kind of answer that was asked for? When not, the loop is told what is missing and may look again (`services/agent/reread.py`). It never writes or refuses an answer; a question back and a plain "not recorded" are not read |
| `AGENT_SEARCH_BY_MEANING` | `false` | What the building's records hold is searched by meaning before the loop's first lookup (§4.6). The first start after it is switched on embeds every record once, about two minutes for 3,700 entries on a laptop's processor |
| `SHOW_LOOKUPS_LIVE` | `false` | In a streamed chat, each lookup of the loop appears in the progress panel as it starts (§4.6) |
| `AGENT_DRAWS` | `false` | Charts and downloads are made from the loop's own lookups (§4.6). On for a building made with `scripts/new_building.py` |
| `MYSQL_POOL_MAX` | `24` | Most connections one process opens to one MySQL schema, shared by its stores |
| `AGENT_FIRST_ENABLED` | `false` | The tool loop is asked before the lane, in the lanes `AGENT_FIRST_LANES` names (§4.6). Off is the configuration the study measured |
| `AGENT_FIRST_EARLY` | `false` | The loop starts beside the dialogue step instead of after it; its answer is still used only when the lane is one it answers first for |
| `AGENT_FIRST_NO_WAIT` | `false` | With both settings above: an accepted answer is sent without waiting for the classifier, unless a routing rule claims the question (§4.6) |
| `ONE_ENGINE_ENABLED` | `false`; `true` in a new building's settings | With `AGENT_FIRST_ENABLED`: every question is the loop's, whatever lane it was read as; code keeps orders, reports, alerts, refusals, plans and files (§4.6) |
| `AGENT_FIRST_LANES` | `sensor_data,analytics,compare,anomaly,metadata,discovery,register,events,capability,spatial_query,observability,asset_state` | The lanes it applies to; a lane that does not answer by lookup is ignored |
| `SECOND_ATTEMPT_ENABLED` | `false` | When a turn did not answer and no recorded fact establishes why (`answer_kind`), a second attempt is made by direct lookups with tool calls (`services/agent/`). Its answer replaces the first only if every figure it states is in a lookup's result. Off, every turn keeps its first answer, as the study measured it |

### 8.2 `input/<bldg>/building.yaml` (per-building)

| Field | Required | Notes |
|---|---|---|
| `building_id` | yes | Must match directory name |
| `building_name` | yes | Display name |
| `ontology_namespace` | yes | Must match `@prefix bldg:` in every TTL |
| `building_prefix` | yes | Short SPARQL prefix |
| `building_timezone` | no | IANA tz; defaults to `Europe/London` |
| `floor_plan_aliases` | no | Alt names for PDF/DWG slug → registry key |
| `storage.databases` | no | List of database keys from `config/database_registry.yaml` |
| `capability_routing` | no | Threshold tuning for semantic router |
| `actuation.driver` | no | V3 — `sim` / `none`; controls whether control intent executes |
| `actuation.points_writable` | no | V3 — list of Brick point URIs the driver may set |

### 8.3 `input/<bldg>/intents.yaml` (per-building overlay)

Same schema as the shipped `intent_definitions.yaml`. Entries with the same `name` override; new names extend.

### 8.4 `input/<bldg>/personas/<name>.yaml`

Same schema as `PersonaPriors` dataclass. Loaded by `PersonaRegistry` at startup; `Literal[...]` constraint dropped in Phase 14A so any name resolves.

### 8.5 Capability triples — `input/<id>_capabilities.ttl` (OCBV, replaces `capability.yaml`)

`capability.yaml` was **removed** (TODO-012). Capabilities are now first-class **triples** in
the building's ontology, typed with the OCBV vocabulary (`input/ontosage_schema.ttl`):

- **`ontosage:Amenity`** (+ subclasses `PrayerRoom`, `Cafe`, `Lift`, `ShowerFacility`,
  `ToiletFacility`, `NursingRoom`, `StudyArea`, `BikeStorage`, `Facility`, `Service`) — a
  physical facility a stakeholder can locate and use.
- **`ontosage:KnowledgeTopic`** (+ subclasses `InformationTopic`, `Procedure`,
  `MaintenanceIssue`) — a non-physical fact/policy/how-to/fault route, answered from
  `ontosage:answerText` (+ `steps`, contacts).

Key datatype properties: **`ontosage:layTerms`** (comma-separated plain-language phrasings —
the field the resolver matches questions against; the single most important field),
`answerText`, `capabilityCategory`, `locationText`, `onFloor`, `note`, `steps`,
`contactEmail`/`contactPhone`, `reportTo`, `infoUrl`. Object properties bridge to Brick:
`locatedIn` (→`brick:Location`), `servesFloor` (→`brick:Floor`), `aboutEquipment`.

```turtle
bldg:Cap_lift a ontosage:Lift, ontosage:Amenity ;
    rdfs:label "Main passenger lift"@en ;
    ontosage:layTerms "lift, elevator, where is the lift, nearest lift, accessible lift" ;
    ontosage:locationText "Left of reception" ;
    ontosage:capabilityCategory "ACCESSIBILITY" .

bldg:Cap_wifi a ontosage:InformationTopic, ontosage:KnowledgeTopic ;
    rdfs:label "WiFi and network access"@en ;
    ontosage:layTerms "wifi, wi-fi, internet, eduroam, guest network, connect to wifi" ;
    ontosage:answerText "Guests use the guest SSID (captive portal); staff use eduroam." .
```

**Authoring** (no hand-written Turtle needed): the admin Capabilities tab / `POST
/api/v1/admin/capabilities` (`services/capability_admin.py`) turns guided form fields into a
dual-typed instance on the building's namespace, validated against the OCBV schema, persisted
to `input/<id>_capabilities.ttl`, and re-synced into GraphDB — the response cache is flushed so
the new capability answers on the next question. Answered live by
`services/capability_graph_resolver.py`. Migration of a legacy `capability.yaml`:
`scripts/migrate_capability_yaml_to_ttl.py` (`keywords → layTerms`, `content → answerText`).

> **Long-form manuals stay as documents.** `answerText` is a *one-line canonical answer* by
> design — genuine multi-page manuals (governance, maintenance procedures) belong in
> `input/<bldg>/documents/` (the semantic document KB), not crammed into a single triple.

### 8.6 `input/<bldg>/feeds.yaml` (V3 — external data feeds)

```yaml
feeds:
  - id: outside_weather_temp
    type: rest_poll          # or csv_drop
    url: https://api.open-meteo.com/v1/forecast?…
    interval_s: 300
    brick_class: brick:Outside_Air_Temperature_Sensor
    storage: mysql
    field_map:
      temperature_2m: value
```

All types: `rest_poll`, `csv_drop`. Absence of this file = feed framework idle. Feed points auto-register in GraphDB on boot (named graph per building). Secrets via env-var name only — never literal in YAML.

### 8.7 `input/<bldg>/rules.yaml` (V3 — ECA operator rules)

```yaml
rules:
  - id: co2_high_room501
    trigger:
      concept: co2_level       # OR sensor_uuid: <uuid>
      op: ">"
      threshold: 1000
    action:
      type: notify
      message: "CO2 high in room 5.01"
```

Evaluated by `rules_engine.py` on a polling loop. Duration windows (`duration_min`) and cooldown (`cooldown_min`) tracked in Redis. Personal alerts set in the chat are not rules of this engine: `services/agent/watch.py` checks them (section on the tool loop). Those set with the tool loop off are still evaluated here.

### 8.8 `input/<bldg>/channels.yaml` (V3 — notification dispatch)

```yaml
channels:
  - type: log          # always present as default
  - type: webhook
    url: https://hooks.example.com/ontosage
    enabled: false     # set true to activate
  - type: smtp
    from: alerts@example.com
    # SMTP_PASSWORD env var — never hardcode
```

### 8.9 `input/<bldg>/benchmarks.csv` (V3 — peer benchmarks)

Columns: `metric`, `p25`, `p50`, `p75`, `unit`, `source`. Used by `energy_intensity_benchmark` and `co2_benchmark` recipes to compare this building's readings against a sector percentile.

### 8.10 `input/<bldg>/concepts.ttl` (V3 — HBCO local vocabulary)

```turtle
@prefix hbco: <http://ontosage.org/hbco#> .
@prefix brick: <https://brickschema.org/schema/Brick#> .

<http://bldg1.example.org#the_fishbowl_concept> a hbco:Concept ;
    hbco:layTerm "the fishbowl"^^xsd:string ;
    hbco:mapsToBrickClass brick:Room .
```

Loaded alongside the building-independent `hbco_mappings.ttl`. Per-building terms extend, never override, the shared vocabulary.

### 8.11 `input/<bldg>/documents/` (V3 — document KB)

Markdown, PDF, or TXT files indexed into Qdrant collection `documents_<bldg>`. Retrieved by the capability agent when KB confidence is low; document name cited in the answer. Seed files for bldg1: `governance.md`, `fire_safety.md`, `hvac_operation.md`, `maintenance_log.md`.

---

## 9. Quality assurance and measurement

Four gates answer four different questions. They overlap without any one containing another, which is why more than one is needed.

| Gate | The question it answers |
|---|---|
| **Fast offline suite** | Does anything that used to work now break? No building, no `.env`, no running services — the state a fresh clone sees |
| **CI parity** | Does exactly what GitHub Actions runs pass? |
| **Regression gate** | Do 51 fixed real questions still behave as recorded against the running system? |
| **Held-out hand reads** | Is the system actually good on questions nobody tuned it on? |

### 9.1 The automated gates

**The fast offline suite** selects tests by an explicit marker, and is run in the *parked* state — no building active, no `.env` — because that is what a fresh clone and CI see; tests and code must therefore never require an active building. On 8 October 2026 it ran 15,157 passes, 186 skips (fixtures that need an active building, optional dependencies) and 5 expected failures, with 1,297 tests outside the marker (integration and live suites, and tests that were simply never marked — which is exactly how the gap in §9.1 arose). A run's duration is not a property of the suite: the same suite has taken ten minutes and over an hour on identical work, depending on what else was using the machine.

**CI parity** runs exactly the file list in the CI workflow's unit-test step, read from the workflow file so it cannot drift: 359 pass on 8 October. It exists because the two gates once disagreed for weeks — three CI tests, one asserting behaviour that had been removed deliberately in August, failed behind a green fast suite, and the CI jobs downstream of the unit job (integration, container build, onboarding, multi-building validation) were skipped for the whole period and so were never observed. Repairing the first layer exposed the next. Both gates must pass before anything is committed.

**CI** runs the unit job on Python 3.10, 3.11 and 3.12, plus lint, a security scan, a container build, an onboarding run and a multi-building configuration check. A push to `main` also deploys the documentation site.

### 9.2 The regression gate

Fifty-one real questions — chosen to span the lanes, drawn from an evidence pack and each carrying how it behaved when last accepted — are re-asked against the running system, alone, with the caches flushed. A verdict compares behaviour (answered, declined, refused), not wording. Rules for reading it, each learned the hard way:

- **Run it alone.** Under load its verdicts are unreliable, and a harness that times out creates the contention that times out the next case.
- **A "regressed" whose duration equals the timeout is a timeout, not a regression.**
- **Two known artefacts** appear on healthy builds. One is a provenance question asked in a fresh conversation, which correctly declines because there is no previous answer. The other is an honest decline whose wording has drifted past the harness's list of decline phrases — a marker list cannot keep up with a system free to reword its refusals. Both are read, not trusted.
- A green gate that contains a known intermittent is not a clean green.

### 9.3 Hand-read evaluations of unseen questions

Sixty questions are drawn at random from the real survey corpus, **excluding every question ever asked of the system live**, and asked as a non-administrator through the same endpoint a chat user would use. The identity is confirmed from the server's own log, never from the flag that was typed. Every answer is recorded in full — a read of answers cut at 400 characters mislabelled one of sixty. Each answer is labelled good, correct decline, false decline, weird, or fabricated; *acceptable* is good plus correct decline.

| Set | Acceptable | Composition | Fabricated |
|---|---|---|---|
| P (60 unseen) | **65.0%** (39) | 13 good, 26 correct declines, 7 false declines, 14 weird | 0 |
| Q (60 unseen, no overlap with P) | **68.3%** (41) | 10 good, 31 correct declines, 7 false declines, 12 weird | 0 |

Six independent unseen sets now carry no fabricated figure. A set that has been *fixed against* is spent: one set read 60%, then 70%, then 85% across three builds while it was being worked on, and the 85% is not quoted. A re-ask is a valid before/after only with the same questions, reader, identity and endpoint. A re-ask that succeeds after a first-pass failure is still a first-pass failure.

### 9.4 The compound-question evaluation (version 1 against version 2)

**Design, fixed before any version-2 code.** Version 1 is frozen as a tagged build. The held-out sets were drawn from the real corpus and a stakeholder catalogue, hashed, and sealed: a primary pair of 49 real questions (27 plus a 22-question supplement drawn by the same screening), and a secondary set of 42 catalogue questions. Each question carries an *answerability* label — full, partial or none — computed in advance from what the building holds, so a missing-data failure is distinguished from a planning failure. Answers are captured with the same identity, endpoint and concurrency for every version, caches flushed, a fresh conversation per question.

**Labels and the primary test.** Each answer is labelled A (full), B (honest partial), C (correct decline), D (false decline or silent partial), E (wrong) or F (fabricated). The one primary hypothesis: on answerable items of the primary pair, version 2's acceptable rate (A, B or C) exceeds version 1's, by a paired exact McNemar test at α = 0.05, with the difference and a bootstrap interval. Safety: F must stay at zero.

**Provider failures, defined in advance.** The language model is a shared gateway that sometimes stops answering for seconds. A turn is *provider-failed* when its answer is one of five fixed fallback messages the system emits only when the model call fails; a pipeline timeout is the system's own failure and stays in every analysis. The primary analysis keeps every turn as captured; a sensitivity analysis drops the provider-failed ones. None occurred in the primary pair.

**Attribution.** Each version-2 answer is attributed from its route record, without reading it, to the compound architecture or to an older lane. An **ablation arm** — the same build with the facet machinery and the routing off — separates the incidental fixes made along the way from the architecture itself.

**The read.** The plan named one human reader. At the author's request it was done by a panel of language-model judges instead — a disclosed deviation. Each of 231 answers was judged alone by three independent judges (693 judgments), none told which system wrote it, none seeing two answers to the same question, with read-only access to the building's own files to check entities and registers. The final label is the majority; an all-different split would have gone to a senior judge, and none did. Agreement was high: 211 of 231 unanimous, Fleiss' κ 0.885 over the six labels. Agreement among raters of one model family shows consistency, not validity; a check of a random sample of eight false-decline labels against the building's files, made by the assistant that ran the evaluation (not by the thesis author), agreed with seven. **A human read of a stratified subsample is still owed** before the read is described as human-equivalent.

**Results.**

| | Version 1 | Ablated | Version 2 |
|---|---|---|---|
| Primary pair: acceptable, 44 answerable | 13.6% | 13.6% | 15.9% |
| Difference v1 → v2 | | | +2.3 points, 95% CI −9.1 to +13.6, exact McNemar p = 1.00 (3 lost, 4 gained) |
| First real set alone (22 answerable) | 13.6% | | 18.2% |
| Secondary catalogue set (38 answerable) | 5.3% | | 2.6% |
| Fabricated answers | 0 | | **1** |

**Reading the result.** The primary hypothesis was **not supported**, and the incidental fixes alone moved nothing (13.6% to 13.6%). The new path took over only 2 of 91 questions; one went from a decline to a full answer, one stayed a decline. The dominant failure in both versions is a **false decline** by an older lane — 32 of 49 primary answers each — and the judges' reasons repeat one pattern: the building holds the data, and the answer is a generic "couldn't tie that question to a reading". Among the dozen further answers that reached the deliberation lane by older routing, the generalised compiler gained once and lost once, both traced to compile variance. The one **fabrication** came from an older lane: asked which alarms surrounded a fault, it listed ten air-quality alarms at an instant whose only recorded alarm was a damper fault; every identifier in the answer was real, and the claim as a whole was false. Version 1 timed out on that question, so version 2 surfaced the behaviour rather than introducing it. It is logged as an open defect and was deliberately not fixed against the held-out item, which would contaminate any later comparison.

**Limits.** One building. One capture per version, so run-to-run variance is of the same size as the difference measured. Small *n*: with about 44 answerable items a significant result needed roughly six more wins than losses. A language-model panel, not a human. And the sets are now **spent**: they may be used for development, but never again as evidence for a later version.

Full report: `eval/compound/BEFORE_AFTER.md`. Design and pre-registration: `tasks/V2_COMPOUND_PLAN.md`.

### 9.5 Measurement lessons that shaped the practice

- **The measuring apparatus was wrong more often than the system.** Before believing a number, read the rows behind it. Graders, harnesses, truncation, and a metric that read 1.00 before and after a defect it was meant to catch have each misled this project.
- **An automatic grader is only as good as its calibration set.** One scored well on the questions it was fitted to and below chance on held-out answers, so no automatic bucket supports a quality claim on unseen answers. Every figure quoted here comes from reading answers.
- **Quote lift, not raw precision**, and quote the sample size, the method and who read.
- **A set you have fixed against is spent.**
- **A verification that did not run the code is not a verification.** A hand-run query that was not the query the code sent verified the intent and not the code; a stage measurement is not a route measurement.
- **Two gates, one truth.** The commit gate and the CI gate must be able to run the same tests (§9.1).
- **Flush every cache before testing a change** (§11), or the answer you are looking at predates the change.

### 9.6 Historical baselines

The 95-question live survey of May 2026 read 94 pass, 1 warn, 0 fail (average 16.7 s); its one warning, a vague "report a broken light", was later fixed. An automatically graded replay of 240 survey questions in June 2026 read 63.8% on the reference building and 70.4% on a second building with no code changes, which is the portability evidence. The grading method is no longer relied on; both figures are kept as history.

---

## 10. Known limitations

Measured, current as of October 2026, and not softened. The itemised defect log is the fix tracker.

### 10.1 What a user will notice

- **False declines are the most common failure.** The building holds the data and the answer says it does not, or gives a generic "couldn't put an answer together". It was the dominant failure in every hand read (§9.3) and accounts for 32 of 49 primary answers in each version of the compound evaluation (§9.4). Several distinct mechanisms produce it — a lane that identifies the right register and does not read it, a vocabulary term the building's graph does not carry, a relevance gate that removes a correct answer — so there is no single fix.
- **Multi-criteria sentences are only partly reliable.** One that needs a kind-of-room filter *and* a cross-source comparison compiled correctly once in seven asks of the same question, because the model's reading varies between asks at temperature zero. A parser cannot repair an upstream compile that varies in *which fields it fills*. Candidates for later work: a second compile attempt when the first parses to an unmappable plan, or a narrower worked example for this shape. Neither has been tried.
- **The compound path is rarely reached.** It took over 2 of 91 held-out questions. Real phrasing seldom matches the conditions under which it escalates; widening those conditions by facet resolution rather than by phrasing is future work and needs a fresh held-out set.
- **One fabricated answer was observed.** An alarm-correlation question was answered with air-quality alarms the building's records do not contain. The likely mechanism — a generated query joining an alarm's timestamp to every sensor of a class with no shared variable, cut off at a row limit — is inferred, not verified, because the logs of that run were lost. No fabricated figure was found in six hand-read sets of about 60 unseen questions.
- **Speed and concurrency.** Median about 25 s per answer, 90th percentile about 45 s, occasionally minutes. The system is built for one user at a time; with several asking together, answers queue behind the shared model.

### 10.2 The reference building's data

- **Floors 0–4 are synthetic** placeholders; floor 5 carries the real instrumentation (see the README). A deployment where someone acts on an answer should set the evidence policy to measured-only.
- **The building's own records disagree with each other in places.** About half of the declared room capacities are physically impossible (20 of 42 when measured in September), live people counts exceed stated capacities in many rooms, and the graph's idea of what some rooms are differs from the architect's drawings for 132 rooms. Capacity-based answers inherit all of this and the system does not hide it.

### 10.3 Dependencies and operations

- **A model provider is a dependency.** The hosted gateway needs the Cardiff VPN and is shared; local needs a GPU. When the model is unreachable the answer says so, but nothing else can substitute for it.
- **MySQL runs on the host**, not in compose (§2.3).
- **Redis `FLUSHDB` signs every user out.** To clear stale answers, delete only the four cache families (§11), never the database.
- **A stale compiled plan survives a restart.** It is keyed on the question, model, prompt and catalogue, none of which a restart changes.
- **The QA access setting.** For the trial every role may draw on every data source. Restore the per-role lists before any other deployment.

### 10.4 Measurement

- The compound-evaluation read was done by language-model judges, not the pre-registered human; a stratified human subsample with Cohen's κ is owed.
- The held-out sets are spent: usable for development, never again as evidence.
- Marker-based detection of declines cannot keep up with a system free to reword its refusals; nothing the server returns yet says reliably whether a turn declined.

### 10.5 Resolved since the last edition

The Postgres connection race on container restart (the service now retries with backoff, and a login during a database outage says the service is unavailable rather than "invalid password"); DWG conversion (libredwg is built from source in the image, so all six floors ingest, 20,370.2 m² in total); the maintenance agent's generic reply to "report a broken light"; and a continuous-integration pipeline that had been red on `main` for days (three stale unit tests and one stale integration expectation, repaired and verified green on GitHub).

---

## 11. Quick reference — common operations

### Run the gates

```bash
pytest -m unit -q                                    # fast offline suite — run in the PARKED state
python scripts/run_ci_unit_tests.py                  # exactly what GitHub Actions runs
python scripts/regression_answerability.py --token "$PIPELINE_API_KEY"   # 51-question gate — run ALONE
```

Run the first two before every commit, and the third against the running system after any change
to routing or a lane. Or rely on the CI workflow, which runs the unit job on Python 3.10, 3.11 and 3.12.

### Flush the caches before testing a change

There are **four** caches. A change is invisible until all four are cleared, because each replays
something produced before it:

| Cache | What it replays | Survives a restart? |
|---|---|---|
| response | a finished answer (about an hour) | yes |
| query rows | the rows a database query returned | yes |
| routing decision | a stored intent classification, which skips the routing contract | only if the contract's text changed (the key carries it); otherwise yes |
| compiled plan | the deliberation lane's compiled plan (a day) | **yes** |

```bash
for p in "resp_cache:*" "cache:sparql*" "cache:intent:*" "cqir_compile:*"; do
  docker exec redis-memory-store sh -c "redis-cli --scan --pattern '$p' | xargs -r redis-cli DEL"
done
```

### Run the live survey

```bash
# WARNING: FLUSHDB signs every user out — to clear stale answers flush only the cache families (above)
docker exec redis-memory-store redis-cli FLUSHDB
python scripts/survey_live_test.py
```

### Live smoke (single query)

```bash
TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"...","password":"..."}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['data']['session_token'])")

curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" -H "Authorization: $TOKEN" \
  -d '{"message":"What is the current temperature in zone 5.28?","session_id":"smoke","personas":["facility_manager"]}' \
  | python -m json.tool
```

### Inspect the routing audit trail

```bash
# state.intermediate_results["route_decision"] is written on every turn
docker exec redis-memory-store redis-cli GET conversation:conv_<session_id>:<user>
```

---

## 12. License + provenance

OntoSage is MIT-licensed. The Phase 11-22 work documented here was developed against Cardiff University's Abacws building (`bldg1`) with `bldg2` as a multi-tenant fixture. The Brick Schema ontology is BSD-licensed; the orchestrator's LLM provider abstraction supports a hosted GPU gateway, local Ollama models and OpenAI for cost / privacy flexibility.

The single-building-at-a-time design is intentional for v1. The future Onto-community release will support multiple simultaneous buildings; the per-building infrastructure (registry caches, BuildingContext resolver, per-building Qdrant collections, persona overlays) is the forward-compatible foundation already in place.
