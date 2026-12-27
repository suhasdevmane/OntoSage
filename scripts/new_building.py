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
.env file. The ones it cannot know (the database with the readings, the model service) are named.

Then: fill in the folder, run scripts/read_back.py on it, and scripts/use_building.py to start.
"""

from __future__ import annotations

import argparse
import re
import secrets
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from scripts.use_building import still_to_set  # noqa: E402

#: Between the parts of the system and used nowhere else, so nobody has to think of them. With one
#: at its example value the system does not start, and only a container's log said so.
_OUR_OWN = ("POSTGRES_USER_PASSWORD", "GRAPHDB_PASSWORD", "SECRET_KEY", "WEBUI_SECRET_KEY",
            "PIPELINE_API_KEY", "BACKUP_PASSPHRASE", "ADMIN_PASSWORD")  # fmt: skip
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
    return _set(text, "ADMIN_USERNAME", "ADMIN_USERNAME=admin")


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
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(given.timezone)
    except Exception:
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
    print(f"\nThe console's user and password are in {env.name}: ADMIN_USERNAME, ADMIN_PASSWORD.")
    for line in still_to_set(env, REPO / given.id):
        print(f"To set in {env.name}: {line}")
    print(f"\nNext: read {given.id}/README.md, then run: python scripts/read_back.py {given.id}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
