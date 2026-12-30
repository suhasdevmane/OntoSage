# Adding a Data Source to OntoSage

> **In the browser:** **Readings** loads exported files and **Databases** connects a database that holds
> readings, without writing any of what follows: see
> [Add the readings](https://suhasdevmane.github.io/docs/new-building/#4-add-the-readings).

**The rule:** `input/` holds what is known *about* the building. Readings live in a database, and the
model names them with `ref:hasExternalReference → ref:TimeseriesReference (ref:hasTimeseriesId +
ref:storedAt)`. Readings that you have only as exported files are loaded into a database once, on the
**Readings** page or with `scripts/load_readings.py` (Step 3).

---

## Step 0: Identify what kind of data you have

```
Time-series telemetry? (temperature, kWh, occupancy, noise, PM2.5, water flow …)
│  └─ YES → "Sensor readings" below: the model says it exists, a database holds it.
│
A genuinely LIVE external feed? (weather API, a system that pushes JSON/CSV on an interval)
│  └─ YES → input/feeds.yaml as a rest_poll feed. (csv_drop is deprecated for sensor data.)
│
A document, policy, or FAQ?
│  └─ YES → input/documents/ (console: Files. By hand: drop a .md/.txt/.pdf there and restart).
│
A static building fact or equipment capability?
│  └─ YES → an ontosage:Amenity / KnowledgeTopic TRIPLE
│           (console: Ontology ▸ Amenities and written answers, or input/<id>_capabilities.ttl).
│
A rate schedule / tariff / one-off event?
   └─ a register (input/documents/tariff_register.md, public_event_register.md; console: Records) — NOT a fake sensor.
```

---

## Already have raw / BMS-named points? (auto-enrichment)

If your source TTL gives points with only a URI + a timeseries ref — no `a brick:…`,
no `rdfs:label` — e.g. a BMS/Haystack export:

```turtle
<…#bldgx.ZONE.AHU01.RM123.Zone_Air_Temp>
    ref:hasExternalReference [ a ref:TimeseriesReference ;
        ref:hasTimeseriesId "226d7ec5-…" ; ref:storedAt bldg:database1 ] .
```

…you don't have to hand-author anything. On startup the **entity enricher**
(`ENTITY_ENRICHMENT_ENABLED`, default on) scans for such points and derives a Brick
**class + human-readable label + `isPointOf`/`hasLocation` relationships** from the
URI tokens, writing them to the idempotent overlay graph `urn:ontosage:enrichment`
(your input TTL is never modified). The example above becomes:

```turtle
<…#bldgx.ZONE.AHU01.RM123.Zone_Air_Temp>
    a brick:Zone_Air_Temperature_Sensor ;
    rdfs:label "Zone Air Temperature — AHU01 / RM123" ;
    brick:isPointOf bldg:AHU01 ; brick:hasLocation bldg:RM123 .
```

After which it resolves by **class and label** like any other point — the raw URI is
never parsed at query time. Tune the token→class map for your naming scheme in
[`config/entity_enrichment.yaml`](../config/entity_enrichment.yaml) (full names +
abbreviations like `ZAT`/`SAT`/`CO2`). Preview without writing:

```bash
docker cp scripts/enrich_entities.py ontosage-orchestrator:/tmp/
docker exec ontosage-orchestrator python /tmp/enrich_entities.py --dry-run   # reports unmapped tokens
```

Unmapped points (no class inferred) are reported so you can extend the config. This
is best-effort/heuristic — it gets you queryable points without hand-authoring, but
review the dry-run for a new naming convention.

---

## Sensor readings: one flow, whatever they measure

A sensor needs two things: a place in the model, and readings in a database. Nothing is written in
program code for a new kind of sensor, a new table or a new building.

### Step 1 — Say in the model that the sensor exists

```turtle
bldg:Suite_101_CO2 a brick:CO2_Level_Sensor ;
    rdfs:label "Suite 101 CO2" ;
    brick:hasUnit unit:PPM ;
    brick:isPointOf bldg:Suite_101 ;
    ref:hasExternalReference [ a ref:TimeseriesReference ;
        ref:hasTimeseriesId "HH.L1.S101.CO2" ;      # the id your own system uses
        ref:storedAt bldg:readings ] .              # an entry in database_registry.yaml
```

The id is whatever your database or building management system calls the sensor: `AHU-1/SAT`,
`3001`, `Züri_Raum:12` or a UUID. It may hold letters, digits, spaces and `_ . : / @ # ( ) + , [ ]
| = ~ & -`, up to 128 characters, and no quotation marks or semicolons.

### Step 2 — Say where the readings are

Give each table one entry in `database_registry.yaml` of the building's folder (or use the
console: **Databases → Add connection**):

```yaml
databases:
  readings:
    type: mysql                    # mysql, postgresql or timescaledb (cassandra has its own layout)
    schema: narrow                 # narrow = a row for each reading; wide = a column for each sensor
    host: ${MYSQL_HOST}            # passwords stay in the .env file
    port: ${MYSQL_PORT}
    user: ${MYSQL_USER}
    password: ${MYSQL_PASSWORD}
    database: bms
    table: trend_log               # your table, by its own name
    columns:                       # leave out when they are uuid, datetime and value
      uuid: point_name
      timestamp: sample_time
      value: sample_value
```

If `building.yaml` has a `storage.databases` list, add the entry's name to it.

Your database is read where it is and is never written to by a question. What it has to satisfy:

- Times are in UTC. A PostgreSQL column with a time zone is converted; a table that keeps local
  time or seconds since 1970 has to be given a view that says UTC.
- MySQL 8 or later. PostgreSQL and TimescaleDB tables are looked for in the schema `public`.
- An index over (sensor id, time). Without one, a question about a year reads the whole table.

**Two sensors for the same thing.** A room can have its own sensor in one store and a second one in
another, and they will not agree. Say in the model which store is quoted first:

```turtle
bldg:readings ontosage:seriesAuthorityRank "1"^^xsd:integer .
```

The lowest number answers. The other series answers for a period the first one holds nothing for.
Without a rank, a room's own sensor is quoted before its zone's.

### Step 3 — Load exported files, if the readings are not in a database yet

`scripts/load_readings.py` puts exports from a building management system into the table that the
model and the registry name:

```bash
python scripts/load_readings.py <building folder> <exports or a folder of them>         # says what it would do
python scripts/load_readings.py <building folder> <exports or a folder of them> --go    # and then does it
```

- It reads CSV, tab-separated and Excel files, with a column for each sensor, a row for each
  reading, or a file for each sensor, and passes over title lines.
- Times without a zone are taken as the building's own and kept in UTC, the hour that comes twice
  in autumn included. `--times UTC` says otherwise. When `03/04/2026` could be either, it stops
  and asks for `--dates day-first` or `--dates month-first`.
- Units written in the file are converted to the sensor's own. `On` and `Off` become 1 and 0.
- Names are matched to the sensors' ids, names and labels. `--list names.csv` writes the names it
  could not place; fill in the second column and give the list back with `--names names.csv`.
- It makes the table when there is none. Loading a file twice changes nothing.

It needs the building's model and its `.env` file, and no running service.

### Step 4 — Check

```bash
python scripts/read_back.py <building folder>
```

lists the sensors by what they measure, those without readings, and the units it had to assume.
The console shows the same for the running building: **Ontology → What was read in this
building's files**.

A database that was down when OntoSage started is tried again each minute. A new entry in the
registry needs a restart, or the console, which applies it at once.

> bldg1's demonstration sensors are made by `scripts/generate_timeseries_extension.py` and
> `scripts/onboard_data_source.py`. Those two scripts are for that building only.

### Picking the right Brick class (verified against the loaded ontology)

| Measurement | Brick class |
|---|---|
| Air temperature | `brick:Air_Temperature_Sensor` |
| CO₂ | `brick:CO2_Level_Sensor` |
| Relative humidity | `brick:Humidity_Sensor` |
| PM2.5 particulates | `brick:PM2.5_Level_Sensor` |
| VOC / TVOC | `brick:TVOC_Level_Sensor` (+ `brick:TVOC_Sensor`) |
| Illuminance (lux) | `brick:Illuminance_Sensor` |
| Electrical energy (kWh) | `brick:Energy_Sensor` *(not `Electrical_Energy_Sensor` — absent in Brick 1.4)* |
| Occupancy count | `brick:Occupancy_Count_Sensor` (+ `brick:Occupancy_Sensor`) |
| Water flow | `brick:Water_Flow_Sensor` |
| Equipment run time | `brick:Run_Time_Sensor` |
| Noise level (dB) | `bldg:Noise_Level_Sensor` *(custom — Brick has none)* |
| Vibration | `bldg:Vibration_Sensor` *(custom — Brick has none)* |
| Outside air temperature | `brick:Outside_Air_Temperature_Sensor` |

---

## Step 5: (optional) lay-term + recipe

If users ask with a lay term ("is the server-room fridge too cold?"), map it in
`input/concepts.ttl`:

```turtle
@prefix hbco: <http://ontosage.org/hbco#> .
@prefix brick: <https://brickschema.org/schema/Brick#> .
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

hbco:fridge_temperature a hbco:Concept ;
    skos:prefLabel "fridge temperature"@en ;
    hbco:layTerm "fridge"^^xsd:string ;
    hbco:mapsToBrickClass brick:Air_Temperature_Sensor ;
    hbco:requiresRecipe "fridge_temp_threshold" .
```

For threshold/range/aggregate answers, add a recipe to `input/recipes.yaml` (overrides global
`config/recipes.yaml`). Kinds: `threshold | range | aggregate | correlate | trend | estimate | benchmark`.

---

## Step 6: Ask

Ask the building about the new sensor in the chat: what it reads now, its average last week, and
which room is highest. An answer that says there are no readings names the period it looked in.

---

## Common mistakes

| Symptom | Fix |
|---|---|
| Point not in SPARQL after restart | Confirm the TTL is `input/*.ttl`; the startup loader logs `[ttl_uploader] startup ingestion`. Don't upload by hand. |
| Duplicate triples / sensor counted N× | A manual GraphDB upload alongside the startup loader. Clear the extra named/default graphs; let the loader own the file. |
| "No data" from SQL | The narrow table is empty or `storedAt` key ≠ a backend in `database_registry.yaml` / `building.yaml` storage filter. |
| A question about a floor finds nothing | The room is not linked to its floor: add `brick:isPartOf`. `read_back.py` counts such rooms. |
| Stale answers | Flush resp_cache: `docker exec redis-memory-store sh -c "redis-cli --scan --pattern 'resp_cache:*' \| xargs -r redis-cli del"` |
