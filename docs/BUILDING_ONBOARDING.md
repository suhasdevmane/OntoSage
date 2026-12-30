# Building Onboarding Guide

This guide is for whoever sets up a building and prefers **files and commands**, and for whoever wants
to know what the console does with them. If you would rather work in the browser, follow
[Set up a new building](https://suhasdevmane.github.io/docs/new-building/) instead: it has pictures and an example building, and after
four commands nothing is typed or edited by hand.

Both ways write the same files in the same folder, so you can start with one and go on with the other.

---

## 0. A building has a folder of its own

`bldg1` (Cardiff University's Abacws), `bldg2` and `bldg3` in this repository are examples. Your building
does not replace one of them: `new_building.py` makes it a folder, an env file with passwords of its own
and a compose file, and its databases are made under `volumes/<id>/` at the first start. Nothing of
another building is mixed into it.

```
<id>/   + .env.<id> + docker-compose.<id>.yml     ← put away
input/  + .env      + docker-compose.yml          ← the ACTIVE building
```

`python scripts/use_building.py <id>` renames one set into the other and checks that all the files agree
about which building they are. The compose file rarely needs a change: it reads everything from `.env`.
**No program code changes.** If you find yourself editing Python to set up a building, that is a defect
worth an issue.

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
| Docker with Compose v2, and Python 3.9 or later | The scripts need no packages |
| A language model | Ollama on the same computer with `gpt-oss:20b`, or a key for OpenAI, Ollama Cloud or any service that speaks the OpenAI protocol. Chosen in the console, on **AI & Models** |
| Your building's **model** | A Turtle (`.ttl`) file in Brick or RealEstateCore (see [§4](#4-prepare-your-ontology-ttl)), or three lists of rooms, equipment and sensors that the console turns into one |
| Your **readings** | Exports in CSV or Excel, or the address and a read-only account of the database that holds them. Without them, questions about the building itself are still answered |
| Drawings, documents, registers | Optional. Each makes more questions answerable |

---

## 3. The `input/` folder — file by file (flat layout is canonical)

The active building's files sit **directly** under `input/`. Absent optional files just disable that
feature — nothing breaks.

| File | Required | Purpose |
|---|---|---|
| `building.yaml` | ✅ | Building id, name, **ontology namespace**, `timezone`, actuation block, and `units:` for sensors whose model states none (see below) |
| `*.ttl` (e.g. `<bldg>_model.ttl`) | ✅ | Your Brick/BACnet model + sensor `ref:` links — **auto-uploaded on boot** |
| `database_registry.yaml` | ✅ for live data | Maps each `ref:storedAt` key → a real DB connection + adapter |
| `<bldg>_capabilities.ttl` | optional | Amenities / knowledge topics (or author them in the console) |
| `documents/<kind>_register.md` | optional | One register each: work orders, checks that are due, contracts, bookings and 37 more. Best made in the console, on **Records** |
| `documents/*.md`, `.txt`, `.pdf` | optional | Policies, manuals, contacts: searched when the model holds no answer |
| `<bldg>_calendar.json` | optional | Opening hours and closures. Made by the console, on **Opening hours** |
| `*.dwg` / `*.pdf` | optional | Floor-plan geometry + text → spatial queries |
| `concepts.ttl` | optional | Per-building lay-term overlay (e.g. your local word for "stuffy") |
| `feeds.yaml`, `rules.yaml`, `channels.yaml` | optional | Live external feeds, alert rules, where alerts go |
| `intents.yaml`, `personas/*.yaml` | optional | Per-building intent overlay / persona priors |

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

> **Sensor readings never go in `input/`.** `input/` is metadata/config only. Readings live in a
> database and are referenced from the ontology via `ref:hasTimeseriesId` + `ref:storedAt`.
>
> The nested form `input/<building_id>/…` is still supported as a fallback (staging / future
> multi-building), but **flat is the canonical layout** — put files directly in `input/`.

### Files that belong to every building

`new_building.py` puts two shared vocabularies in the folder. Leave them there:

| File | What it is |
|---|---|
| `Brick_v1.4.ttl` | The Brick ontology |
| `Brick+extensions.ttl` | Extensions of Brick |

OntoSage's own words (`ontosage_schema.ttl`) come with the program; a copy in the folder does no harm.
The names of your own files are up to you. Any `.ttl` directly in `input/` is loaded, unless its name says
it is a shared vocabulary (`brick`, `s223` or `schema` in it, or `rec` as a word of its own), and drawings
are matched by `<label> floor <N>.<ext>`. Every file that is read is described in
[Files of a building](https://suhasdevmane.github.io/docs/building-files/).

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

## Path A — in the browser

Open the console at **`http://localhost:3001`** and sign in with `ADMIN_USERNAME` and `ADMIN_PASSWORD` from
`.env`. **Get started** lists the steps, says what each still needs, and ticks one when the running system
shows that it works.

| Step | Page | What it writes |
|---|---|---|
| The model | **Files** (a `.ttl`), or **Model from lists** (rooms, equipment, sensors in Excel or CSV) | `input/*.ttl` |
| Readings | **Readings** (exports), or **Databases** (a database that holds them) | rows in the building's own table, or an entry in `database_registry.yaml` |
| Registers | **Records**: one spreadsheet for each kind | `input/documents/<kind>_register.md` |
| Documents and drawings | **Files** | `input/documents/`, `input/<label> floor <N>.<ext>` |
| Opening hours, access, accounts | **Opening hours**, **Access rules**, **Users & Access** | the calendar, access policies, accounts for the console and the chat |
| Try it | **Ask (test)**, then **Questions & reports** | nothing; the second shows what people asked and did not get |

A file is checked before it is kept, and the version it replaces can be brought back. The page with
pictures is [Set up a new building](https://suhasdevmane.github.io/docs/new-building/); each page of the console is described in
[Admin console](https://suhasdevmane.github.io/docs/admin-console/). Then jump to [§9 Verify](#9-verify--the-two-half-test).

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

**If you ever need to rebuild the index manually,** use **Rebuild now** on the console's **Ontology** page. ⚠️ **Do not** run the old `similarity:rebuildIndex` SPARQL — it stalls the index. The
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

- **Chat:** open `http://localhost:3000` and sign in. The first account is `OPENWEBUI_ADMIN_EMAIL`
  (`admin@ontosage.local`) with the password of the console. Accounts made in the console under **Users &
  Access** work in both; there is no sign-up.
- **API (session token):**
  ```bash
  TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
    -H "Content-Type: application/json" \
    -d '{"username":"<ADMIN_USERNAME>","password":"<ADMIN_PASSWORD>"}' \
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
- Use **Rebuild now** on the **Ontology** page of the console. **Never** run the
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
