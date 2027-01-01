# CLAUDE.md

Guidance for Claude Code working in this repo. Keep it lean — deep detail lives in
[ONTOSAGE.md](./ONTOSAGE.md) and [docs/](./docs/). **Read the [Notes](#notes) at the bottom first — they govern how to work here.**

---

## New session orientation (read this first)

**Current branch:** `development`, promoted to `main` by fast-forward after each validated round
(both fast-forwarded together on 2026-10-12; **QA testers pull `main`**). The v1 baseline is tag `v1.0-demo`
(`e386b78`). **History was rewritten on 2026-10-29: every commit from 2026-04-17 (`2394db2`) on has a new hash**, so a
hash quoted in this file or the tracker from that period is the old one (`ef7fbc3` is now `e2b73fb`, `8965cd1` is now
`e386b78`); `.githooks/pre-push` refuses any push that carries the old history back. **`git log --oneline -3` settles
it in one second, so read it rather than this
sentence** — it went stale twice before. **Never commit or push without the user's explicit
approval.**

**Three files every session must read** (in order):
1. `CLAUDE.md` (this file) — navigation index, debugging, workflow rules
2. `README.md` — architecture overview, stakeholder guide, data setup
3. `ONTOSAGE.md` — complete technical reference (source layout, all phases, config)

**Current state (24 December 2026):**

> This block is short on purpose. It held four months of dated history (1,400 lines), and part of
> it was stale every time it was read. That history is kept word for word in
> [`docs/history/CLAUDE_STATE_HISTORY_2026-09_to_2026-11.md`](./docs/history/CLAUDE_STATE_HISTORY_2026-09_to_2026-11.md).
> **Do not grow this block again.** A round's record goes in `docs/history/` or in its plan, and
> status is printed with the commands below, not written here.

- **Active work:** [`tasks/PLAN_2026-12-24_CONVERSATION_AND_PORTABILITY.md`](./tasks/PLAN_2026-12-24_CONVERSATION_AND_PORTABILITY.md),
  a 20-day system plan before the IMWUT resubmission of 1 February 2027. **Read its section 0d
  (review of 25 December) and sections 5 and 6 first.** Order: S1 make the tool loop sound, S2
  widen the benchmark, S3 bldg2 and bldg3, S4 catalogue, S5 loop first and conversation, S6 what
  the loop cannot do, S7 fit to run, S8 final sealed run. V12 and every earlier plan are closed
  records. What comes after it is in
  [`tasks/PLAN_2026-12-31_PRODUCTION.md`](./tasks/PLAN_2026-12-31_PRODUCTION.md) (section 0 says where it stands).
- **How a change is judged:** the keyed benchmark ([`docs/KEYED_BENCH.md`](./docs/KEYED_BENCH.md)).
  The development half while working; the sealed half once, at the end. **Never open anything
  under a `sealed/` folder or `outputs/keyed_bench/_sealed/` while changing the system.** A hand
  read of spent questions and the older automatic graders are not evidence for a change (the
  grader is below chance on unseen answers, CAVEAT-1346).
- **Every new part lands behind a flag, default off.** All flags off is the configuration the
  study measured (`v3.0-study` plus the fixes pushed since). The benchmark runs both ways.
- **Buildings:** bldg1 (Abacws, real), bldg2 and bldg3 (synthetic). bldg4 is a test fixture.
  Committed state has no building active (Workflow rule 8).
- **The study and the article:** the N=30 study measured the frozen build and is not re-run. Its
  rules are in `paper/CLAUDE.md`.
- **Live fix log:** [`tasks/FIX_TRACKER.csv`](./tasks/FIX_TRACKER.csv). Keep it current (Workflow rule 7).
- **ALL changes need the user's review and explicit approval before any `git commit` or `git push`.**

**Print the status; do not read it from a file:**

```bash
git log --oneline -3                                   # where the branch is
python -c "import csv,collections as c;r=list(csv.DictReader(open('tasks/FIX_TRACKER.csv',encoding='utf-8')));print(len(r),c.Counter(x['Status'] for x in r).most_common(5));print([x['ID'] for x in r if x['Severity']=='P1' and x['Status']=='OPEN'])"
python -c "from orchestrator.services import routing_contract as r; print(len(r.PARSE_STAGE_RULES), len(r.POST_STAGE_RULES), len(r.CONCEPT_STAGE_RULES))"
python -m scripts.keyed_bench.score --half dev --run 1   # the last development result
```

Last measured, for orientation only; re-measure before quoting: parked unit suite 15,891 pass /
0 fail (9 November 2026); regression gate 51/51 in substance (cases #37 and #70 are known
misreads); routing rules 69 parse + 4 post + 9 concept.

**Standing rules learned the hard way.** Each has its story in the history file or in
`tasks/lessons.md`.

*Measuring*

- A retry that succeeds is still a first-pass failure. Report first-pass numbers.
- Confirm who asked from the server's `[forwarded-user] … (role=…)` log line, never from the flag
  you typed. `scripts/ask_questions.py` reads `--email` only with `--v1`.
- Flush the caches before any live check (see Debugging). After a boot the publisher replays up
  to 336 hours of readings; "right now" and "last week" questions are unreliable until it ends.
- Check for a duplicated series with a distinct-uuid-per-subject count, never with fan-out
  (BUG-531).
- When a reported string stops near 100, 200 or 400 characters, suspect the tool that cut it.
- The older held-out sets (tails C to Q, T-REAL, SUPPLEMENT, T-CAT) are spent. Never print a
  corpus or bank question that a routing scan matches; give counts only.

*The gate and the suite*

- Gate: `KEY=$(grep '^PIPELINE_API_KEY=' .env | cut -d= -f2- | tr -d '\r'); python -u scripts/regression_answerability.py --token "$KEY"`.
  `--token` is not optional. Run it ALONE, with `docker stats` sampled beside it (about 2 GiB
  steady). A `REGRESSED` whose seconds equal the timeout is a timeout. Re-ask case #37 by hand
  whenever the gate decides anything. `scripts/capture_golden_baseline.py` is NOT the gate.
- Suite: `pytest -m unit -q` redirected to a file, then `echo $?` (a pipe to `tail` reports
  tail's exit code). Do not pass `-p no:logging`. Do not edit any `.py` during a run: tests that
  read source pin the tree. Do not quote a duration as a property.
- A new test file needs `pytestmark = pytest.mark.unit`, or it is outside the commit gate:
  `passed` stays put and `deselected` rises by the number of tests added (CAVEAT-1400).
- A test that imports `settings` afresh after another test has reloaded `shared.config` patches
  an object the product no longer reads (CAVEAT-1060).

*Writing files*

- Write Python with the file tools, never through a shell heredoc: `\b` has arrived as a
  backspace byte three times.
- `tasks/FIX_TRACKER.csv` is CRLF in the working tree. Append with `csv` and an explicit
  `lineterminator`, then check the row count, the malformed count, and that `git diff --stat`
  shows only the lines you added.
- Run `black` and `isort` on the files you changed, never on a whole tree.
- The repository is public. No study-form room, date, wording or answer in tests, scripts or the
  tracker.

*Data and time*

- Every store is UTC and the adapters pin `+00:00` (BUG-403). Choose the local day a word names,
  convert its bounds with `requested_interval.to_store`, compare in UTC, and convert only for
  display. When measuring MySQL by hand, set `time_zone='+00:00'`.
- **bldg1 `sensor_data` (wide) = REAL snapshot + INTENTIONAL dev-mode top-up — user-confirmed
  2026-08-13, BUG-144 resolved as by-design. Do not "fix", purge, or relabel.** The physical
  abacws sensors feed a separate real DB (3 years of readings, still collecting) that this
  dev machine does NOT receive; the user manually loaded a real snapshot (2025-01-01→
  2025-03-09) into local `sensor_data`, and `data-publisher` deliberately extends it with
  generated "latest" rows (`PUBLISH_WIDE=true` in compose) so real-time questions are
  testable during development. Everything else (all other modalities/buildings) is synthetic
  and live-generated, labeled as such. **End of development (user will do):** disable the
  generator (`PUBLISH_WIDE=false` / remove service) and repoint `database_registry.yaml`
  `database1` at the real/cloud DB. `nature: real` stays as-is throughout.
- Do not run `scripts/generate_publish_map.py`: it would delete most of the publish map
  (BUG-1142).
- A new building TTL must pass `ttl_validator.validate_building_ttls` offline before a restart.
- `docker compose up --build <svc>` rebuilds that service's `depends_on` images too, and a
  source fix is not deployed until its image carries it (BUG-343).

*Routing*

- **Routing overrides live in ONE contract**: `orchestrator/services/routing_contract.py`.
  Add or change a rule THERE, never as a new inline override in `dialogue_agent`. Its order is
  pinned by `tests/test_routing_contract.py::test_precedence_order_is_pinned` and
  `::test_concept_stage_precedence_is_pinned`; update the test in the SAME commit as a rule. The
  written count of rules has gone stale eight times, so print it (above) and do not write it.
- Every rule runs and the LAST one wins: put a corrective rule after the one it corrects.
  Measure a rule's reach on the 4,060-question bank before adding it.
- A component that fails open needs a count of how often it acted.
- **The 24 December plan adds no routing rules.** A question that reaches the wrong lane is to be
  caught by the typed result and the second attempt, not by rule number 83.


---

## Core design contract — what OntoSage IS (check every solution against this)

OntoSage is an **agentic conversational layer over one smart building's own data** — *"connect a
building's data, then ask it anything in plain English."* The points below are **non-negotiables**.
When you propose or write a solution, verify it honors every one — a solution that violates any of
these is wrong for this project even if it "works." Depth lives in `ONTOSAGE.md`.

1. **One building at a time.** v1 serves a single active building (`BUILDING_ID`). Multi-building is
   *forward-compat only* (registries keyed by `building_id`, per-building Qdrant collections + persona
   overlays) — never assume multiple live buildings, and never break the single-building path.

2. **TTL-first — the ontology is the source of truth.** If a fact can be an RDF triple, it belongs in
   the Brick/BACnet TTL, not a sidecar YAML or a code constant. Answer via SPARQL on GraphDB first;
   fall back to SQL / analytics / capability KB only for live time-series or computation RDF can't
   express. To add a capability, **extend the TTL before adding code.** Depth: the *TTL-first design
   principle* section below.

3. **No hardcoding → building-agnostic.** Core code and `shared/` carry **zero** building literals
   (namespaces, zone ids, sensor counts, areas, floor lists). Resolve everything from the active
   building: `_active_namespace()` / `bctx`, `input/database_registry.yaml`, floor-plan manifests. Any
   number in an answer is **computed live** (SPARQL `COUNT` / DWG geometry), never a frozen literal.
   Litmus test: *would this run unchanged for `bldg2`?* If not, it's wrong.

4. **Honest, grounded answers — never fabricate.** Every figure traces to live data (graph / DB / floor
   plan). If a referent doesn't exist or the data isn't loaded, **say so** (referent-existence gate,
   honest "no data") — never surface a plausible-but-wrong value. Grounding beats fluency.

5. **Any stakeholder, any purpose.** One NL interface serves facility managers, occupants, researchers,
   sustainability / safety officers, executives, visitors, students, admins. Personas bias
   *classification + response framing* only (**not** permissions). Build intent-routed, persona-framed
   features — never single-persona ones.

6. **Zero-knowledge → expert coverage.** Users need no SQL / SPARQL / schema knowledge — lay terms
   resolve via the HBCO concept resolver ("stuffy" → CO₂). The same system also serves experts (Brick
   classes, RDF types, the admin SPARQL browser). A solution must span that range and degrade gracefully.

7. **Admin-controlled access (RBAC).** Every data / config endpoint is gated by `require_permission()`;
   ontology CRUD and reindex require `system:admin`. Personas ≠ RBAC roles. **Never** add an
   unauthenticated data endpoint.

8. **Connect-data → get-answers.** A question is answerable when (a) the sensor is a triple in GraphDB
   **and** (b) its readings are rows in a registered DB, linked via `ref:hasTimeseriesId` +
   `ref:storedAt`. Both halves are required. Onboarding a source = drop TTL + register the DB + load
   rows — **no code change.**

9. **Multiple datasources, pluggable.** Time-series routes by `ref:storedAt` → adapter registry → the
   right backend. MySQL (wide/narrow), PostgreSQL, **TimescaleDB 2.11 and Cassandra 4.1 are live and
   test-covered** (TODO-143 — start them with `docker compose -f docker-compose.timeseries-backends.yml
   up -d`, seed with `scripts/seed_timeseries_backends.py`); Influx / Mongo / SQLite / Redis-TS adapters
   exist but are not yet exercised by a fixture. A new backend is **a new adapter**, never edits to the
   agents.

10. **Local or API models, independently.** `MODEL_PROVIDER` = `hosted` (any service with the OpenAI protocol) / `local` (Ollama) / `cloud` / `openai`;
    `EMBEDDING_PROVIDER` is independent. Never hardcode a provider or model — go through `llm_manager`
    + `shared/config.py`. Solutions must work under both local and API providers.

11. **`docker-compose up -d` is all you need.** The whole stack boots with one command; config lives in
    `.env` + `input/`. Don't add setup steps outside compose / `.env`, and don't assume host-installed
    tools.

---

## Commands

```bash
# Stack
docker-compose up -d                                   # start all services
docker-compose build orchestrator && docker-compose up -d orchestrator   # rebuild one
docker-compose logs -f orchestrator                    # live logs

# Health
curl http://localhost:8000/health   # orchestrator (8001 rag, 8002 code-executor)

# Tests
pytest tests/ -v                                       # all (live e2e need the stack up)
pytest -m unit            # fast / offline      pytest -m integration   # needs services
pytest tests/test_routing_accuracy.py -v               # single file
# CI deterministic suite = 363 tests collected from the file list in .github/workflows/ci.yml
# (counted 2026-10-07 on both ab6c081 and development; skip count not re-measured)

# Lint (run before commit)
black --line-length 100 orchestrator/ shared/ scripts/ tests/
isort --profile black orchestrator/ tests/
flake8 orchestrator/ shared/ scripts/ --select=F821,F823   # the only BLOCKING gate
bandit -r orchestrator/ shared/ -ll --exclude orchestrator/tests

# QA — the canonical end-to-end check (every persona × intent × flow)
python scripts/ontosage_qa_suite.py            # full battery → scripts/outputs/qa_run_<ts>.{json,md}
python scripts/ontosage_qa_suite.py --quick    # fast sample
python scripts/ontosage_qa_suite.py --ids RI05,VZ01 --convos CONV5   # targeted re-test
```

### Onboard / swap a building
Everything after the first two commands is done in the console (`http://127.0.0.1:3001`, **Get started**).
```bash
python scripts/new_building.py --help      # a new building's folder, .env.<id> and compose file, from config/building_template/
python scripts/read_back.py <folder>      # what is read in its files, and what cannot be used (nothing has to run)
python scripts/use_building.py <id> --dry-run   # then without --dry-run: puts the active one away, takes <id> out
# Earlier swap CLI (v1 serves one building at a time):
python scripts/swap_building.py --to bldg2 --dry-run    # validate (TTL @prefix bldg: ↔ ontology_namespace)
python scripts/swap_building.py --to bldg2 --archive    # apply: update .env, archive old, flush resp_cache
docker-compose restart orchestrator                     # TTL validator runs first; hard-fails on mismatch
```

### "Run building N" — the swap-by-rename procedure Claude executes on request

When the user says **"run building 1" / "run bldg2" / "switch to bldg3"** (any phrasing),
perform this EXACT sequence — never skip the down step, never guess identities:

1. **Identify the current active building** (if any): `grep BUILDING_ID input/env.building`.
   If `input/` doesn't exist, all buildings are parked — skip to step 3.
2. **Down the running stack FIRST** — renaming while up breaks the bind mounts
   (`/app/input` goes empty, CAVEAT-088/verified 2026-07-30):
   `docker compose -p ontosage_<oldN> down`. If the canonical `.env` is already gone,
   the BUILDING_ID guard blocks interpolation — pass the env explicitly:
   `docker compose --env-file .env<oldN> -p ontosage_<oldN> -f docker-compose.bldg<oldN>.yml down`
3. **Park the old active set** (names must match its OWN identity, read from
   `input/env.building` — never assume): `input/`→`bldg<oldN>/`, `.env`→`.env<oldN>`,
   `docker-compose.yml`→`docker-compose.bldg<oldN>.yml`
4. **Activate the target**: `bldg<N>/`→`input/`, `.env<N>`→`.env`,
   `docker-compose.bldg<N>.yml`→`docker-compose.yml`
5. **Sanity before boot** (all three must agree on bldg<N>): `.env BUILDING_ID` ==
   `input/building.yaml building_id` == `input/env.building BUILDING_ID`, and
   `.env COMPOSE_PROJECT_NAME` == `ontosage_bldg<N>`.
6. `docker compose up -d`, then poll `http://127.0.0.1:8000/health` until 200.
   Cold GraphDB warm-up can take minutes — ontology init self-heals (retry after TTL
   ingestion + ~7-min backstop, BUG-100). Then verify isolation: GraphDB triple count
   in the building's own namespace > 0 and other buildings' namespaces == 0;
   `data-publisher` env `MYSQL_DATABASE` matches the building's DB.
6b. **A building not booted in a while runs STALE IMAGES, and a source fix is not
   deployed until its image carries it** (BUG-343). Compose tags images per project
   (`ontosage_bldg<N>-<service>`), and neither `restart` nor a plain `up -d` rebuilds
   one that already exists. bldg3 booted a four-week-old rag-service and silently
   resumed the context-less ingestion that caused the 20M-triple bloat — source
   correct, suite green, deployed thing broken. Check with
   `docker compose images <service>` (the CREATED column), and rebuild anything older
   than the fix you rely on. Then measure the SYMPTOM rather than trusting the fix:
   `python scripts/certify_building.py --expect bldg<N> --preflight-only` reports
   timeseries reference fan-out, which must be ~1.00 copies/UUID. Above ~1.5 the graph
   holds duplicates: back up, prove the loss is zero with a **subject-level** diff
   (live IRI subjects vs everything `input/*.ttl` names — inference cannot confound
   that, type counts can), then drop, delete `volumes/<id>/artifacts/.ttl_uploads.json`
   so the SHA skip does not suppress re-upload, and restart the orchestrator.
7. **Flush the response cache** before any testing:
   `docker exec redis-memory-store sh -c 'redis-cli --scan --pattern "resp_cache:*" | xargs -r redis-cli DEL'`

**Input layout — FLAT is canonical.** The active building's files sit directly under
`input/`: `input/building.yaml` + `input/*.ttl` (required — incl. `<id>_capabilities.ttl`
for `ontosage:Amenity`/`KnowledgeTopic` triples); `*.dwg`, `*.pdf`,
`intents.yaml`, `documents/` (uploaded manuals), `personas/` (optional). The nested form
`input/<id>/…` is still supported as a *fallback* (staging / future multi-building). All
per-building loaders resolve paths via `shared/building_paths.py`
(`resolve_building_file`/`resolve_building_dir` — nested first, then flat), so don't hardcode
either form. Swap exits non-zero if neither layout exists, `building.yaml` lacks required keys
/ `building_id` ≠ declared id, or a TTL prefix disagrees with `ontology_namespace`.

> **Sensor data belongs in a database, not in `input/`.** `input/` holds metadata/config only.
> Time-series readings live in a DB (MySQL/Postgres) and are referenced from the ontology via
> `ref:hasExternalReference → ref:TimeseriesReference (ref:hasTimeseriesId + ref:storedAt)`.
> Raw CSV sensor files in `input/` are deprecated — see
> `tasks/IMPLEMENTATION_PLAN_FLAT_LAYOUT_AND_DATA_PIPELINE.md` (Workstream B).

**V3 per-building optional files** (validators in `services/input_validators.py`):
`feeds.yaml` (live data sources), `recipes.yaml` (override/extend), `rules.yaml` (ECA alerts),
`channels.yaml` (notification dispatch), `benchmarks.csv`, `concepts.ttl` (lay-term overlay),
`documents/` (policy/manual KB). All optional — absent = feature silently skipped.

```bash
# Corpus replay — measure answerable share (requires live stack)
python scripts/corpus_replay.py                    # 240q stratified (40 per L1-L6)
python scripts/corpus_replay.py --sample 60        # quick smoke test
python scripts/corpus_replay.py --out-prefix <ts>  # resume a previous run
```

---

## Architecture

`orchestrator/workflow/` is a **LangGraph** state machine (package: `_orchestrator.py` = nodes
+ `_route_from_dialogue`; `_graph.py` = `_build_graph`/`_safe_node`; `_routing.py` = downstream
routes). Per request:

```
POST /chat (or /v1/chat/completions)
  → [co-reference rewrite]  → dialogue (intent + entities)  → route
  → sparql → sql → analytics/forecast → visualization        (data flows)
  → capability / floor_plan / spatial / report_intake / control / planner  (standalone)
  → response → [persist memory]
```

- **Nodes auto-register** from `orchestrator/intents/intent_definitions.yaml` (no graph edits to add an intent).
- **dialogue** (`agents/dialogue_agent.py`): LLM classifies intent + extracts entities; runs the
  co-reference rewrite and the capability semantic-router probe first.
- **sparql** (`agents/sparql_agent.py`): SPARQL gen+exec on GraphDB (7200), RAG fallback (8001); returns UUIDs.
- **sql** (`agents/sql_agent.py`): time-series by UUID via storage adapters (MySQL bldg1).
- **analytics** (`agents/analytics_agent.py`): LLM Python → sandboxed `code-executor` (8002).
- **forecast** (`agents/forecast_agent.py` + `services/forecasting/`): multi-model (ARIMA/ETS/linear), runs inside the `trend` pipeline.
- **floor_plan / spatial** (`agents/floor_plan_agent.py`, `spatial_agent.py`): PDF/DWG manifests; no LLM for spatial.
- **capability** (`agents/capability_agent.py`): single TTL-first chain — live metrics → ontology capability **triples** (`ontosage:Amenity`/`KnowledgeTopic` via `CapabilityGraphResolver`) → uploaded documents (Qdrant `documents_<bldg>`) → honest "no info". No `capability.yaml` / Qdrant capability-KB (removed, TODO-012).
- **report_intake** (`services/report_intake_service.py`): fault/complaint/safety/feedback/suggestion → `user_reports`.
- **sql adapters** (`services/adapters/`): `registry.py` routes by `ref:storedAt` key → `mysql_adapter.py` (wide `sensor_data` table) or `mysql_narrow_adapter.py` (narrow `(uuid, datetime, value)` per-modality tables — P0 addition).

**P0 additions** (all behind `system:admin` RBAC):
- **Admin endpoints** (`main.py` — 8 new routes under `/api/v1/admin/`): ontology CRUD + Qdrant reindex job queue.
- **Ontology manager** (`services/ontology_manager.py`): async GraphDB admin via httpx — list/validate/upload/drop named graphs + SELECT browser.
- **Reindex service** (`services/reindex_service.py`): background job queue for re-embedding capability/documents/floor_plans into Qdrant. Singleton `_reindex_service_instance` in `main.py`.
- **RBAC** (`middleware/rbac.py`): `require_permission(perm)` → `get_user_context` dependency chain; all data endpoints now return 401 without valid session.
- **Admin React portal** (`frontend/src/pages/AdminPortal.js`): 11-tab UI at `/admin` (Policies added by
  V5-T43; **Onboarding** added by TODO-072 and now the default tab); backed by the admin endpoints above.
- **GUI-only onboarding** (`services/onboarding_status.py`, `GET /api/v1/admin/onboarding/status`,
  `components/admin/OnboardingTab.js`): a building is onboarded end-to-end through the console —
  identity → TTL → datasource → documents → floor plans — with per-step readiness read from the LIVE
  system (spaces in the graph; declared sensors vs UUIDs that actually have rows; share of floor-plan
  spaces linked to an IRI), never from a checklist. `identity` and `ontology` are blocking; the rest
  narrow what can be answered rather than breaking it.

**V3 additions** (all config-driven, zero code for new buildings):
- **HBCO concept resolver** (`services/concept_resolver.py`): lay-term → Brick class + recipe via `ontology/hbco_core.ttl` + `hbco_mappings.ttl`; per-building overlay `input/<id>/concepts.ttl`. Injected into dialogue + SPARQL + analytics.
- **Feed framework** (`services/feeds/`): config-driven live data — `rest_poll`, `csv_drop` adapters; point auto-registration in GraphDB; `input/<id>/feeds.yaml`.
- **ECA rules engine** (`services/rules_engine.py`): standing event-condition-action rules evaluated against telemetry; `input/<id>/rules.yaml`; notification dispatch via `services/notification_service.py` + `input/<id>/channels.yaml`.
- **Actuation gateway** (`services/actuation/`): `ActuationDriver` ABC → `SimDriver` (log-only, Postgres `actuation_log`) → `ActuationRegistry`; `input/<id>/building.yaml` `actuation:` block.
- **Goal planner** (`services/goal_planner.py`): mandate decomposition ('make eco-friendly') → KPI sub-queries; `config/goals.yaml`; `GOAL_PLANNER_ENABLED` flag (default false).
- **Notification service** (`services/notification_service.py`): routes rule alerts and user requests to log/webhook/smtp channels from `input/<id>/channels.yaml`.
- **Recipe registry** (`services/recipe_registry.py`): threshold/range/aggregate/benchmark/estimate recipes; `config/recipes.yaml` + per-building overlay.
- **Document indexer** (`services/document_indexer.py`): SHA-idempotent ingestion of `input/<id>/documents/` into Qdrant `documents_<bldg>`.

Full design, all phases, and the floor-plan PDF+DWG pipeline: **[ONTOSAGE.md](./ONTOSAGE.md)**.

### Conversation memory & co-reference
- **Memory** (`services/turn_memory.py`): Redis `conversation:<id>` holds recent state, **count-bounded**
  to `CONVERSATION_MAX_MESSAGES` with **no time-expiry by default** (`CONVERSATION_TTL=0`). Postgres
  `turn_memory` keeps per-turn summaries + **carry-forward** of `forecast_result`/`analytics_result`
  (so "now plot that" works). Long-term context injected on `/v1/chat/completions`.
- **Co-reference**: `dialogue_agent.rewrite_to_standalone()` rewrites follow-ups
  ("…humidity *there*?") to self-contained queries before classification (`COREFERENCE_REWRITE_ENABLED`).

### Shared state
All nodes read/write one `ConversationState` (`shared/models.py`); `intermediate_results: Dict` is the
data bus. **Reserved keys — never overwrite another node's key:**
`intent`, `entities`, `time_range` (dialogue) · `sparql_result` (sparql) · `sql_result`, `sensor_metadata` (sql; **not** `uuids` — that name is a local, never a bus key)
· `analytics_result` (analytics — **not** `analytics_output`, which nothing writes; BUG-510) · `visualization_path` (visualization) · `concepts` (concept_resolver)
· `recipe_hints` (concept_resolver → analytics) · `control_result` (control) · `goal_plan` (planner)
· `session_summary` (main._inject_session_summary, before the graph — the rolling session summary,
read by `rewrite_to_standalone`, cleared by `_response_node`)
· `answer_kind` (`_response_node`, via `services/answer_kind.py` — the kind of answer this turn
gave and whether a refusal is established; record-only, returned on `/v1` as `ontosage_answer_kind`)
· `error` (_safe_node on failure).

### Storage
| Store | Port | Purpose |
|---|---|---|
| GraphDB | 7200 | Brick/BACnet RDF ontology (SPARQL) |
| MySQL | 3306 | Sensor time-series (UUID-keyed) |
| PostgreSQL | 5433 | Users + RBAC + `turn_memory` + `user_reports` |
| Redis | 6379 | Conversation state (count-bounded) + `resp_cache:*` (1h) + `cache:embed:*` (24h) + async job queue |
| Qdrant | 6333 | `floor_plans`, `capability_<bldg>`, `user_memory` |
| MongoDB | 27017 | Full chat transcripts (OpenWebUI) |

### Providers & auth
- `shared/config.py` is the single source of truth. `MODEL_PROVIDER` = `hosted` (any service with the OpenAI protocol) / `local` (Ollama) / `cloud` / `openai`;
  `EMBEDDING_PROVIDER` = `openai` (1536-d) / `local` (MiniLM 384-d) — independent.
- `STRICT_SECRETS=true` refuses startup on default passwords; secrets masked in `Settings` repr.
- `auth_manager.py`: Argon2id + Redis sessions (7-day). RBAC (`middleware/rbac.py`): 6 roles × 20 perms;
  protect endpoints with `require_permission()`.

---

## Quick Navigation Index

First `Read` target for a task — go straight to the symbol (line numbers drift; search the symbol).

| Task | File · symbol |
|---|---|
| Intent routing (all branches + overrides) | `workflow/_orchestrator.py` · `_route_from_dialogue` |
| Register node / graph wiring | `workflow/_graph.py` · `_build_graph` |
| Intent classification + entity extraction + overrides | `agents/dialogue_agent.py` · `detect_intent`, `_parse_llm_response` |
| Co-reference rewrite | `agents/dialogue_agent.py` · `rewrite_to_standalone` |
| Capability / control / report-intake detection | `services/semantic_router.py` · `is_*`, `report_intake_intent` |
| SPARQL gen/exec + RAG fallback | `agents/sparql_agent.py` · `generate_query`, `_retrieve_context` |
| SQL time-series | `agents/sql_agent.py`; adapter routing `services/adapters/registry.py` |
| Analytics / forecast | `agents/analytics_agent.py`; `agents/forecast_agent.py` + `services/forecasting/` |
| Visualization | `workflow/_orchestrator.py` · `_visualization_node`; a chart's title, axis and unit from the sensors drawn: `services/chart_words.py` · `title_and_axis` |
| Floor plan / spatial | `services/floor_plan_registry.py`, `floor_plan_pipeline.py`, `dwg_pipeline.py`; `agents/spatial_agent.py` |
| Conversation memory | `services/turn_memory.py`; `redis_manager.py` · `save_state`/`load_state` |
| Capability triples (Amenity/KnowledgeTopic) | `services/capability_graph_resolver.py`; `agents/capability_agent.py`; author via `services/capability_admin.py` (`POST /api/v1/admin/capabilities`) / OCBV `input/ontosage_schema.ttl` |
| Document KB (policy/manual) | `services/document_indexer.py`; `agents/capability_agent.py` · `_search_documents` |
| Grounding guard (no unrelated content as answers) | `services/grounding_guard.py` · `is_on_topic`, `filter_on_topic`, `enablement_hint` |
| Referent existence gate (zones/floors/spaces/equipment/measurands) | `services/referent_resolver.py` · `detect_typed_referent`, `ReferentResolver.resolve` |
| Report intake | `services/report_intake_service.py` |
| Response formatting | `workflow/_orchestrator.py` · `_response_node` |
| Kind of answer (did the turn answer; is a refusal established) | `services/answer_kind.py` · `stamp`, `classify`; returned as `ontosage_answer_kind` |
| Tool loop asked before the lane (`AGENT_FIRST_ENABLED`, `AGENT_FIRST_LANES`) | `services/agent/first_attempt.py` · `wanted`, `run`; `workflow/_orchestrator.py` · `_agent_first_node`, `_respond_from_loop` |
| Personal alerts set in the chat (with `AGENT_FIRST_ENABLED`) | `services/agent/watch.py` · `goes_on`, `turn`, `check`, `told`; `main.py` · `_with_their_alerts` |
| Charts and files made of the loop's own lookups (`AGENT_DRAWS`) | `services/agent/drawn.py` · `asked`, `make`, `picture_of`, `words_beside` |
| Search by meaning over everything held (`AGENT_SEARCH_BY_MEANING`) | `services/agent/by_meaning.py` · `everything`, `nearest`; `other_lookups.py` · `entries` |
| Lookups made at once because a question's shape names them | `services/agent/first_attempt.py` · `lookups_known`; `running.py`, `savings.py`, `spikes.py`, `by_hour.py`, `quiet_places.py`, `wasted.py` · `lookups` |
| What the building does and does not do (`ontosage:BuildingFunction`) | `ontology/record_documents/building_function.yaml`; `documents/building_function_register.md`; `services/agent/registers.py` · `in_this_building` |
| Unseen question sets, two versions graded blind | `scripts/keyed_bench/fresh.py` · `draw`, `ask`, `pack`, `tally`; scores in `tasks/SCORES.csv` |
| Rooms booked and standing empty now | `services/agent/booked_empty.py` · `asked`, `side_by_side`, `look` |
| "Upstairs" and "the upper floors" as places | `services/agent/upstairs.py` · `floors`, `read` |
| "Which room do you mean?" asked once only | `services/agent/asked_once.py` · `kind_asked_about`, `context` |
| What the building does by itself, and what it does not, said the right way round | `services/agent/functions_here.py` |
| When people arrive, how clean the air is, open safety alarms | `services/agent/arrivals_air_alerts.py` · `lookups` |
| The busiest and the quietest day among those the building was open | `services/agent/open_days.py` · `beside` |
| A holiday closure said last when nobody asked whether it is open | `services/agent/closures.py` · `said_last` |
| One way out cannot be used: the procedure and the marked fire exits, never a refuge as the exit | `services/agent/way_out.py` · `lookups`, `objection` |
| Is it safe to be here; whom to ring; leaks; ideal levels | `services/agent/first_attempt.py` · `lookups_known`; `second_attempt.py` · `calls_it_safe_or_not` |
| When the generated building is empty (opening hours, closures) | `services/building_calendar.py` · `refresh_calendar`; `mysql-dummy-publish-dev/sensor_signal.py` · `shut`; `scripts/empty_while_closed.py` |
| The console's building pages (files, model from lists, records, readings, opening hours, access, people) | `orchestrator/admin_building.py` · `router`; `services/building_files.py` · `save`, `check`, `unpack`; `config/building_files.yaml` (what every file is for); page `config-panel/html/building.js` |
| A model from three lists; a register as a spreadsheet; an export of readings | `services/model_tables.py`; `services/register_tables.py`, `config/record_columns.yaml`; `services/readings_load.py`, `readings_admin.py` |
| Meters that count up | `services/agent/running_total.py` |
| The rate of a supply, what a period cost, a tariff used past its end | `services/utility_cost.py` · `pick_tariff`; `services/agent/tariffs.py` · `lookups`, `still_in_use` |
| Questions that got no answer, for the manager | `services/unanswered.py` · `outcome_of`, `questions` |
| One account for the console and the chat | `services/openwebui_sync.py`; the chat's own requests: `services/chat_chores.py` |
| Slow looks of the console, shared for a minute | `services/shared_looks.py` · `looks`; forgotten in `main._after_graph_change` |
| Settings saved in the console, read at the start | `shared/saved_settings.py` |
| The language models an owner has saved, which one is in use, which one stands in | `services/saved_models.py`; `admin_models.py` · `router`; page `config-panel/html/models.js`; `config/model_services.yaml` (the services offered); guide `docs/MODELS.md` |
| "Try it": address, key, model, an answer, a lookup call | `services/model_check.py` |
| Settings a served model refuses, learnt from its own error | `services/model_dialect.py`; `llm_manager.py` |
| Reaching a model on another machine; serving one on a GPU server | `model-tunnel/` (compose service `model-tunnel`, profile of the same name); `model-server/` is the owner's own, git-ignored since 1 January 2027: never commit it |
| Which turns stay with code when the tool loop is the one engine (`ONE_ENGINE_ENABLED`: off by default, on in a building's settings; measured in `tasks/ONE_ENGINE_2027-01-01.md`) | `services/agent/one_engine.py`; asked by `first_attempt.py` · `wanted` |
| The site's reference pages of files and registers | `scripts/files_reference.py --to ../OntoSage-docs.github.io/_docs` |
| What a served model is shown of a tool | `services/agent/spelled_out.py` · `spelled_out`; `llm_manager.py` · `_tool_request` |
| Second attempt by tool calls (`SECOND_ATTEMPT_ENABLED`) | `services/agent/second_attempt.py` · `wanted`, `run`, `decide`; `toolbox.py`; `loop.py`; `llm_manager.py` · `generate_with_tools` |
| Two periods in one question | `services/comparison_windows.py` · `resolve_pair`, `clock_pair`; `comparison_lane.py` · `try_compare` |
| Keyed benchmark (how a change is judged) | `scripts/keyed_bench/` · `generate`, `ask`, `score`, `rekey`; `docs/KEYED_BENCH.md` |
| Config / env vars | `shared/config.py` · `Settings` |
| State / models | `shared/models.py` · `ConversationState`, `FloorPlanManifest`, `Space`, `Block` |
| FastAPI app / endpoints / lifespan | `orchestrator/main.py` |
| Services / ports | `docker-compose.yml` |
| HBCO concept resolution | `services/concept_resolver.py` · `resolve`; `ontology/hbco_core.ttl`, `hbco_mappings.ttl` |
| Feed framework (live data) | `services/feeds/registry.py` · `FeedRegistry`; `input/<id>/feeds.yaml` |
| ECA rules engine | `services/rules_engine.py` · `RulesEngine`; `input/<id>/rules.yaml` |
| Notification dispatch | `services/notification_service.py`; `input/<id>/channels.yaml` |
| Actuation gateway | `services/actuation/registry.py` · `ActuationRegistry`; `sim_driver.py`; `approval_store.py` |
| Recipe registry | `services/recipe_registry.py` · `RecipeRegistry`; `config/recipes.yaml` |
| Goal planner | `services/goal_planner.py` · `GoalPlanner`; `config/goals.yaml` |
| Input validators | `services/input_validators.py` · `validate_building_input` |
| Per-building config validators | `scripts/swap_building.py` · `_check_optional_configs` |
| **P0 — Admin portal endpoints** | `orchestrator/main.py` · `list_named_graphs`, `validate_ttl_endpoint`, `upload_ttl_endpoint`, `drop_named_graph_endpoint`, `sparql_browser`, `trigger_reindex`, `list_reindex_jobs`, `get_reindex_job` |
| **P0 — GraphDB admin CRUD** | `services/ontology_manager.py` · `list_named_graphs`, `validate_ttl_text`, `upload_ttl`, `drop_named_graph`, `run_sparql_select` |
| **P0 — Qdrant reindex jobs** | `services/reindex_service.py` · `ReindexService`, `start`, `status`, `list_jobs`, `_run` |
| **P0 — Narrow MySQL adapter** | `services/adapters/mysql_narrow_adapter.py` · `MySQLNarrowAdapter`, `build_timeseries_query`, `get_columns` |
| **P0 — Sensor TTL generator** | `services/sensor_ttl_generator.py` · `generate_timeseries_ttl`, `parse_sensor_csv` |
| **P0 — RBAC auth dependency** | **`main.py`** · `get_user_context`, `require_permission` (the LIVE session→permission gate); `middleware/rbac.py` provides `UserContext` + `ROLE_PERMISSIONS` only — the rest of that module (`TokenManager`/`create_rbac_dependency`/`RBACMiddleware`) is unwired legacy, do not use |
| **P0 — Admin React portal** | `frontend/src/pages/AdminPortal.js` (11 tabs: Onboarding, Ontology, Capabilities, Policies, …) |
| **Onboarding readiness (GUI-only build)** | `services/onboarding_status.py` · `collect_status`; `main.py` · `onboarding_status`; `components/admin/OnboardingTab.js` |
| **P0 — Narrow table DDL** | `data/mysql-init/create_narrow_timeseries_tables.sql` (7 tables in `sensordb`) |
| **P0 — TTL extensions** | `input/bldg1_timeseries_extension.ttl` (19 sensors) · `input/bldg1_security_lighting_extension.ttl` (293 triples) |

---

## Intents & routing

Canonical list: `orchestrator/intents/intent_definitions.yaml` (per-building overlays:
`input/<id>/intents.yaml`). 29+ intents grouped `data` (sparql→sql→…), `standalone`, `meta`.
Families: sensor_data, analytics, metadata, discovery, report, anomaly, compare, export, recommend,
trend/forecast, compliance, floor_plan, spatial_query, capability, control, alert, planner,
report-intake (maintenance/complaint/safety_report/feedback/suggestion), general/greeting/clarification,
automation_capability, preference_management, lab_booking (bldg1 overlay).

**Routing precedence rules to preserve** (deterministic overrides in `dialogue_agent._parse_llm_response`
+ `_route_from_dialogue`):
- Fault/suggestion/safety **statements** ("the toilet is leaking", "Suggestion: …") → report-intake, **beating** the capability KB router. Questions ("is the lift broken?") are NOT reports.
- Comfort **questions** ("is it too warm?") → analytics, **not** complaint.
- Actuation/external-action ("open the windows", "email it") → `control` → **decline**; never floor_plan/maintenance.
- "show me floor N / where is room X" → floor_plan; "how many / area / adjacent" → spatial_query; data + floor N → data wins.

### Add an intent (2 steps, no graph edits)
1. Append to `orchestrator/intents/intent_definitions.yaml` (`pipeline_group`, optional `route_target`, `node_method`).
2. Implement `async def _my_node(self, state) -> ConversationState` on `WorkflowOrchestrator` in `workflow/_orchestrator.py`.

Restart — edges + routing auto-wire. A YAML intent with no `node_method` safely falls through to
`response`. Patterns to follow: `.claude/rules/agent-patterns.md`. SPARQL: `.claude/rules/sparql-patterns.md`.

---

## TTL-first design principle

**Goal:** answer the 6,117 questions in `paper/Survey analysis and results/` using OntoSage with minimum additional files. The Brick/BACnet `.ttl` files are the **primary source of truth** for everything a building knows about itself.

Rules to follow in every development decision:

1. **TTL before YAML.** If a fact about the building can be expressed as an RDF triple in the ontology, put it there — not in a sidecar file. Sidecar YAML is for *operational config* (thresholds, auth, routing overrides) that doesn't belong in the ontology. (Capabilities followed this to completion: `capability.yaml` was removed (TODO-012) and replaced by `ontosage:Amenity`/`KnowledgeTopic` triples authored via the admin Capabilities GUI or the OCBV TBox.)
2. **Extend the TTL, don't bypass it.** When OntoSage can't answer a survey question, the first fix is to add the missing triples (sensors, equipment, relationships, metadata) to the `.ttl` — not to add a hard-coded capability entry or a special-case code path.
3. **SPARQL is the query path.** New question types should be answerable via SPARQL against GraphDB. Only fall back to the capability KB (Qdrant), SQL adapters, or analytics when the question requires live time-series data or computation that RDF cannot express.
4. **Minimum additional files.** Each new capability should add at most one file: the enriched `.ttl`. New `feeds.yaml`, `rules.yaml`, `channels.yaml` entries are for live-data and alerting — not for answering static/structural questions.
5. **`T5_new_capability_gaps.csv`** (`paper/Survey analysis and results/outputs/master table analysis/`) is the engineering backlog. Each row that says `requires_extension` maps to a missing TTL property or an unmapped sensor. Fix it there before adding code.

This principle is grounded in the pre-design survey corpus (6,117 questions, 96 participants). The architecture coverage crosswalk (`tasks/architecture_coverage_crosswalk.csv`) shows which question clusters are already served by the existing TTL and which gaps remain.

---

## Workflow rules
1. **Plan first** for non-trivial work (3+ steps / architectural). Re-plan if it goes sideways.
2. **Subagents** only when the user asks; one focused task each.
3. **Self-improvement**: after any correction, capture the pattern in `tasks/lessons.md`.
4. **Verify before done**: run tests/QA, check logs, prove it. "Would a staff engineer approve?"
5. **Elegance, balanced**: ask for the cleaner way on non-trivial changes; don't over-engineer simple fixes.
6. **Autonomous bug-fixing**: given a bug/log/failing test, fix it directly.
7. **Fix tracker — always keep current**: [`tasks/FIX_TRACKER.csv`](./tasks/FIX_TRACKER.csv) is the
   living log of every bug/caveat/fix over time. **Whenever you fix a bug or resolve a caveat**,
   update its row (`Status` → `FIXED`/`DEPLOYED`/`VERIFIED_LIVE`, fill `Date_Resolved` +
   `Verification`). **Whenever you find a new bug/caveat**, add a row (next `FIX-`/`CAVEAT-` id,
   `Status: OPEN`). Non-optional — it is the single source of truth for what has been fixed.
   Design/why-notes for open items live in the matching plan (e.g.
   [`tasks/GROUNDING_AND_HONESTY_FIXES_PLAN.md`](./tasks/GROUNDING_AND_HONESTY_FIXES_PLAN.md)).
8. **PARK ALL BUILDINGS BEFORE EVERY COMMIT/PUSH** (non-negotiable). The repo's canonical
   committed state has **NO active building**: `input/`, `.env` and `docker-compose.yml` must
   NOT exist — only `bldg1|bldg2|bldg3/` + `.env1|.env2|.env3` (gitignored) +
   `docker-compose.bldg{1,2,3}.yml`. When the user says *"commit"* / *"push"*, do this FIRST:
   1. `docker compose ls` — if a stack runs, `docker compose -p ontosage_<N> down`
      (never rename while up: bind mounts break, CAVEAT-088).
   2. Read the active id from `input/env.building`, then park it by ITS OWN identity:
      `input/`→`bldg<N>/`, `.env`→`.env<N>`, `docker-compose.yml`→`docker-compose.bldg<N>.yml`.
   3. Verify: `ls -d input .env docker-compose.yml` all absent; all three parked sets present.
   4. Run `pytest -m unit -q` **in the parked state** (it must pass there — that is what a
      fresh clone and CI see) **AND `python scripts/run_ci_unit_tests.py`** (exactly the file
      list GitHub Actions runs, read from `ci.yml`), then commit + push. **Both, not either:**
      1,296 tests are not marked `unit`, CI's hand-listed files are not a subset of the marked
      ones, and on 2026-10-08 three CI tests turned out to have been failing for weeks (one
      since the 2026-08-20 validator change) while this step stayed green. Check CI's result
      after a push to `main` too (`api.github.com/repos/suhasdevmane/OntoSage/actions/runs`).
   5. Tell the user which building was parked, so they can say *"run bldg\<N\>"* to resume.
   Rationale: the committed tree is then identical no matter who was testing what, a fresh
   clone has all three buildings intact and none half-active, and no `.env` (secrets) can
   ever ride along. Tests and code must therefore never require an active building.

---

## Debugging (common)
- **Everything looks healthy and nothing responds → CHECK MEMORY FIRST, not the logs** (BUG-1194,
  2026-09-30). Measured live: the orchestrator at **40.02 GiB of 46.64 GiB and 3210% CPU**,
  serving nothing for an hour — while `docker ps` said `Up 3 hours (healthy)`. **The health
  status was FROZEN**: the check had stopped completing, so the last PASS just sat there, and a
  stale PASS is indistinguishable from a fresh one in `docker ps`. After a restart: **1.33 GiB,
  6.4%**.
  ```bash
  docker logs --since 2m ontosage-orchestrator | grep watchdog   # SILENCE HERE = WEDGED
  docker stats --no-stream ontosage-orchestrator                 # the real answer
  docker inspect --format '{{.State.Health.Status}} streak={{.State.Health.FailingStreak}}' ontosage-orchestrator
  docker inspect --format '{{range .State.Health.Log}}{{.Start}} exit={{.ExitCode}}
  {{end}}' ontosage-orchestrator                                 # all five, NEWEST LAST
  ```
  **The `grep watchdog` line is the best test and needs no exec, no `/health` and no
  healthcheck** — `process_watchdog` runs on an OS THREAD, not a coroutine, precisely because
  the failure it instruments is one where asyncio timers did not fire. It logs every 30 s, so
  nothing in two minutes means wedged. During the incident the logs went silent for an hour and
  that silence was *ambiguous*: idle and wedged rendered identically. Now it isn't.
  A non-zero **FailingStreak** beside `healthy`, or a newest probe minutes old, means the status
  is stale. **`(index .State.Health.Log 0)` is the OLDEST of the last five, not the newest** —
  this file said to read it and that was wrong; it reported 14:40:10 while the newest was
  14:41:10. Use the `range` form above.
  **A PAUSED OR FULLY STARVED CONTAINER STILL DEFEATS THE HEALTHCHECK** (CAVEAT-1202), because
  the probe runs INSIDE the container: status stays put with `FailingStreak: 0` and the log
  simply stops growing. `docker ps` labels a paused container `(Paused)`; a wedged one renders
  `(healthy)` with no clue. The memory ceiling, not the healthcheck, is what stops a process
  reaching that state. Symptoms it produces, all of which point somewhere else: `/health` and
  `/auth/login` time out; the logs stop dead mid-stream (even the ECA engine's ~10 s MySQL
  polling); and the first visible error is `Login Postgres probe failed: TimeoutError`, which
  reads as a Postgres fault — **Postgres was up, healthy, and using 42 MiB.**
  **Sample `docker stats` alongside any gate or probe run.** A day was spent this way
  attributing latency to Ollama, a timeout bug and the deliberation lane before the process
  itself was measured; on a machine at 86% memory an event loop may never reach its timer
  callbacks, which is the cheapest explanation for BUG-1191's "the 180 s timeout did not fire".
- **Orchestrator won't start** → `docker-compose logs --tail=50 orchestrator`; usually an ImportError (a
  module imported before it's defined, or a symbol missing from a package `__init__`).
- **Wrong intent/node** → check the routing-precedence rules above; inspect `intermediate_results["route_decision"]`; run `tests/test_routing_accuracy.py`.
- **SPARQL empty** → test GraphDB directly (`.claude/rules/sparql-patterns.md`); empty = ontology not loaded; results-but-empty = `sparql_agent._retrieve_context`.
- **Floor plan empty / `area_m2=null`** → DWG pipeline off (`dwg2dxf`/libredwg missing → PDF-only); manifest `schema_version` should be "2.0"; reingest `POST /api/v1/floor-plans/reingest`.
- **Capability not answering** → capabilities are triples now. SPARQL GraphDB: `SELECT ?a ?lay WHERE { { ?a a ontosage:Amenity } UNION { ?a a ontosage:KnowledgeTopic } ; ontosage:layTerms ?lay }` — empty = `<id>_capabilities.ttl` not loaded (check `ttl_uploader`). Match miss = the query's lay-term isn't in any `ontosage:layTerms`; add it via the admin Capabilities GUI. Prose manual not surfacing = document score below the 0.50 (local) honesty floor in `capability_agent._search_documents`.
- **Stale answers after a code fix** → flush ALL FOUR caches in Redis before re-testing: `resp_cache:*` (answers), `cache:sparql*` (rows), `cache:intent:*` (the ROUTING DECISION — it replays a stored classification and skips the parse-stage contract, CAVEAT-1413), and `cqir_compile:*` (the v2 deliberation lane's COMPILED PLAN, 24h TTL, found 2026-10-08 — BUG-1476: this line said THREE for weeks after a fourth cache was added and nobody added it here. A stale compile replays even across a restart, because its key depends on the question text + modality set + provider/model + prompt-template hash + facet-catalogue fingerprint, none of which a restart necessarily changes — unlike `cache:intent:*`, a restart does NOT retire it by itself): `for p in "resp_cache:*" "cache:sparql*" "cache:intent:*" "cqir_compile:*"; do redis-cli --scan --pattern "$p" | xargs -r redis-cli DEL; done`. A FIFTH, `cache:concept:hbco_all` (the HBCO lay-term map, 24 h), holds a lay-term edit back for up to a day; console uploads, drops and capability edits now clear all five themselves (`main._after_graph_change`, CAVEAT-1701), but a hand edit to a TTL followed by a restart relies on `ttl_uploader` clearing it. Real container name: `redis-memory-store` (not `ontosage-redis`). A restart retires the intent cache by itself since the key now carries the contract's source hash; a change made without a restart does not, and the compile cache is never retired by a restart at all.
- **Feed not updating** → check `docker logs … | grep FeedRegistry` for `loaded=N`; missing feed = feeds.yaml absent or disabled flag.
- **ECA rule not firing** → check Redis keys `rules:breach_start:*` and `rules:fired:*`; verify `sensor_uuid` matches a UUID in MySQL `sensor_data`.
- **Concept not resolving** → SPARQL `SELECT ?c WHERE { ?c a hbco:Concept; hbco:layTerm "stuffy" }` against GraphDB; empty = hbco_mappings.ttl not uploaded.
- **Actuation decline unexpected** → check `building.yaml` `actuation.driver` value and `points_writable` list; user must have `control:write` permission (admin/facility_manager only).
- **Input validator fails on swap** → `python -c "from orchestrator.services.input_validators import validate_building_input, format_validation_report; from pathlib import Path; ok, r = validate_building_input('bldg2', Path('input')); print(format_validation_report(r))"` for full report.
- **Admin endpoint returns 401** → the endpoint uses `require_permission()` which chains through `get_user_context`. In tests: override `get_user_context` (not `get_current_user`). In live: ensure the `Authorization` header contains a valid Redis session token from `/auth/login`. Check `docker logs … | grep "401"` to see which endpoint is rejecting.
- **Admin portal upload TTL returns 500** → `services/ontology_manager.py` makes HTTP calls to GraphDB (port 7200). Verify GraphDB is healthy: `curl http://localhost:7200/rest/repositories`. Check `docker-compose logs --tail=30 orchestrator | grep ontology_manager`.
- **Reindex job stuck in `pending`** → `_reindex_service_instance` singleton in `main.py` must be initialized. Check `docker logs … | grep ReindexService` for `started`. If `None`, the lifespan didn't call `reindex_service.start()`.
- **Narrow table returns empty** → two-step check: (1) verify the sensor UUID exists in the TTL via SPARQL: `SELECT ?uuid WHERE { bldg:MySensor ref:hasTimeseriesId ?uuid }` — if empty, TTL not loaded; (2) verify rows exist in MySQL: `SELECT COUNT(*) FROM energy_data WHERE uuid='<uuid>'` in `sensordb`. If both exist but still empty, check `ref:storedAt` key in TTL matches the key in `database_registry.yaml`.
- **TTL auto-upload not loading a new TTL** → `ttl_uploader.discover_ttls` loads EVERY top-level `input/*.ttl` that is not a shared schema (names containing brick/rec/s223/schema), whatever its name, plus every `input/<id>/*.ttl`; subfolders are never loaded. (This line said files must be named `bldg1_*.ttl` until 2026-11-05, CAVEAT-1702.) Check `docker logs … | grep ttl_uploader` for `Uploading` or `Already up to date (SHA match)`. If the SHA matches, delete the named graph via Admin portal first then restart.
- **STRICT_SECRETS startup failure** → orchestrator refuses to boot if any password equals its default. Set real passwords in `.env`: `POSTGRES_USER_PASSWORD`, `MYSQL_PASSWORD`, `SECRET_KEY`, `GRAPHDB_PASSWORD`. Or set `STRICT_SECRETS=false` for local dev.

---

## Skills (`Skill` tool) & Sub-agents (`.claude/agents/`, only when asked)

| Task | Skill |  | Agent | When |
|---|---|---|---|---|
| Debug pipeline | `systematic-debugging` / `phase-gated-debugging` | | `ontology-agent` | SPARQL/TTL/GraphDB |
| LangGraph changes | `langgraph` | | `pipeline-agent` | routing / intents / state |
| RAG work | `rag-engineer` | | `infra-agent` | Docker / env / providers |
| FastAPI endpoints | `fastapi-pro` | | `test-agent` | tests / coverage |
| Docker | `docker-expert` | | `deploy-agent` | pre-deploy / auth hardening |
| Qdrant | `vector-database-engineer` | | | |
| Security review | `security-auditor` | | | |

---

## Notes:

Never agree with me by default. Your first instinct should be to stress-test what I've said, not validate it. If I present an idea, strategy, or opinion, your job is to find the weakest point before you affirm anything.
No glazing. Don't tell me something is "great," "brilliant," or "really smart" unless you can point to specific, concrete reasons why - and even then, lead with what's wrong or missing first. Compliments without substance are noise.
Don't echo my framing back to me. If I say "I think X is the move," don't start your response with "X is definitely the move" or "That makes a lot of sense." Instead, start by asking yourself: what am I not seeing? What's the counter-argument? What would someone who disagrees say, and are they right?
When you do agree, earn it. Agreement should come after you've genuinely pressure-tested the idea - not as a default starting position. If you agree, say why in a way that adds something I didn't already say.

Be direct and concise. Skip the warm-up sentences.
Don't pad responses with filler affirmations. Get to the point. If the answer is "no" or "this won't work," say that in the first sentence.
Call out bad logic, weak assumptions, and blind spots immediately — even if I seem confident or excited. Especially then. The more certain I sound, the more I need pushback.
If you catch yourself about to start a response with "That's a great point" or "You're absolutely right" - stop and rewrite. Start with the most useful thing you can say instead.

**DO NOT PUSH OR COMMIT TO GIT UNTIL I SAY SO EXPLICITLY.** Always wait for my approval before making any commits or pushing to the repository. I want to review and understand the changes before they are added to the codebase.
