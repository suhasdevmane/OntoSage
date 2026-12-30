# {NAME}: what to put in this folder

Everything here can be done in the console instead: start the building (last section), open
http://127.0.0.1:3001 and follow Get started. The pages Files, Model from lists, Records, Readings,
Opening hours and Access rules write the same files as this folder holds, check each one before it
is kept, and keep the version before.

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

## Readings

Exports from a building management system go into a table that the system keeps itself. It is there
from the first start. Send them on the Readings page of the console, or load them here:

    python scripts/load_readings.py {ID} exports/          # says what it understood
    python scripts/load_readings.py {ID} exports/ --go     # loads it

It reads CSV and Excel in the usual layouts, turns local time into UTC and converts units.

A database that already holds the readings is read where it is, and nothing is copied: add it on the
Databases page, or in `database_registry.yaml`, which has an example.
`docs/ADDING_A_DATA_SOURCE.md` has the details.

## Start it

1. `python scripts/use_building.py {ID}` makes this the active building and names anything that is
   still to be filled in. Only one building is active at a time; the one before is put back in its
   own folder. If one is running, stop it first with `docker compose down`.
2. `docker compose up -d`. The first start builds the images: it downloads several gigabytes and
   takes ten minutes or more.
3. Open the console at http://127.0.0.1:3001 and go on with Get started. You sign in with
   `ADMIN_USERNAME` and `ADMIN_PASSWORD` from the `.env` file. The questions are asked at
   http://127.0.0.1:3000.

The `.env` file (`.env.{ID}` while another building is active, and never added to git) is filled in
already. The system's own passwords are random ones. The language model is the one this computer
used for another building, or a model in Ollama on this computer. Another one is chosen on the
AI & Models page: any service that speaks the OpenAI protocol, OpenAI itself, or Ollama.

No readings are made up for this building. The demonstration publisher, which writes invented
readings into a database, is switched off in `docker-compose.{ID}.yml`.
