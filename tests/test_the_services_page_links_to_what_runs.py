"""Every link on the Services page goes to a port that the compose files publish.

The File Server was listed at 8081 and has been published on 8080 all along: it was shown as
running, because it is tried from inside, and its link opened nothing.
"""

import re
from pathlib import Path

import pytest

from orchestrator.services.service_catalog import SERVICE_CATALOG

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
#: A line of a service that runs, not one that is commented out: "127.0.0.1:8080:80".
_PUBLISHED = re.compile(r'(?m)^\s+-\s+"(?:127\.0\.0\.1:)?(\d+):\d+"')
_FILES = sorted(
    p
    for p in ROOT.glob("docker-compose*.yml")
    if re.fullmatch(r"docker-compose(\.bldg[123])?\.yml", p.name)
)


@pytest.mark.parametrize("path", _FILES, ids=lambda p: p.name)
def test_the_port_of_each_service_that_runs_is_published(path):
    published = {int(port) for port in _PUBLISHED.findall(path.read_text(encoding="utf-8"))}
    listed = {
        s["name"]: s["port"]
        for s in SERVICE_CATALOG
        # Ollama runs on the computer itself; the optional ones are off until switched on.
        if s["probe"] and "host.docker.internal" not in s["probe"]
    }
    assert {name: port for name, port in listed.items() if port not in published} == {}
