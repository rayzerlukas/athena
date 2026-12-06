"""The local stack: docker-compose.yml (also the base of the E2E stack)."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
ATHENA = ["athena-worker", "athena-web"]

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker compose")


def config(**env: str) -> dict:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("ATHENA_", "COMPOSE_"))}
    result = subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "docker-compose.yml"), "config", "--format", "json"],
        env=clean | env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)["services"]


def test_services():
    services = config()
    assert set(services) == {"postgres", "athena-worker", "athena-web", "athena-backup"}
    web = services["athena-web"]
    assert web["command"] == ["python", "-m", "athena", "web"]
    assert "/health" in " ".join(web["healthcheck"]["test"])
    assert "healthcheck" in services["athena-worker"]
    for name, service in services.items():
        assert service.get("restart") == "unless-stopped", name
    # modules live in the database: no semester files to mount or point to
    for name in ATHENA:
        assert "ATHENA_SEMESTERS_DIR" not in services[name].get("environment", {}), name
        targets = [v["target"] for v in services[name].get("volumes", [])]
        assert targets == ["/data/files"], (name, targets)


def test_image_is_configurable():
    services = config(ATHENA_IMAGE="athena:other")
    for name in ATHENA:
        assert services[name]["image"] == "athena:other", name


def test_published_port_is_configurable_and_stays_local():
    services = config(ATHENA_WEB_PUBLISH_PORT="18471")
    published = {
        name: [(p["host_ip"], p["published"], p["target"]) for p in service["ports"]]
        for name, service in services.items()
        if service.get("ports")
    }
    assert published == {"athena-web": [("127.0.0.1", "18471", 8080)]}


def test_published_port_defaults_to_8080():
    services = config()
    assert [p["published"] for p in services["athena-web"]["ports"]] == ["8080"]
