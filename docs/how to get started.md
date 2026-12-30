# How to get started

| You want to | Read |
|---|---|
| Set up your own building, in the browser | [Set up a new building](https://suhasdevmane.github.io/docs/new-building/) |
| Set up your own building with files and commands | [BUILDING_ONBOARDING.md](./BUILDING_ONBOARDING.md) |
| Look around a building that is ready | [Quick start](https://suhasdevmane.github.io/docs/quickstart/) |
| Ask questions in the chat | [Using OntoSage](https://suhasdevmane.github.io/docs/using-ontosage/), [USER_GUIDE.md](./USER_GUIDE.md) |

In short:

```bash
python scripts/new_building.py riverside --name "Riverside House" --timezone Europe/London
docker compose down                       # only if a building is running
python scripts/use_building.py riverside
docker compose up -d
```

Then open `http://127.0.0.1:3001`, sign in with `ADMIN_USERNAME` and `ADMIN_PASSWORD` from `.env`, and follow
**Get started**.
