# -*- coding: utf-8 -*-
"""B2 + B5: every building's compose file publishes ports on loopback only and bounds the logs.

The role header is trusted (main.resolve_forwarded_user) on the strength of the orchestrator
and Open WebUI being reachable from the host loopback alone. A bare "8000:8000" publishes on
every interface, which is the exposure this guards against.

The files are copies of one another, and copies drift: until 25 December 2026 this test read
building 1's file only, and the other three still published both ports on every interface,
wrote unbounded logs and had no backup folder (BUG-1779). They are now compared as well.
"""

import copy

import pytest
import yaml

from tests.building_files import compose_of

pytestmark = pytest.mark.unit

_ALL = ("bldg1", "bldg2", "bldg3", "bldgtest")


@pytest.fixture(scope="module", params=_ALL)
def compose(request):
    return yaml.safe_load(compose_of(request.param).read_text(encoding="utf-8"))


def test_orchestrator_and_open_webui_publish_on_loopback_only(compose):
    services = compose["services"]
    for name in ("orchestrator", "open-webui"):
        ports = services[name].get("ports") or []
        assert ports, f"{name} publishes no port; the test would prove nothing"
        for port in ports:
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port!r} beyond loopback"


def test_no_published_port_in_the_file_lacks_the_loopback_prefix(compose):
    offenders = [
        (name, port)
        for name, svc in compose["services"].items()
        for port in (svc.get("ports") or [])
        if not str(port).startswith("127.0.0.1:")
    ]
    assert not offenders, offenders


def test_orchestrator_logs_are_bounded_json_file(compose):
    logging = compose["services"]["orchestrator"].get("logging")
    assert logging, "orchestrator has no logging block, so logs grow without a bound"
    assert logging["driver"] == "json-file"
    assert logging["options"]["max-size"] == "50m"
    assert str(logging["options"]["max-file"]) == "5"


#: What may differ between buildings: who writes the readings, and how much of a local card the
#: model is given.
_OWN = {"data-publisher"}
_OWN_ENV = {"OLLAMA_NUM_CTX", "OLLAMA_KEEP_ALIVE"}


def _shared_part(name):
    held = copy.deepcopy(yaml.safe_load(compose_of(name).read_text(encoding="utf-8")))
    held["services"] = {k: v for k, v in held["services"].items() if k not in _OWN}
    for service in held["services"].values():
        env = service.get("environment")
        if isinstance(env, list):
            service["environment"] = [e for e in env if str(e).split("=")[0] not in _OWN_ENV]
    return held


@pytest.mark.parametrize("name", _ALL[1:])
def test_a_building_differs_from_the_first_only_in_who_writes_its_readings(name):
    first, other = _shared_part("bldg1"), _shared_part(name)
    assert set(first["services"]) == set(other["services"])
    differ = [k for k in first["services"] if first["services"][k] != other["services"][k]]
    assert not differ, f"{name}'s compose file has drifted from bldg1's in {differ}"
    assert first.get("networks") == other.get("networks")
    assert first.get("volumes") == other.get("volumes")
