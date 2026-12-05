"""The server configuration: docker-compose.yml + docker-compose.prod.yml."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
PROD = ["-f", str(ROOT / "docker-compose.yml"), "-f", str(ROOT / "docker-compose.prod.yml")]
ATHENA = ["athena-worker", "athena-mcp", "athena-status"]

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


def test_published_ports_are_configurable_and_stay_local():
    result = config(
        ATHENA_VERSION="1.2.3", ATHENA_MCP_PUBLISH_PORT="18471", ATHENA_STATUS_PUBLISH_PORT="18472"
    )
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    published = {
        name: [(p["host_ip"], p["published"], p["target"]) for p in services[name]["ports"]]
        for name in ("athena-mcp", "athena-status")
    }
    assert published == {
        "athena-mcp": [("127.0.0.1", "18471", 8080)],
        "athena-status": [("127.0.0.1", "18472", 8081)],
    }


def test_published_ports_default_to_8080_and_8081():
    result = config(ATHENA_VERSION="1.2.3")
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert [p["published"] for p in services["athena-mcp"]["ports"]] == ["8080"]
    assert [p["published"] for p in services["athena-status"]["ports"]] == ["8081"]
