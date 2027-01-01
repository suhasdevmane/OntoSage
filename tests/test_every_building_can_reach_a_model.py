# -*- coding: utf-8 -*-
"""Every building's compose file can reach a model behind SSH, and keeps keys from generated code.

The compose files are copies of one another, and a copy that is forgotten is found on the day the
building is started: bldg2's and bldg3's asked an address without a DNS record for Ollama Cloud
(BUG-175) months after it was put right in the first.
"""

import subprocess
from pathlib import Path

import pytest
import yaml

from orchestrator.services import saved_models

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = sorted(ROOT.glob("docker-compose.bldg*.yml")) + [
    p for p in [ROOT / "docker-compose.yml"] if p.is_file()
]


@pytest.fixture(params=COMPOSE, ids=lambda p: p.name)
def compose(request):
    return yaml.safe_load(request.param.read_text(encoding="utf-8"))


def test_there_are_compose_files_to_read():
    assert len(COMPOSE) >= 3


def test_the_tunnel_is_there_and_starts_only_when_asked_for(compose):
    tunnel = compose["services"]["model-tunnel"]
    assert tunnel["profiles"] == ["model-tunnel"]
    assert not tunnel.get("ports"), "the model would be open to everybody in the network"
    ours = compose["services"]["orchestrator"]["networks"]
    assert set(tunnel["networks"]) & set(ours), "the orchestrator could not reach it"


def test_code_a_model_wrote_is_not_given_the_keys(compose):
    """The sandbox was started with the whole of .env: every password and the model's key."""
    sandbox = compose["services"]["code-executor"]
    assert not sandbox.get("env_file")
    from_env = [str(x) for x in sandbox.get("environment") or [] if "=${" in str(x)]
    names = [x.split("=")[0] for x in from_env]
    assert not [n for n in names if "KEY" in n or "PASSWORD" in n or "TOKEN" in n]


def test_no_compose_file_asks_an_address_that_does_not_exist(compose):
    assert "api.ollama.ai" not in yaml.safe_dump(compose)


def test_the_tunnel_has_its_files():
    for name in ("Dockerfile", "tunnel.sh"):
        assert (ROOT / "model-tunnel" / name).is_file()
    assert b"\r\n" not in (ROOT / "model-tunnel" / "tunnel.sh").read_bytes()


def test_the_owners_own_model_server_stays_out_of_the_repository():
    """Its program is not for other users, and its key must never be. The guide needs neither."""
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    private = [f"model-server/{name}" for name in ("gateway.py", "gateway.env", "serve.sh")]
    hidden = subprocess.run(
        ["git", "check-ignore", *private], cwd=ROOT, capture_output=True, text=True
    )
    assert hidden.stdout.split() == private
    kept = subprocess.run(
        ["git", "ls-files", "model-server"], cwd=ROOT, capture_output=True, text=True
    )
    assert kept.stdout == ""
    for guide in ("MODELS.md", "DEPLOYMENT.md"):
        text = (ROOT / "docs" / guide).read_text(encoding="utf-8")
        assert "model-server/" not in text and "gateway.py" not in text, guide


def test_the_guide_names_every_service_a_model_can_be_taken_from():
    guide = (ROOT / "docs" / "MODELS.md").read_text(encoding="utf-8")
    for one in saved_models.services():
        short = one["name"].split(" on this computer")[0].removeprefix("Google ")
        assert short in guide, one["name"]
        if one.get("key_from"):
            assert one["key_from"] in guide, one["name"]
