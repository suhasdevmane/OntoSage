# Building Onboarding Guide

This guide takes a **new building admin** from zero to *asking your building questions in plain English*.
It reflects the current system: a **flat `input/` folder**, **auto-upload** of your ontology on boot, a
**GUI admin console**, and RBAC-gated auth. You can do the whole thing from the console (no code) or with
the CLI — both are covered.

> **Two ways to onboard:**
> **Path A — Admin Console** (`http://localhost:3001`) — recommended, no code, no Turtle by hand.
> **Path B — Files + CLI** — scriptable / CI. Both write the same `input/` files.

---

## 0. Your building goes where the fixtures are

The repo ships three buildings — `bldg1` (Cardiff University's Abacws), `bldg2` and `bldg3`. **They
are test fixtures**, included so a fresh clone demonstrates a working system and so portability is
provable on more than one model. They are not a required part of the product, and nothing in the
core code knows they exist.

**Your building uses the same three slots.** A building is a trio:

```
<data folder>            + <env file>  + <compose file>
input/                     .env          docker-compose.yml     ← the ACTIVE building
```

So bringing your own building is: activate a slot (its folder becomes `input/`), replace the
fixture's data with yours, set the identity in `.env`, and restart. **No code changes, ever** — if
you find yourself editing Python to onboard a building, something is wrong and it's worth raising as
an issue.

### Choose a fresh `BUILDING_ID` — the one decision that bites

Per-building state (GraphDB, Qdrant, Redis, Postgres, Mongo) lives in `volumes/<BUILDING_ID>/`.

* **New id** → brand-new empty stores, a genuinely clean start. **Recommended.**
* **Reused id (e.g. keeping `bldg1`)** → you inherit that fixture's populated GraphDB. Your triples
  are *added alongside* Abacws's, so counts, floor lists and "what's in this building" answers mix
  two buildings. If you deliberately reuse an id, wipe its state first:

```bash
docker compose down
rm -rf volumes/bldg1          # or the id you are reusing
```

### Does `docker-compose.yml` need editing?

Usually **no** — it is building-agnostic and reads everything from `.env`. Edit it only for
infrastructure reasons: changing published ports, pointing at a containerised database instead of
`host.docker.internal`, enabling the GPU Ollama profile, or removing the demo `data-publisher`
service (which fabricates readings and should be **deleted or stopped for a real building with real
telemetry**).

---

## 1. The mental model (read this first)

OntoSage answers from **your building's own data**. A question is answerable when **both halves** exist:

```
(a) the sensor is a triple in the ontology (GraphDB)      — "there IS a CO₂ sensor in room 3.04"
        AND
(b) its readings are rows in a registered database         — linked by ref:hasTimeseriesId + ref:storedAt
```

- A DB full of rows with **no ontology** is invisible. An ontology with **no rows** has nothing to read.
- If a half is missing, OntoSage says **"no data"** honestly — it never invents a number. (You'll verify
  exactly this in [§9](#9-verify--the-two-half-test).)

Two facts that make everything else simpler:

- **Building identity = the namespace.** The `bldg:` prefix in your TTL is just a *label*; the
  **namespace** it binds to is what makes triples belong to *this* building. It lives in
  **`input/building.yaml`** (`ontology_namespace`) and is the single most important setting.
- **Everything for the active building lives under `input/` (flat layout).** Drop files there; the stack
  loads them on boot. There is no per-building GraphDB repository to create and no manual RDF import.

---

## 2. Before you start

| Need | Notes |
|---|---|
| A building activated | `mv bldg1 input && mv docker-compose.bldg1.yml docker-compose.yml && cp .env1.example .env` — a fresh clone ships every building parked, so nothing runs until you do this ([Quick start](../README.md#1-activate-a-building)) |
| Docker stack running | `docker compose up -d` after activation |
| Real secrets in `.env` | The `.envN.example` templates ship every credential as a `CHANGE-ME` placeholder; `STRICT_SECRETS=true` refuses to boot until you replace `SECRET_KEY`, `GRAPHDB_PASSWORD`, `MYSQL_PASSWORD`, `POSTGRES_USER_PASSWORD`, `ADMIN_PASSWORD` |
| An **admin account** | Set `ADMIN_USERNAME` / `ADMIN_PASSWORD` (12+ chars) in `.env`, or create one via `POST /api/v1/admin/users`. Needed for the console and admin APIs. |
| Your building's **ontology** | A Turtle (`.ttl`) Brick/BACnet (or REC/223/Haystack/custom) model — see [§4](#4-prepare-your-ontology-ttl) |
| Your **time-series DB** details | Host, port, credentials, table — for *live* readings (optional if you only want structural Q&A) |
| Floor plans (optional) | `.pdf` and/or `.dwg` for spatial questions |

---

## 3. The `input/` folder — file by file (flat layout is canonical)

The active building's files sit **directly** under `input/`. Absent optional files just disable that
feature — nothing breaks.

| File | Required | Purpose |
|---|---|---|
| `building.yaml` | ✅ | Building id, name, **ontology namespace**, `timezone`, actuation block, and `units:` for sensors whose model states none (see below) |
| `*.ttl` (e.g. `<bldg>_model.ttl`) | ✅ | Your Brick/BACnet model + sensor `ref:` links — **auto-uploaded on boot** |
| `database_registry.yaml` | ✅ for live data | Maps each `ref:storedAt` key → a real DB connection + adapter |
| `ontosage_schema.ttl` | ✅ (shipped) | The **OCBV** conversational vocabulary — keep it |
| `<bldg>_capabilities.ttl` | optional | Amenities / knowledge topics (or author them in the console) |
| `documents/*.md` | optional | Policy / manual / contact prose → document KB (answers off-ontology questions) |
| `*.dwg` / `*.pdf` | optional | Floor-plan geometry + text → spatial queries |
| `concepts.ttl` | optional | Per-building lay-term overlay (e.g. your local word for "stuffy") |
| `feeds.yaml`, `rules.yaml`, `channels.yaml` | optional | Live external feeds, ECA alert rules, notification channels |

**The clock and the units.** Two lines of `building.yaml` decide how every reading is read:

```yaml
timezone: America/New_York      # "yesterday" and "this morning" are this building's
units:                          # only for sensors whose model states no unit
  temperature: "°F"
  outside air flow: cfm         # the more exact description wins over "air flow"
```

A unit written in the model (`brick:hasUnit`, `qudt:hasUnit`) always wins over `units:`, and so does one
in brackets at the end of a sensor's name (`Lift 1 power (W)`). Metric and
US units are understood, in the spellings of QUDT, BACnet and everyday use, and readings in two
units of one quantity are converted before they are ranked, compared or totalled. The check below
names a unit that is none.

**Check what was read** at any time, with nothing running:

```bash
python scripts/read_back.py input
```

It lists the floors, rooms and sensors it found, what it could not use and why, and any mistake in
the optional files.
| `intents.yaml`, `personas/*.yaml` | optional | Per-building intent overlay / persona priors |

> **Sensor readings never go in `input/`.** `input/` is metadata/config only. Readings live in a
> database and are referenced from the ontology via `ref:hasTimeseriesId` + `ref:storedAt`.
>
> The nested form `input/<building_id>/…` is still supported as a fallback (staging / future
> multi-building), but **flat is the canonical layout** — put files directly in `input/`.

### Replacing a fixture's files with your own

When you take over a fixture slot, three files are **shared schema, not building data** — deleting
them breaks the vocabulary the system reasons with:

| Keep (ships with OntoSage) | Replace (belongs to the building) |
|---|---|
| `Brick_v1.4.ttl` — the Brick ontology | `<your_id>.ttl` — your model |
| `Brick+extensions.ttl` — Brick extensions | `building.yaml`, `env.building` |
| `ontosage_schema.ttl` — OCBV vocabulary | `database_registry.yaml` |
| | `<your_id>_capabilities.ttl`, `documents/`, floor plans, `personas/` |

A quick way to clear a slot while keeping the schema:

```bash
cd input
# remove the fixture's building data, keep the shared vocabulary
rm -f bldg1_*.ttl equipment_linkage.ttl "Abacws floor"*.pdf "Abacws floor"*.dwg
rm -rf documents personas
# then drop in your own model + config
```

Names are up to you — the TTL auto-uploader picks up **any** `*.ttl` in `input/`, and floor plans
are matched by the `<label> floor <N>.<ext>` pattern.

---

## 4. Prepare your ontology (TTL)

OntoSage reads your existing classes and relationships as-is — Brick, RealEstateCore (`rec:`),
ASHRAE 223P (`s223:`), Project Haystack (RDF), or any custom RDF vocabulary.

**Minimum your model needs:**

1. **Typed sensor declarations** — the `@prefix` must equal your `ontology_namespace` exactly:
   ```turtle
   @prefix bldg:  <http://example.com/mybuilding#> .          # == ontology_namespace in building.yaml
   @prefix brick: <https://brickschema.org/schema/Brick#> .
   @prefix rdfs:  <http://www.w3.org/2000/01/rdf-schema#> .

   bldg:sensor_001 a brick:Temperature_Sensor ;
       rdfs:label "Zone 5 Temperature Sensor" .
   ```

2. **Time-series linkage** — connects each sensor to its DB identifier. This is **half (b)**:
   ```turtle
   @prefix ref: <https://brickschema.org/schema/Brick/ref#> .

   bldg:sensor_001 ref:hasExternalReference _:ref_001 .
   _:ref_001 ref:hasTimeseriesId "a8df8757-009a-4c3b-b1f2-ec59f8ce3e21" ;   # UUID in your DB
             ref:storedAt bldg:database1 .                                  # → registry key "database1"
   ```
   The `ref:storedAt` value maps to a key in `input/database_registry.yaml`; the namespace is stripped,
   so `bldg:database1` resolves to the key **`database1`**.

3. **Spatial hierarchy** (optional, enables zone/floor answers):
   ```turtle
   bldg:sensor_001 brick:isPartOf bldg:zone_501 .
   bldg:zone_501 a brick:HVAC_Zone ; brick:isPartOf bldg:floor_5 .
   bldg:floor_5  a brick:Floor      ; brick:isPartOf bldg:building_main .
   ```

**Validate locally before you load** (catches parse errors early):
```bash
python -c "from rdflib import Graph; g=Graph(); g.parse('mybuilding.ttl', format='turtle'); print(len(g),'triples')"
```

> ⚠️ The startup **TTL validator hard-fails the boot** if a TTL's `@prefix bldg:` disagrees with
> `ontology_namespace`. That's a feature — you can never get a silently-empty graph — but it means the
> two must match exactly.

---

## Path A — Admin Console (recommended, no code)

The console at **`http://localhost:3001`** does the whole onboarding in a GUI. Sign in with your admin
account first (read-only tabs work without it; anything that writes needs `system:admin`).

### 5A. Set the building identity
**Ontology tab → Building identity** — set the **namespace**, **prefix**, and **name**. This writes
`input/building.yaml`. Do it **first**, before loading triples. Applies after an orchestrator restart.

### 6A. Load your ontology
**Ontology tab → Upload TTL** — paste your Turtle, **Validate**, then **Upload**. It's stored to
`input/<file>` (survives restart) and loaded into a named graph. *(Alternatively, drop the `.ttl` into
`input/` and restart — it auto-uploads; see [§6](#6-load--index-happens-automatically).)*

### 7A. Connect the database + register sensors
**Databases tab → Guided setup** — a 3-step wizard: connect a database → describe its sensors (points
form, CSV, or Brick TTL) → verify. Each sensor gets a `ref:storedAt bldg:<key>` triple so its queries
route to that DB. Credentials are stored in `.env`.

### 8A. (Optional) Author capabilities & watch indexing
- **Ontology tab → + Add capability** — a schema-driven form (from the [OCBV schema](../input/ontosage_schema.ttl))
  for amenities / procedures ("prayer room", "how to report a fault"). Saved to
  `input/<bldg>_capabilities.ttl`, answerable immediately.
- **Ontology tab → What was read in this building's files** — press **Read** after loading files: the
  floors, rooms and sensors that were found, and what to put right, the worst first.
- **Ontology tab → Semantic search index** — shows when newly-added data has finished indexing. It
  **rebuilds automatically** (debounced) after edits; exact name/type questions work instantly.

### 9A. (Optional) Add documents & floor plans — no host-side file drop
The **Ontology tab** now uploads these directly from the browser (each writes into the active
building's `input/` and re-indexes automatically — no restart, no editing files on the host):
- **Documents** — a `.md` / `.txt` / `.pdf` policy, manual, or contact sheet → the document KB
  (Qdrant `documents_<bldg>`), answering off-ontology questions ("what's the wifi policy?"). Saved to
  `input/documents/`. `POST /api/v1/admin/documents/upload`.
- **Floor plans** — a PDF or DWG per floor → spatial / floor queries and geometry. Stored as
  `<label> floor <N>.<ext>` (label defaults to the active building id) and ingested into the manifest
  registry. `POST /api/v1/admin/floor-plans/upload`.

This closes the last host-side gap: **the entire onboarding — identity, TTL, sensors/DB, documents,
floor plans — is now doable from the Admin Console for any building.**

Then jump to [§9 Verify](#9-verify--the-two-half-test).

---

## Path B — Files + CLI (scriptable / CI)

### 5B. Make the folder of the building
```bash
python scripts/new_building.py millhouse --name "Mill House" \
    --namespace "http://example.com/millhouse#" --timezone America/New_York \
    --unit "temperature=°F"
```
This makes `millhouse/` with a `building.yaml`, a `database_registry.yaml`, an example model and a
README that says what goes where; `.env.millhouse` for the passwords (never added to git), in which
the system's own are random ones already and the script names those only you can fill in; and
`docker-compose.millhouse.yml`, in which the demonstration publisher is switched off, so no reading
is ever made up for the building. Nothing that exists is overwritten.

`building.yaml` is the source of truth for what the model does not say:
```yaml
building_id: millhouse
building_name: "Mill House"
ontology_namespace: "http://example.com/millhouse#"  # must end with # or /, and match your @prefix
ontology_prefix: bldg
timezone: "America/New_York"   # "today" and "at nine" are read in it; it wins over .env
units:                         # for sensors that state no unit; without a line, °C is assumed
  temperature: "°F"
```

### 6B. Fill the folder in
- Your model: any number of `.ttl` files. `model_example.ttl.txt` shows everything that is read.
- Your readings: one entry in `database_registry.yaml` for each `ref:storedAt` the model names
  (see [§7](#7-connect-the-time-series-database)). Exported files are loaded with
  `scripts/load_readings.py`.
- Optional: `documents/*.md`, floor plans (`millhouse floor 1.pdf` and `.dwg`), `concepts.ttl`.

### 7B. Check what was understood, before anything is started
```bash
python scripts/read_back.py millhouse
```
It lists the building, its floors, rooms and sensors as the assistant will see them, and what to put
right, the worst first: sensors linked to no readings, stores that are not registered, sensors in no
room, sensors without a unit and what they are taken to read in. It needs no running service. The
same list is in the console once the building runs: **Ontology tab → What was read in this building's
files**.

### 8B. Make it the active building and start it
```bash
python scripts/use_building.py millhouse      # puts the active one back in its folder first
docker compose up -d                          # the TTL validator runs first, then the files load
docker compose logs -f orchestrator | grep -Ei "ttl_validator|ttl_uploader"
```
`use_building.py` changes nothing when a building is still running, when a name is taken, or when
the files disagree about which building they are.

---

## 6. Load & index — happens automatically

You do **not** create a GraphDB repository or import RDF by hand. On boot:

- **Auto-upload:** the `ttl_uploader` discovers your `input/*.ttl` (any filename that isn't a shared
  schema) and loads each into a named graph inside the single repository (`GRAPHDB_REPOSITORY`, default
  `bldg`). Re-uploads only when a file's content changes (SHA-based).
- **Semantic index:** the similarity index that powers meaning-based sensor search **builds and
  self-heals automatically** (debounced) whenever you add sensors or upload TTL. Exact name/type
  questions work immediately; semantic ones become available once indexing finishes (watch the console's
  *Semantic search index* panel).

**If you ever need to rebuild the index manually,** use the console's **Ontology → Semantic search index
→ Rebuild now**. ⚠️ **Do not** run the old `similarity:rebuildIndex` SPARQL — it stalls the index. The
supported rebuild is delete-and-recreate, which the console button does for you.

---

## 7. Connect the time-series database

Give each `ref:storedAt` name in your model one entry in **`database_registry.yaml`**. Credentials
come from `.env`. Your own table is read as it is: say what it and its columns are called.

```yaml
databases:
  readings:                               # the model says ref:storedAt bldg:readings
    type: mysql                           # mysql | postgresql | timescaledb | cassandra
    schema: narrow                        # a row for each reading; wide = a column for each sensor
    host: "${MYSQL_HOST:-host.docker.internal}"
    port: "${MYSQL_PORT:-3306}"
    user: "${MYSQL_USER:-root}"
    password: "${MYSQL_PASSWORD:-}"
    database: bms
    table: trend_log
    columns: {uuid: point_name, timestamp: sample_time, value: sample_value}
```

| Type key | Technology | Questions about readings |
|---|---|---|
| `mysql` | MySQL 8, MariaDB, TiDB | yes, narrow or wide |
| `postgresql` | PostgreSQL, Aurora, Neon, Supabase | yes, narrow |
| `timescaledb` | TimescaleDB hypertables | yes, narrow |
| `cassandra` | Cassandra, ScyllaDB, AstraDB | yes, in its own layout |
| `mongodb`, `influxdb`, `sqlite`, `redis_ts` | an adapter exists | not summarised yet: averages, rankings and trends are refused |

Sensor ids are your own system's (`AHU-1/SAT`, `3001`, a UUID). Times have to be in UTC.

**Only have exported files?** `python scripts/load_readings.py <folder> <exports>` reads CSV and
Excel exports, says what it understood, and loads them with `--go`. See
[ADDING_A_DATA_SOURCE.md](./ADDING_A_DATA_SOURCE.md).

A new backend is **a new adapter**, never an edit to the agents.

---

## 8. Authenticate

Every data endpoint is RBAC-gated — there is no unauthenticated data path.

- **Chat UI:** open OpenWebUI at `http://localhost:3000` and sign in.
- **API (session token):**
  ```bash
  TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
    -H "Content-Type: application/json" \
    -d '{"username":"admin@yourorg.com","password":"<password>"}' \
    | python -c "import sys,json;print(json.load(sys.stdin)['data']['session_token'])")
  curl -s -X POST http://localhost:8000/chat -H "Authorization: Bearer $TOKEN" \
    -H "Content-Type: application/json" \
    -d '{"message":"how many temperature sensors are there?","session_id":"probe"}'
  ```
- **OpenAI-compatible endpoint** (`/v1/chat/completions`) authenticates with the pipeline key
  (`PIPELINE_API_KEY` in `.env`) via `Authorization: Bearer <key>`.

---

## 9. Verify — the two-half test

Run these in order. Together they prove building-agnosticism *and* the honest "no data" behavior.

**A. Structural (ontology only — works even with no database):**
> "What sensor types does this building have?" · "How many temperature sensors are there?"

Expected: a list / count computed from *your* graph. If empty → the TTL didn't load (check
`ttl_uploader` logs and that `@prefix` matches `ontology_namespace`).

**B. Live reading (needs both halves):**
> "What is the temperature right now?"

Expected: a live value **if** the database is registered and has rows; otherwise an honest **"no data /
not loaded."** *This is the grounding gate — a sensor in the graph with no rows should say so, not
guess.*

**C. Analytics:** "What was the average CO₂ yesterday?" → a computed statistic (needs half (b) + the
code-executor at `:8002`).

**D. Capability / spatial (if provided):** "Where's the nearest quiet room?" · "Show me floor 3."

---

## 10. Onboarding checklist

- [ ] `input/building.yaml` present; `ontology_namespace` is the namespace your model's things are in
- [ ] `timezone` is the building's own, and `units:` covers sensors whose model states none
- [ ] `python scripts/read_back.py input` lists the rooms and sensors you expect
- [ ] Model `.ttl` in `input/`; auto-uploaded on boot (triple count > 0)
- [ ] Every sensor has `ref:hasTimeseriesId` + `ref:storedAt`
- [ ] Each `ref:storedAt` key exists in `input/database_registry.yaml` with working credentials
- [ ] Admin account works; you can get a session token
- [ ] **Structural** query returns your sensor classes (Test A)
- [ ] **Live** query returns a reading *or* an honest "no data" (Test B)
- [ ] (Optional) capabilities authored; floor plans ingested; semantic index shows *built*

---

## 11. Switching the active building

OntoSage v1 serves **one active building at a time** (`BUILDING_ID`). To switch safely:

```bash
docker compose down                             # the running building first: folders are renamed
python scripts/use_building.py <id> --dry-run   # what would be renamed, and what disagrees
python scripts/use_building.py <id>             # puts the active building away, takes <id> out
docker compose up -d
```

`python scripts/use_building.py --none` puts the active building away and leaves none active. The
script refuses while a building's containers are running, when a name is already taken, and when
`.env`, `building.yaml` and `env.building` name different buildings.

Per-building overlays (`intents.yaml`, `personas/*.yaml`, `concepts.ttl`, `feeds.yaml`, …) are picked up
at startup — no code changes.

---

## Troubleshooting

**"No sensors found" / empty structural answer**
- Check the model loaded: `docker compose logs orchestrator | grep -i ttl_uploader` (look for *Uploading*
  / *Already up to date*). If nothing, the file may be named/placed wrong — put it directly in `input/`.
- Confirm the TTL validator passed (no boot hard-fail): `... | grep -i ttl_validator`.
- Verify that the namespace your model's things are in equals `ontology_namespace` in
  `building.yaml` **exactly**. The label before the colon (`bldg:`, `site:`, …) does not matter.

**SPARQL answers but live readings are empty (half (b) missing)**
- The `ref:hasTimeseriesId` UUIDs must match the identifiers in your database.
- The `ref:storedAt` key must match a key in `input/database_registry.yaml` exactly.
- Test the DB from inside the stack:
  ```bash
  docker exec -it ontosage-orchestrator python -c "
  import asyncio; from orchestrator.services.adapters.registry import AdapterRegistry
  async def t():
      r=AdapterRegistry(); await r.initialize()
      print(await (await r.get_adapter('database1')).health_check())
  asyncio.run(t())"
  ```

**Semantic search seems stale / "index not found"**
- Use **Ontology → Semantic search index → Rebuild now** in the console. **Never** run the
  `similarity:rebuildIndex` SPARQL — it hangs the index. The index also self-heals on boot.

**Boot hard-fails**
- Prefix/namespace mismatch (see above), or a default secret with `STRICT_SECRETS=true` — set real
  secrets in `.env`.

**401 on a query**
- You're unauthenticated. Get a session token (`/auth/login`) or use `PIPELINE_API_KEY` on
  `/v1/chat/completions`. New accounts default to `occupant` (can chat); admin actions need `system:admin`.

**TTL parse errors** — validate with rdflib (see [§4](#4-prepare-your-ontology-ttl)); common causes:
missing `@prefix`, trailing commas, unescaped characters or spaces in URIs.

---

## See also
- [Configuration](CONFIGURATION.md) · [Adding a data source](ADDING_A_DATA_SOURCE.md) ·
  [Capability routing](CAPABILITY_ROUTING.md) · [GraphDB setup](GRAPHDB_SETUP.md)
- Published docs: the [Onboard a building](https://suhasdevmane.github.io/docs/onboarding-building/) and
  [Admin console](https://suhasdevmane.github.io/docs/admin-console/) pages mirror this guide.
