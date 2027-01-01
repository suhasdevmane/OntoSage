"""A stranger's building: made, filled in, checked and made active with the documented commands.

The documented path failed at its first command, and the folder it copied its templates from
exists only while a building is active, which in a fresh clone none is (BUG-2179).
"""

import shutil

import pytest

import scripts.new_building as new
import scripts.use_building as use
from tests.building_files import ROOT

pytestmark = pytest.mark.unit

VALUES = {
    "ID": "millhouse",
    "NAME": "Mill House",
    "NAMESPACE": "http://example.com/millhouse#",
    "TIMEZONE": "America/New_York",
    "DATABASE": "mill",
    "UNITS": '\n  temperature: "°F"',
}
COMPOSE = "services:\n  orchestrator:\n    image: x\n  data-publisher:\n    image: y\n"


@pytest.fixture
def clone(tmp_path, monkeypatch):
    """A fresh clone: one building waiting, none active, no .env anywhere."""
    shutil.copytree(
        ROOT / "config" / "building_template", tmp_path / "config" / "building_template"
    )
    shutil.copy(ROOT / "config" / "new_building_settings.txt", tmp_path / "config")
    (tmp_path / ".env.example").write_text(
        "BUILDING_ID=bldg1\nBUILDING_TIMEZONE=Europe/London\nMYSQL_PASSWORD=change-me\n"
        "AGENT_FIRST_ENABLED=false\n",
        encoding="utf-8",
    )
    other = tmp_path / "bldg2"
    other.mkdir()
    (other / "building.yaml").write_text("building_id: bldg2\n", encoding="utf-8")
    for schema in new._SCHEMAS:
        (other / schema).write_text("# the vocabulary\n", encoding="utf-8")
    (tmp_path / ".env2").write_text(
        "BUILDING_ID=bldg2\nCOMPOSE_PROJECT_NAME=ontosage_bldg2\n", encoding="utf-8"
    )
    (tmp_path / "docker-compose.bldg2.yml").write_text(COMPOSE, encoding="utf-8")
    monkeypatch.setattr(use, "running", lambda project: [])
    return tmp_path


def test_everything_a_building_needs_is_made(clone):
    said = new.create(clone, VALUES)
    folder = clone / "millhouse"
    assert not [s for s in said if s.startswith("MISSING")]
    for name in ("building.yaml", "database_registry.yaml", "README.md", "env.building"):
        assert (folder / name).is_file(), name
    assert (folder / "documents").is_dir() and (folder / "Brick_v1.4.ttl").is_file()
    left = [p for p in folder.rglob("*") if p.is_file() and "{ID}" in p.read_text(encoding="utf-8")]
    assert not left


def test_a_new_building_is_answered_by_looking_things_up_first(clone):
    """The example settings keep the study's configuration, whose fixed routes know least about a
    building they were not written for; a new building starts with the way tested on those."""
    from shared.config import Settings

    new.create(clone, VALUES)
    lines = (clone / ".env.millhouse").read_text(encoding="utf-8").splitlines()
    assert "AGENT_FIRST_ENABLED=true" in lines and "AGENT_FIRST_ENABLED=false" not in lines
    chosen = (
        (ROOT / "config" / "new_building_settings.txt").read_text(encoding="utf-8").splitlines()
    )
    names = [line.split("=", 1)[0] for line in chosen if line and not line.startswith("#")]
    assert len(names) > 10 and not [n for n in names if n not in Settings.model_fields]


def test_what_was_said_is_what_the_system_reads(clone):
    import yaml

    new.create(clone, VALUES)
    said = yaml.safe_load((clone / "millhouse" / "building.yaml").read_text(encoding="utf-8"))
    assert said["building_id"] == "millhouse" and said["timezone"] == "America/New_York"
    assert said["units"] == {"temperature": "°F"}
    stores = yaml.safe_load(
        (clone / "millhouse" / "database_registry.yaml").read_text(encoding="utf-8")
    )
    assert set(said["storage"]["databases"]) == set(stores["databases"])
    env = (clone / ".env.millhouse").read_text(encoding="utf-8")
    assert "BUILDING_ID=millhouse" in env and "bldg1" not in env
    assert "BUILDING_TIMEZONE=America/New_York" in env and "COMPOSE_PROJECT_NAME" in env


def test_no_reading_is_made_up_for_a_new_building(clone):
    import yaml

    new.create(clone, VALUES)
    made = yaml.safe_load((clone / "docker-compose.millhouse.yml").read_text(encoding="utf-8"))
    assert made["services"]["data-publisher"]["profiles"] == ["demo-data"]
    assert "profiles" not in made["services"]["orchestrator"]


def test_the_repositorys_own_compose_file_has_the_publisher_to_switch_off():
    import yaml

    made = yaml.safe_load(new._compose(ROOT))
    assert made["services"]["data-publisher"]["profiles"] == ["demo-data"]


def test_nothing_that_exists_is_written_over(clone):
    new.create(clone, VALUES)
    mine = clone / "millhouse" / "building.yaml"
    mine.write_text("building_id: millhouse  # mine\n", encoding="utf-8")
    new.create(clone, VALUES)
    assert mine.read_text(encoding="utf-8").endswith("# mine\n")


def test_the_building_in_use_is_not_made_a_second_time(clone, monkeypatch, capsys):
    new.create(clone, VALUES)
    use.switch(clone, "millhouse")
    monkeypatch.setattr(new, "REPO", clone)
    with pytest.raises(SystemExit):
        new.main(["millhouse", "--name", "Mill House", "--timezone", "America/New_York"])
    assert "in use now" in capsys.readouterr().err
    assert not (clone / "millhouse").exists()


def test_the_example_model_is_a_model_with_nothing_to_put_right(clone):
    """What a manager copies from must itself be read in full."""
    import asyncio

    from rdflib import Graph

    from orchestrator.services.agent import read_back
    from tests.building_files import runner

    new.create(clone, VALUES)
    g = Graph()
    g.parse(clone / "millhouse" / "model_example.ttl.txt", format="turtle")
    r = asyncio.run(read_back.read_back(runner(g), VALUES["NAMESPACE"], ["readings"], "millhouse"))
    assert (r["building"], r["rooms"], r["sensors_with_readings"]) == ("Mill House", 1, 3)
    assert r["to_put_right"] == []
    assert r["opening_hours"] == (
        "Monday to Friday 07:00 to 19:00; Saturday 09:00 to 13:00; Sunday closed"
    )


def test_a_building_is_made_active_and_put_back(clone):
    new.create(clone, VALUES)
    use.switch(clone, "millhouse")
    assert use._id_in_folder(clone / "input") == "millhouse" and (clone / ".env").is_file()
    use.switch(clone, "bldg2")
    assert use._id_in_folder(clone / "input") == "bldg2"
    assert (clone / "millhouse").is_dir() and (clone / ".env.millhouse").is_file()
    use.switch(clone, None)
    assert not [n for n in use.ACTIVE if (clone / n).exists()]
    assert (clone / ".env2").is_file() and (clone / "docker-compose.bldg2.yml").is_file()


def test_nothing_moves_while_a_building_runs(clone, monkeypatch):
    new.create(clone, VALUES)
    use.switch(clone, "bldg2")
    monkeypatch.setattr(use, "running", lambda project: ["abc"])
    with pytest.raises(use.Stop, match="is running"):
        use.switch(clone, "millhouse")
    assert use._id_in_folder(clone / "input") == "bldg2"


@pytest.mark.parametrize("wrong", ["folder", "env", "taken"])
def test_files_that_disagree_stop_it_before_anything_moves(clone, wrong):
    new.create(clone, VALUES)
    use.switch(clone, "bldg2")
    if wrong == "folder":
        (clone / "millhouse" / "building.yaml").write_text("building_id: other\n", encoding="utf-8")
    if wrong == "env":
        (clone / ".env.millhouse").write_text("BUILDING_ID=other\n", encoding="utf-8")
    if wrong == "taken":
        (clone / ".env2").write_text("BUILDING_ID=bldg2\n", encoding="utf-8")
    before = sorted(p.name for p in clone.iterdir())
    with pytest.raises(use.Stop):
        use.switch(clone, "millhouse")
    assert sorted(p.name for p in clone.iterdir()) == before


def test_the_buildings_own_timezone_wins(monkeypatch):
    """Every .env is a copy of the example and says Europe/London (BUG-2178)."""
    from types import SimpleNamespace

    from shared import config

    s = SimpleNamespace(BUILDING_TIMEZONE="Europe/London")
    config._take_the_timezone(s, "America/New_York")
    assert s.BUILDING_TIMEZONE == "America/New_York"
    config._take_the_timezone(s, "New York")
    assert s.BUILDING_TIMEZONE == "America/New_York"
    config._take_the_timezone(s, None)
    assert s.BUILDING_TIMEZONE == "America/New_York"


def test_what_a_new_building_is_made_of_is_in_the_repository():
    """The settings were called ``.env``, which git leaves out: only this computer had them."""
    import subprocess

    template = [p for p in (ROOT / "config" / "building_template").rglob("*") if p.is_file()]
    needed = [*template, ROOT / "config" / "new_building_settings.txt", ROOT / ".env.example"]
    assert all(p.is_file() for p in needed)
    names = [p.relative_to(ROOT).as_posix() for p in needed]
    try:
        left_out = subprocess.run(
            ["git", "check-ignore", *names], cwd=ROOT, capture_output=True, text=True, timeout=30
        )
    except OSError:
        pytest.skip("git is not here to be asked")
    if left_out.returncode == 128:
        pytest.skip("not a git working copy")
    assert left_out.stdout.split() == []


def test_no_password_is_left_at_the_one_everybody_can_read(clone):
    """The system would not start on two of them, and only a container's log said which."""
    example = {k: v for k, v in use.settings_of(ROOT / ".env.example").items() if v}
    (clone / ".env.example").write_text(
        (ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8"
    )
    new.create(clone, VALUES)
    held = use.settings_of(clone / ".env.millhouse")
    assert len({held[k] for k in new._OUR_OWN}) == len(new._OUR_OWN)
    assert not [k for k in new._OUR_OWN if len(held[k]) < 24 or held[k] == example.get(k)]
    assert held["ADMIN_USERNAME"] == "admin"
    # One account opens the console and the chat, whoever opens the chat first.
    assert held["OPENWEBUI_ADMIN_PASSWORD"] == held["ADMIN_PASSWORD"]
    assert "@" in held["OPENWEBUI_ADMIN_EMAIL"]


def test_what_only_the_buildings_people_know_is_named(clone):
    (clone / ".env.example").write_text(
        "MODEL_PROVIDER=hosted\nHOSTED_LLM_API_KEY=your-key-here\nOPENAI_API_KEY=your_key\n"
        "MYSQL_PASSWORD=change-me   # a remark\nPG_PASSWORD=ontosage\n",
        encoding="utf-8",
    )
    new.create(clone, VALUES)
    env, folder = clone / ".env.millhouse", clone / "millhouse"

    def left():
        return [s.split(",")[0] for s in use.still_to_set(env, folder, clone / ".env.example")]

    assert left() == []  # it starts as it is: its own store, and a model on this computer
    made = env.read_text(encoding="utf-8")
    env.write_text(made.replace("PROVIDER=local", "PROVIDER=hosted"), encoding="utf-8")
    assert left() == ["HOSTED_LLM_API_KEY"]
    env.write_text(made, encoding="utf-8")
    registry = "databases:\n  bms:\n    password: ${PG_PASSWORD}\n    # password: ${OLD_PASSWORD}\n"
    (folder / "database_registry.yaml").write_text(registry, encoding="utf-8")
    assert left() == []  # storage.databases of building.yaml says which of them are used
    about = folder / "building.yaml"
    listed = about.read_text(encoding="utf-8").replace("    - readings\n", "    - bms\n")
    about.write_text(listed, encoding="utf-8")
    assert left() == ["PG_PASSWORD"]
    # With a value of its own beside it the building starts: one was said to and did not need to.
    told = registry.replace("${PG_PASSWORD}", '"${PG_PASSWORD:-its own}"')
    (folder / "database_registry.yaml").write_text(told, encoding="utf-8")
    assert left() == []
    (folder / "database_registry.yaml").write_text(
        told.replace(":-its own", ":-"), encoding="utf-8"
    )
    assert left() == ["PG_PASSWORD"]  # an empty one is none


def test_a_building_that_came_with_the_repository_is_used_with_one_command(clone):
    """Its fifteen passwords had to be thought of and typed into a copy of a template."""
    (clone / "bldg7").mkdir()
    (clone / "bldg7" / "building.yaml").write_text("building_id: bldg7\n", encoding="utf-8")
    (clone / "docker-compose.bldg7.yml").write_text("services: {}\n", encoding="utf-8")
    template = clone / ".env7.example"
    template.write_text(
        "BUILDING_ID=bldg7\nMODEL_PROVIDER=hosted\nSECRET_KEY=CHANGE-ME-random\n"
        "MYSQL_HOST=host.docker.internal\nMYSQL_PASSWORD=CHANGE-ME-too   # a remark\n",
        encoding="utf-8",
    )
    left = use.still_to_set(template, clone / "bldg7", clone / ".env.example")
    assert {s.split(",")[0] for s in left} >= {"SECRET_KEY", "MYSQL_PASSWORD"}
    said = " ".join(use._first_settings(clone, "bldg7", False))
    held = use.settings_of(clone / ".env7")
    assert "MYSQL_PASSWORD" in said and "CHANGE-ME" not in " ".join(held.values())
    assert len(held["SECRET_KEY"]) >= 24 and held["SECRET_KEY"] != held["MYSQL_PASSWORD"]
    assert held["OPENWEBUI_ADMIN_EMAIL"] in said
    assert (held["MODEL_PROVIDER"], held["AGENT_FIRST_ENABLED"]) == ("local", "true")
    assert use._first_settings(clone, "bldg7", False) == []  # made once, and never written over
    assert "bldg7 -> input" in use.switch(clone, "bldg7")


def test_the_language_model_of_this_computer_is_taken_over(clone):
    """Every new building asked for the key that the one beside it already had."""
    example = "MODEL_PROVIDER=hosted\nHOSTED_LLM_API_KEY=your-key-here\nHOSTED_LLM_MODEL=m0\n"
    (clone / ".env.example").write_text(example + "OLLAMA_MODEL=small\n", encoding="utf-8")
    here = "MODEL_PROVIDER=hosted\nHOSTED_LLM_API_KEY=k-1\nHOSTED_LLM_MODEL=m1\nSECRET_KEY=theirs\n"
    (clone / ".env2").write_text("BUILDING_ID=bldg2\n" + here, encoding="utf-8")
    for old in (".env2.before", ".env.bak"):  # a copy is not what is in use
        (clone / old).write_text(
            "BUILDING_ID=bldg2\n" + here.replace("k-1", "old"), encoding="utf-8"
        )
    new.create(clone, VALUES)
    held = use.settings_of(clone / ".env.millhouse")
    assert (held["HOSTED_LLM_API_KEY"], held["HOSTED_LLM_MODEL"]) == ("k-1", "m1")
    assert held["SECRET_KEY"] != "theirs" and held["OLLAMA_MODEL"] == "small"
    assert held["BUILDING_ID"] == "millhouse"


def test_readings_have_somewhere_to_go_from_the_first_start(clone):
    """A new building needed a database server of its own before anything could be loaded."""
    import yaml

    new.create(clone, VALUES)
    text = (clone / "millhouse" / "database_registry.yaml").read_text(encoding="utf-8")
    store = yaml.safe_load(text)["databases"]["readings"]
    assert store["type"] == "postgresql" and store["database"] == "millhouse_readings"
    assert "POSTGRES_USER_HOST" in store["host"] and store["table"]


@pytest.mark.parametrize("building", ["bldg1", "bldg2", "bldg3"])
def test_the_readings_may_be_on_another_computer(building):
    """The compose file named the address itself, whatever the .env file said (BUG-2302)."""
    import yaml

    text = (ROOT / f"docker-compose.{building}.yml").read_text(encoding="utf-8")
    given = yaml.safe_load(text)["services"]["orchestrator"]["environment"]
    for name in ("MYSQL_HOST", "MYSQL_PORT", "MYSQL_USER", "MYSQL_PASSWORD", "MYSQL_DATABASE"):
        assert [g for g in given if g.startswith(f"{name}=${{{name}:-")], name


def test_a_timezone_is_known_where_python_has_no_list_of_them(monkeypatch):
    """Python for Windows comes without one, and the first command refused every timezone."""
    import zoneinfo

    monkeypatch.setattr(zoneinfo, "available_timezones", lambda: set())
    assert new.is_timezone("Europe/London") and new.is_timezone("America/Argentina/Buenos_Aires")
    assert new.is_timezone("UTC") and not new.is_timezone("London time")
    monkeypatch.setattr(zoneinfo, "available_timezones", lambda: {"Europe/London"})
    assert new.is_timezone("Europe/London") and not new.is_timezone("Europe/Lodnon")
