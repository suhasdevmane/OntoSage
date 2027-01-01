# OntoSage admin console (`:3001`)

Where a building is set up and looked after. It is a static page (HTML and plain JavaScript) served by
nginx, which passes `/api`, `/auth`, `/chat` and `/health` on to the orchestrator: one origin, no build
step, no `node_modules`. A change to a file in `html/` counts at the next reload of the page.

What each page does, with pictures, is in [Admin console](https://suhasdevmane.github.io/docs/admin-console/), and how to set up a
building with it in [Set up a new building](https://suhasdevmane.github.io/docs/new-building/).

## Pages and where they are written

| Page | Code | Endpoints under `/api/v1/admin/` |
|---|---|---|
| Overview, Get started | `building.js` | `onboarding/status?part=…`, `ai-config/test` |
| Files | `building.js` | `files/*` |
| Model from lists | `building.js` | `model-lists` |
| Records | `building.js` | `registers/*` |
| Readings | `building.js` | `readings/*` |
| Opening hours | `building.js` | `opening/*` |
| Access rules | `building.js` | `policies` |
| Ontology | `app.js` | `ontology/*`, `capabilities`, `reindex/*` |
| Databases | `app.js` | `databases/*` |
| Integrations | `app.js` | `integrations`, `channels/<id>/test` |
| Demonstration | `app.js` | `/api/v1/datasources*` |
| Ask (test) | `app.js` | `/chat` |
| Questions & reports | `building.js` | `unanswered`, `reports` |
| Users & Access | `app.js` | `users`, `role-access` |
| AI & Models | `models.js` | `models`, `models/names`, `models/check`, `models/use`, `models/stand-in` |
| Settings, Services, Health, Audit | `app.js` | `env`, `services`, `/health`, `audit` |

The server side of the building pages is `orchestrator/admin_building.py`, of AI & Models
`orchestrator/admin_models.py`, and of the others `orchestrator/main.py`.

## Signing in

Any account with the `admin` role. The first one is made at the start from `ADMIN_USERNAME` and
`ADMIN_PASSWORD` in `.env`, which the setup scripts fill in. An existing account is never overwritten.
Another one on the command line:

```bash
docker exec ontosage-orchestrator python /app/orchestrator/create_admin.py <user> <pass>
```

## What counts at once and what needs a restart

- Files, model lists, registers, readings, opening hours, access rules, accounts and roles count at once.
- `.env`, the language model and database connections are read at the start. The page says so and offers
  **Restart service**, which restarts the orchestrator inside its container. A setting that another
  container reads needs `docker compose up -d` on the computer itself; the page names it.

## Safety

- The port is bound to `127.0.0.1`: the console can be reached only from the computer it runs on.
- Every changing action needs the `system:admin` permission and is written to the audit log.
- Passwords and keys are shown as `********`. Leaving a masked field as it is keeps its value.
- A file is checked before it is kept, and the version it replaces is kept in `input/.trash/`.
- Connections and data sources added here go to `database_registry.custom.yaml` and
  `datasources.custom.yaml`; the files written by hand are not changed.

## Run it

```bash
docker compose up -d orchestrator config-panel
# open http://127.0.0.1:3001
```
