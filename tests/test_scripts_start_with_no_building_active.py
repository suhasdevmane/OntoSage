"""The scripts a manager runs on a folder start in a fresh clone, where there is no .env file."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[1]
_SETTINGS = ("SECRET", "PASSWORD", "API_KEY")


@pytest.mark.parametrize(
    "script", ["new_building", "use_building", "read_back", "load_readings", "files_reference"]
)
def test_a_script_says_what_it_does_without_settings(script: str, tmp_path: Path) -> None:
    clean = {k: v for k, v in os.environ.items() if not any(s in k for s in _SETTINGS)}
    done = subprocess.run(
        [sys.executable, str(REPO / "scripts" / f"{script}.py"), "--help"],
        cwd=tmp_path,  # settings are read from the .env of the folder a script is run in
        env=clean,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=100,
    )
    assert done.returncode == 0, done.stderr[-600:]
    assert "usage:" in done.stdout
