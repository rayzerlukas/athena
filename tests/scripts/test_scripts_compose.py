"""The server configuration: docker-compose.yml + docker-compose.prod.yml."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
PROD = ["-f", str(ROOT / "docker-compose.yml"), "-f", str(ROOT / "docker-compose.prod.yml")]
ATHENA = ["athena-worker", "athena-web"]

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker compose")


def config(**env: str) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("ATHENA_", "COMPOSE_"))}
    return subprocess.run(
        ["docker", "compose", *PROD, "config", "--format", "json"],
        env=clean | env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def compose_version() -> str:
    return subprocess.run(
        ["docker", "compose", "version"], capture_output=True, text=True, check=False
    ).stdout.strip()


def test_prod_uses_the_released_image_and_never_builds():
    result = config(ATHENA_VERSION="1.2.3")
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    for name in ATHENA:
        assert services[name]["image"] == "ghcr.io/rayzerlukas/athena:1.2.3", name
        assert "build" not in services[name], (name, compose_version())
    for name, service in services.items():
        assert service.get("restart") == "unless-stopped", name
        for port in service.get("ports", []):  # Funnel/serve proxy from localhost
            assert port["host_ip"] == "127.0.0.1", (name, port)
    assert "healthcheck" in services["athena-worker"]
    assert "athena-backup" in services
    # modules live in the database (#72): no semester files to mount or point to
    for name in ATHENA:
        assert "ATHENA_SEMESTERS_DIR" not in services[name].get("environment", {}), name
        targets = [v["target"] for v in services[name].get("volumes", [])]
        assert targets == ["/data/files"], (name, targets)


def test_prod_requires_a_version():
    result = config()
    assert result.returncode != 0
    assert "ATHENA_VERSION" in result.stderr


def test_services():
    result = config(ATHENA_VERSION="1.2.3")
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert set(services) == {"postgres", "athena-worker", "athena-web", "athena-backup"}
    web = services["athena-web"]
    assert web["command"] == ["python", "-m", "athena", "web"]
    assert "/health" in " ".join(web["healthcheck"]["test"])


def test_published_port_is_configurable_and_stays_local():
    result = config(ATHENA_VERSION="1.2.3", ATHENA_WEB_PUBLISH_PORT="18471")
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    published = {
        name: [(p["host_ip"], p["published"], p["target"]) for p in service["ports"]]
        for name, service in services.items()
        if service.get("ports")
    }
    assert published == {"athena-web": [("127.0.0.1", "18471", 8080)]}


def test_published_port_defaults_to_8080():
    result = config(ATHENA_VERSION="1.2.3")
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert [p["published"] for p in services["athena-web"]["ports"]] == ["8080"]
