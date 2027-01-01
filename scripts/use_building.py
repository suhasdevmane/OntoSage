# -*- coding: utf-8 -*-
"""Make a building the active one, and put the one before back in its own folder.

    python scripts/use_building.py millhouse             # switch to it
    python scripts/use_building.py --none                # put the active one back, use none
    python scripts/use_building.py millhouse --dry-run   # say what would be done

One building is active at a time. The active one is input/, .env and docker-compose.yml; every
other waits in <id>/, .env.<id> and docker-compose.<id>.yml (bldg1 to bldg4 use .env1 to .env4).
Switching is renaming, so nothing is copied and nothing is lost. It stops, before it renames
anything, when a building is running (its folders are in use), when a name is taken, or when the
files of the building disagree about which building they are.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[1]
ACTIVE = ("input", ".env", "docker-compose.yml")
#: The key each kind of model service asks for (MODEL_PROVIDER); a local one asks for none.
KEY_OF = {
    "hosted": "HOSTED_LLM_API_KEY",
    "openai": "OPENAI_API_KEY",
    "cloud": "OLLAMA_CLOUD_API_KEY",
}


class Stop(Exception):
    """Why nothing was changed."""


def _value(path: Path, pattern: str) -> str:
    if not path.is_file():
        return ""
    m = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    return m.group(1).strip().strip("\"'") if m else ""


def _id_in_env(path: Path) -> str:
    return _value(path, r"^BUILDING_ID=([^\r\n#]*)")


def _id_in_folder(folder: Path) -> str:
    return _value(folder / "building.yaml", r"^building_id:\s*([^\r\n#]*)")


def settings_of(path: Path) -> Dict[str, str]:
    """The names and values of an .env file, without the remarks beside them."""
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    found = re.findall(r"^([A-Z][A-Z0-9_]*)=([^\r\n]*)", text, re.MULTILINE)
    return {k: re.sub(r"(?:^|\s+)#.*$", "", v).strip().strip("\"'") for k, v in found}


def _of_those_in_use(registry: str, building: Path) -> str:
    """The entries of a database registry that the building uses; all of them when it lists none."""
    text = building.read_text(encoding="utf-8") if building.is_file() else ""
    said = re.search(r"(?m)^  databases:[ \t]*\r?\n((?:[ \t]*(?:-.*|#.*)?\r?\n?)*)", text)
    used = set(re.findall(r"(?m)^\s*-\s*([\w-]+)", said.group(1))) if said else set()
    blocks = re.split(r"(?m)^(?=  [\w-]+:)", registry)
    return "".join(
        b
        for b in blocks
        if not used
        or re.match(r"  ([\w-]+):", b) is None
        or re.match(r"  ([\w-]+):", b).group(1) in used
    )


def still_to_set(env: Path, folder: Path, example: Path = REPO / ".env.example") -> List[str]:
    """What only the building's own people know and has not been filled in, by name and use.

    Without them the containers start, and one of them restarts for ever.
    """
    have, shipped = settings_of(env), settings_of(example)
    wanted: Dict[str, str] = {}
    registry = folder / "database_registry.yaml"
    named = registry.read_text(encoding="utf-8") if registry.is_file() else ""
    named = _of_those_in_use(re.sub(r"(?m)^\s*#.*$", "", named), folder / "building.yaml")
    # One with a value of its own beside it, "${NAME:-value}", does not hold the start up.
    for name in re.findall(r"\$\{([A-Z][A-Z0-9_]*(?:PASSWORD|TOKEN|KEY))\b(?!:-[^}\s])", named):
        wanted.setdefault(name, "asked for by database_registry.yaml")
    strict = have.get("STRICT_SECRETS", "true").lower() == "true"
    for name, value in have.items():
        if strict and value.upper().startswith("CHANGE-ME"):  # a template not filled in
            wanted.setdefault(name, "still as the template has it")
    provider = have.get("MODEL_PROVIDER", "")
    if provider in KEY_OF:
        use = f"the key of the model service (MODEL_PROVIDER={provider})"
        wanted[KEY_OF[provider]] = use
    return [
        f"{name}, {use}"
        for name, use in wanted.items()
        if have.get(name, "").upper().startswith("CHANGE-ME")
        or have.get(name, "") in ("", shipped.get(name, ""))
    ]


def names_of(building_id: str) -> Tuple[str, str, str]:
    """The folder, the .env file and the compose file a building waits in."""
    n = re.fullmatch(r"bldg(\d+)", building_id)
    return (
        building_id,
        f".env{n.group(1)}" if n else f".env.{building_id}",
        f"docker-compose.{building_id}.yml",
    )


def running(project: str) -> List[str]:
    """The containers of a compose project that are up; none when Docker is not there."""
    try:
        done = subprocess.run(
            ["docker", "ps", "--filter", f"label=com.docker.compose.project={project}", "-q"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return done.stdout.split()


def _back(root: Path) -> List[Tuple[Path, Path]]:
    """The renames that put the active building back; [] when none is active."""
    there = [root / n for n in ACTIVE if (root / n).exists()]
    if not there:
        return []
    building_id = _id_in_folder(root / "input") or _id_in_env(root / ".env")
    if not building_id:
        raise Stop(
            "something is active and does not say which building it is (input/building.yaml)"
        )
    said = _id_in_env(root / ".env")
    if said and said != building_id:
        raise Stop(f"input/ is {building_id} and .env is {said}: put them right by hand first")
    project = _value(root / ".env", r"^COMPOSE_PROJECT_NAME=([^\r\n#]*)")
    if project and running(project):
        raise Stop(f"{building_id} is running. Stop it first: docker compose -p {project} down")
    moves = [
        (root / a, root / b) for a, b in zip(ACTIVE, names_of(building_id)) if (root / a).exists()
    ]
    for _, to in moves:
        if to.is_dir() and not any(to.iterdir()):
            continue  # an empty folder of its name is no building
        if to.exists():
            raise Stop(f"{to.name} exists already, so {building_id} cannot be put back there")
    return moves


def _forth(root: Path, building_id: str) -> List[Tuple[Path, Path]]:
    """The renames that make a waiting building the active one."""
    folder, env, compose = (root / n for n in names_of(building_id))
    missing = [p.name for p in (folder, env, compose) if not p.exists()]
    if missing:
        raise Stop(
            f"{building_id} has no {' and no '.join(missing)}. "
            "Make a new building with scripts/new_building.py"
        )
    for where, said in (
        (folder.name + "/building.yaml", _id_in_folder(folder)),
        (env.name, _id_in_env(env)),
    ):
        if said != building_id:
            raise Stop(f"{where} says it is '{said}', not '{building_id}'")
    return list(zip((folder, env, compose), (root / n for n in ACTIVE)))


def switch(root: Path, building_id: Optional[str], dry_run: bool = False) -> List[str]:
    """Do the renames, all of them or none; what was done, in words."""
    if building_id and _id_in_folder(root / "input") == building_id:
        return [f"{building_id} is the active building already"]
    moves = _back(root) + (_forth(root, building_id) if building_id else [])
    done: List[Tuple[Path, Path]] = []
    try:
        for frm, to in moves if not dry_run else []:
            if to.is_dir() and not any(to.iterdir()):
                to.rmdir()
            frm.rename(to)
            done.append((frm, to))
    except OSError as exc:
        for frm, to in reversed(done):
            to.rename(frm)
        raise Stop(f"a file is in use ({exc}); everything is as it was") from exc
    return [f"{frm.name} -> {to.name}" for frm, to in moves] or ["no building is active"]


def _first_settings(root: Path, building_id: Optional[str], dry_run: bool) -> List[str]:
    """Make the settings of a building that came with the repository, the first time it is used."""
    if not building_id or _id_in_folder(root / "input") == building_id:
        return []
    env = root / names_of(building_id)[1]
    if env.exists() or not (root / f"{env.name}.example").is_file():
        return []
    if dry_run:
        raise Stop(f"{env.name} is not there yet; without --dry-run it is made from its template")
    sys.path.insert(0, str(REPO))
    from scripts.new_building import first_settings

    return first_settings(root, building_id)


def main(argv: Optional[List[str]] = None) -> int:
    """Switch, or say why not."""
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("id", nargs="?", help="the building to use")
    ask.add_argument("--none", action="store_true", help="put the active one back and use none")
    ask.add_argument("--dry-run", action="store_true", help="say what would be done")
    given = ask.parse_args(argv)
    if bool(given.id) == given.none:
        ask.error("name a building, or say --none")
    try:
        for line in _first_settings(REPO, given.id, given.dry_run):
            print(line)
        for line in switch(REPO, given.id, given.dry_run):
            print(line)
    except Stop as why:
        print(f"Nothing was changed: {why}", file=sys.stderr)
        return 1
    if given.id and not given.dry_run:
        left = still_to_set(REPO / ".env", REPO / "input")
        print(f"\n{given.id} is active.", "" if left else "Start it with: docker compose up -d")
        for line in left:
            print(f"It will not start before this is set in .env: {line}")
        print("What is read in its files, and what to put right: python scripts/read_back.py input")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
