# {NAME}: what to put in this folder

Fill in the folder from the top. Each part makes more questions answerable, and the system says so
when a question needs a part that is missing. No program code has to change.

| Put here | What it gives | Needed |
|---|---|---|
| `{ID}.ttl` (any number of `.ttl` files) | The building, floors, rooms, equipment and sensors, in Brick or RealEstateCore. See `model_example.ttl.txt` | yes |
| `database_registry.yaml` | Where the readings are kept | for any question about readings |
| `building.yaml` | The timezone, and the units of sensors that state none | yes |
| `{ID} floor 1.dwg` and `.pdf`, one for each floor | Areas, neighbours, routes, and floor plans in answers | no |
| `documents/building_function_register.md`, a form that is there already | What the building does by itself, in a power cut, in a fire. Fill in the lines you know | no, but a quarter of all questions are of this kind |
| `documents/` with `.md`, `.txt` or `.pdf` files | Manuals, policies, contacts and house rules | no |
| `concepts.ttl` | Your own words for things ("the Hub" for the canteen) | no |

Records such as inspections, contracts, faults and bookings can go in the model too, or be written
as tables in `documents/`: see `docs/RECORD_DOCUMENTS.md`. So can what was changed to save energy, what
it cost and what it saved, which no meter can tell.

## Check it before you start anything

    python scripts/read_back.py {ID}

This lists what was understood of the files and what to put right, the worst first. It needs no
running service and changes nothing. Run it again after every change.

## Readings in exported files

A database that already holds the readings is read where it is: `database_registry.yaml` names its
table and columns. Exports from a building management system are loaded once:

    python scripts/load_readings.py {ID} exports/          # says what it understood
    python scripts/load_readings.py {ID} exports/ --go     # loads it

It reads CSV and Excel in the usual layouts, turns local time into UTC and converts units.
`docs/ADDING_A_DATA_SOURCE.md` has the details.

## Start it

1. Fill in `.env.{ID}` (it is never added to git):
   - the database with the readings: `MYSQL_HOST`, `MYSQL_USER`, `MYSQL_PASSWORD`, or the names your
     `database_registry.yaml` uses;
   - the language model: `MODEL_PROVIDER=hosted` with `HOSTED_LLM_BASE_URL`, `HOSTED_LLM_API_KEY` and
     `HOSTED_LLM_MODEL` for any service that speaks the OpenAI protocol, `openai` with
     `OPENAI_API_KEY`, or `local` for a model in Ollama on this computer.

   The system's own passwords are filled in already, each a random one. `ADMIN_USERNAME` and
   `ADMIN_PASSWORD` are what you sign in to the console with.
2. `python scripts/use_building.py {ID}` makes this the active building and names what is still to be
   filled in. Only one building is active at a time; the one before is put back in its own folder.
3. `docker compose up -d`, then open the console at `/admin`, tab Onboarding. The first start
   builds the images: it downloads several gigabytes and takes ten minutes or more.

No readings are made up for this building. The demonstration publisher, which writes invented
readings into a database, is switched off in `docker-compose.{ID}.yml`.
