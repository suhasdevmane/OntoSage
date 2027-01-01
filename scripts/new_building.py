# -*- coding: utf-8 -*-
"""Start the folder of a new building, ready to be filled in.

    python scripts/new_building.py millhouse --name "Mill House" \\
        --namespace "http://example.com/millhouse#" --timezone America/New_York \\
        --unit "temperature=°F" --unit "air flow=cfm"

It makes a folder with the building's name, holding a building.yaml, a database_registry.yaml, an
example model and a README that says what goes where; an .env file for its passwords; and a compose
file with the demonstration publisher switched off, so that no reading is ever made up for it.
Nothing that exists is overwritten and nothing is started.

The passwords of the system's own parts are made up here, each a new random one, and are only in the
.env file. The language model is the one this computer already uses for another building; with none,
it is a model in Ollama on this computer. Either is changed on the AI & Models page.

Then: scripts/use_building.py, docker compose up -d, and the rest in the console. To work in files
instead: fill in the folder and run scripts/read_back.py on it first.
"""

from __future__ import annotations

import argparse
import re
import secrets
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from scripts.use_building import (  # noqa: E402
    KEY_OF,
    names_of,
    settings_of,
    still_to_set,
)

#: Between the parts of the system and used nowhere else, so nobody has to think of them. With one
#: at its example value the system does not start, and only a container's log said so.
_OUR_OWN = ("POSTGRES_USER_PASSWORD", "GRAPHDB_PASSWORD", "SECRET_KEY", "WEBUI_SECRET_KEY",
            "PIPELINE_API_KEY", "BACKUP_PASSPHRASE", "ADMIN_PASSWORD", "MYSQL_PASSWORD",
            "MYSQL_ROOT_PASSWORD")  # fmt: skip
#: The address the chat's first account signs in with. Nothing is ever sent to it.
_CHAT_ADMIN = "admin@ontosage.local"
#: Which language model answers, and how it is reached: the same for every building on a computer.
_MODEL_SERVICE = re.compile(
    r"(?:MODEL_PROVIDER|(?:HOSTED_LLM|OPENAI|OLLAMA)_(?:\w+_)?(?:KEY|URL|MODEL|MODEL_FAST)"
    r"|HOSTED_(?:LLM_MAX|PIPELINE)_CONCURRENCY|SAVED_MODEL_\w+|MODEL_TUNNEL_\w+)"
)
#: The part of the compose file that reaches a model server through SSH; it starts when it is named.
_TUNNEL = "model-tunnel"
#: Shared by every building and needed to know that a Conference_Room is a Room.
_SCHEMAS = ("Brick_v1.4.ttl", "Brick+extensions.ttl")
_PUBLISHER = "  data-publisher:\n"


def _fill(text: str, values: Dict[str, str]) -> str:
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def _write(path: Path, text: str) -> str:
    """Write a file that is not there yet, and say which it was."""
    if path.exists():
        return f"kept   {path.name} (it was there already)"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return f"made   {path.name}"


def _env(root: Path, values: Dict[str, str]) -> str:
    """.env.example with this building's own values, and the way it answers, in place."""
    config = root / "config"
    text = (root / ".env.example").read_text(encoding="utf-8")
    own = (config / "building_template" / "env.building").read_text(encoding="utf-8")
    answers = (config / "new_building_settings.txt").read_text(encoding="utf-8")
    for line in (_fill(own, values) + "\n" + answers).splitlines():
        if not line or line.startswith("#"):
            continue
        key = line.split("=", 1)[0]
        text = _set(text, key, line)
    for key in _OUR_OWN:
        text = _set(text, key, f"{key}={secrets.token_urlsafe(24)}")
    for key, value in _model_service(root)[1].items():
        text = _set(text, key, f"{key}={value}")
    return _first_account(text)


def _first_account(text: str) -> str:
    """The console's first account and the chat's: the same person, with the same password."""
    held = re.search(r"(?m)^ADMIN_PASSWORD=(.*)$", text)
    text = _set(text, "ADMIN_USERNAME", "ADMIN_USERNAME=admin")
    text = _set(text, "OPENWEBUI_ADMIN_EMAIL", f"OPENWEBUI_ADMIN_EMAIL={_CHAT_ADMIN}")
    return _set(
        text, "OPENWEBUI_ADMIN_PASSWORD", f"OPENWEBUI_ADMIN_PASSWORD={held[1] if held else ''}"
    )


def first_settings(root: Path, building_id: str) -> List[str]:
    """The .env file of a building that came with the repository, made from its template.

    Every password is one of our own, the language model is this computer's, and it answers the
    way a new building does. What was done, in words.
    """
    to = root / names_of(building_id)[1]
    template = root / f"{to.name}.example"
    text = template.read_text(encoding="utf-8")
    for key, value in settings_of(template).items():
        if value.upper().startswith("CHANGE-ME"):
            text = _set(text, key, f"{key}={secrets.token_urlsafe(24)}")
    answers = root / "config" / "new_building_settings.txt"
    for key, value in {**settings_of(answers), **_model_service(root)[1]}.items():
        text = _set(text, key, f"{key}={value}")
    said = [_write(to, _first_account(text))]
    said.append(f"       from {template.name}, with passwords made for this computer")
    if "host.docker.internal" in settings_of(to).get("MYSQL_HOST", ""):
        said.append("       Its readings are in your own MySQL: give the account MYSQL_USER there")
        said.append("       the password MYSQL_PASSWORD of this file")
    said.append("       The console's user and password: ADMIN_USERNAME, ADMIN_PASSWORD in it;")
    said.append(f"       the chat takes the same password, with {_CHAT_ADMIN}")
    return said


def _model_service(root: Path) -> Tuple[str, Dict[str, str]]:
    """The .env file of a building here that has a language model, and its settings for it.

    The active building first, then the ones that wait, the one changed last before the others.
    Copies and backups are passed over, and so is a file with the example's key still in it.
    """
    shipped = settings_of(root / ".env.example")
    waiting = sorted(root.glob(".env*"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in [root / ".env", *waiting]:
        held = settings_of(path)
        if path.name not in (".env", names_of(held.get("BUILDING_ID", ""))[1]):
            continue
        provider = held.get("MODEL_PROVIDER", "")
        key = KEY_OF.get(provider)
        if provider and (key is None or held.get(key, "") not in ("", shipped.get(key, ""))):
            taken = {k: v for k, v in held.items() if _MODEL_SERVICE.fullmatch(k) and v}
            if _TUNNEL in held.get("COMPOSE_PROFILES", ""):
                taken["COMPOSE_PROFILES"] = _TUNNEL  # and no other part that building starts
            return path.name, taken
    return "", {"MODEL_PROVIDER": "local"}


def _set(text: str, key: str, line: str) -> str:
    text, found = re.subn(rf"(?m)^{key}=.*$", lambda _m: line, text)
    return text if found else f"{text}\n{line}\n"


def _compose(root: Path) -> Optional[str]:
    """A compose file for any building, whose publisher of invented readings does not start."""
    files = sorted(root.glob("docker-compose.bldg[0-9].yml")) + [root / "docker-compose.yml"]
    for path in files:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        if text.count(_PUBLISHER) == 1:
            off = (
                "    # Writes INVENTED readings into the database. Off for a building with its own:\n"
                '    # it starts only with "docker compose --profile demo-data up -d".\n'
                '    profiles: ["demo-data"]\n'
            )
            return text.replace(_PUBLISHER, _PUBLISHER + off)
    return None


def create(root: Path, values: Dict[str, str]) -> List[str]:
    """Make the folder, the .env file and the compose file; what was made, in words."""
    name, folder = values["ID"], root / values["ID"]
    template = root / "config" / "building_template"
    said = []
    for source in sorted(p for p in template.rglob("*") if p.is_file()):
        to = folder / source.relative_to(template)
        said.append(_write(to, _fill(source.read_text(encoding="utf-8"), values)))
    (folder / "documents").mkdir(exist_ok=True)
    for schema in _SCHEMAS:
        held = next((p for p in sorted(root.glob(f"*/{schema}")) if p.parent != folder), None)
        if (folder / schema).exists():
            continue
        if held is None:
            said.append(f"MISSING {schema}: get it from brickschema.org and put it in {name}/")
        else:
            shutil.copyfile(held, folder / schema)
            said.append(f"made   {schema} (the Brick vocabulary, the same for every building)")
    said.append(_write(root / f".env.{name}", _env(root, values)))
    compose = _compose(root)
    if compose is None:
        said.append(
            "MISSING no compose file to copy: take docker-compose.bldg2.yml from the repository"
        )
    else:
        said.append(_write(root / f"docker-compose.{name}.yml", compose))
    return said


def is_timezone(name: str) -> bool:
    """Whether this names a timezone; by its form alone where Python came without the list.

    Python for Windows has no list of timezones of its own, so there every name was refused.
    """
    from zoneinfo import available_timezones

    known = available_timezones()
    return name in known if known else bool(re.fullmatch(r"UTC|[A-Z]\w+(?:/[A-Z][\w+-]+)+", name))


def main(argv: Optional[List[str]] = None) -> int:
    """Read the answers from the command line and make the folder."""
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("id", help="a short name in small letters, such as millhouse")
    ask.add_argument("--name", required=True, help='what people call it, such as "Mill House"')
    ask.add_argument("--namespace", help="as in the @prefix of your Turtle files")
    ask.add_argument("--timezone", required=True, help="such as Europe/London")
    ask.add_argument("--database", help="the database with the readings (the building's id)")
    ask.add_argument(
        "--unit", action="append", default=[], metavar="QUANTITY=UNIT", help='"temperature=°F"'
    )
    given = ask.parse_args(argv)
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,30}", given.id) or given.id == "input":
        ask.error("the id is small letters, digits and underscores, and starts with a letter")
    if settings_of(REPO / "input" / "env.building").get("BUILDING_ID") == given.id:
        ask.error(f"{given.id} is there already: it is the building in use now, in input/")
    if not is_timezone(given.timezone):
        ask.error(f"'{given.timezone}' is no timezone; write it as Europe/London")
    namespace = given.namespace or f"http://example.com/{given.id}#"
    if namespace[-1] not in "#/":
        ask.error("the namespace has to end with # or /")
    if any("=" not in u for u in given.unit):
        ask.error('write a unit as "temperature=°F"')
    units = "".join(
        f'\n  {q.strip()}: "{u.strip()}"' for q, u in (x.split("=", 1) for x in given.unit)
    )
    values = {
        "ID": given.id,
        "NAME": given.name.replace('"', "'"),
        "NAMESPACE": namespace,
        "TIMEZONE": given.timezone,
        "DATABASE": given.database or given.id,
        "UNITS": units or '\n  # temperature: "°F"',
    }
    for line in create(REPO, values):
        print(line)
    env = REPO / f".env.{given.id}"
    held = settings_of(env)
    provider = held.get("MODEL_PROVIDER", "")
    named = {"hosted": "HOSTED_LLM_MODEL", "openai": "OPENAI_MODEL"}.get(provider, "OLLAMA_MODEL")
    print(f"\nQuestions are answered by {held.get(named)} (MODEL_PROVIDER={provider}).")
    print("Another model is chosen on the AI & Models page of the console.")
    print(f"\nThe console's user and password are in {env.name}: ADMIN_USERNAME, ADMIN_PASSWORD.")
    print(f"The chat takes the same password, with {_CHAT_ADMIN}.")
    for line in still_to_set(env, REPO / given.id):
        print(f"To set in {env.name}: {line}")
    print(
        f"\nNext: python scripts/use_building.py {given.id}, then docker compose up -d, then open "
        "http://127.0.0.1:3001 and go on with Get started.\n"
        f"To fill in files first instead: read {given.id}/README.md."
    )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
