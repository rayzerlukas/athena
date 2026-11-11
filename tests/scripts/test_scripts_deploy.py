"""scripts/deploy-athena.sh with fake `git` and `docker` commands that record their calls."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]

pytestmark = pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX shell")

FAKE = """#!/bin/sh
echo "$(basename "$0") $*" >> "$CALLS"
if [ "$1 $2" = "compose ps" ]; then printf '%s\\n' $RUNNING; fi
"""


@pytest.fixture
def server(tmp_path):
    """A server checkout: scripts/deploy-athena.sh, .env, and fake git/docker on PATH."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts" / "deploy-athena.sh", tmp_path / "scripts")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("git", "docker"):
        (bin_dir / name).write_text(FAKE)
        (bin_dir / name).chmod(0o755)
    env = os.environ | {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "CALLS": str(tmp_path / "calls"),
        "RUNNING": "athena-worker athena-backup",
    }
    return tmp_path, env


def deploy(server, *args: str, **env_overrides: str) -> subprocess.CompletedProcess:
    path, env = server
    return subprocess.run(
        ["sh", str(path / "scripts" / "deploy-athena.sh"), *args],
        env=env | env_overrides,
        capture_output=True,
        text=True,
        check=False,
    )


def calls(server) -> list[str]:
    return (server[0] / "calls").read_text().splitlines()


ENV = "COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml\nATHENA_LOG_JSON=true\n"


def test_deploy_backs_up_checks_out_and_restarts(server):
    (server[0] / ".env").write_text(ENV + "ATHENA_VERSION=0.1.0\nATHENA_MCP_PORT=8080\n")
    result = deploy(server, "0.2.0")
    assert result.returncode == 0, result.stderr
    assert calls(server) == [
        "docker compose ps --status running --services",
        "docker compose exec -T athena-backup sh /backup/backup.sh once pre-0.2.0",
        "git fetch --quiet --tags origin",
        "git -c advice.detachedHead=false checkout --quiet athena-v0.2.0",
        "docker compose pull --quiet",
        "docker compose up -d --remove-orphans",
    ]
    env = (server[0] / ".env").read_text()
    assert "ATHENA_VERSION=0.2.0\n" in env and "0.1.0" not in env
    assert "ATHENA_MCP_PORT=8080" in env  # other settings untouched


def test_first_deploy_adds_the_version_and_skips_the_backup(server):
    (server[0] / ".env").write_text(ENV.rstrip("\n"))  # no trailing newline
    result = deploy(server, "0.1.0", RUNNING="")
    assert result.returncode == 0, result.stderr
    assert not any("backup.sh" in c for c in calls(server))
    assert (server[0] / ".env").read_text().endswith("ATHENA_LOG_JSON=true\nATHENA_VERSION=0.1.0\n")


@pytest.mark.parametrize("version", ["", "latest", "v0.2.0", "0.2"])
def test_rejects_versions_that_are_no_release(server, version):
    (server[0] / ".env").write_text(ENV)
    assert deploy(server, version).returncode == 2
    assert not (server[0] / "calls").exists()


def test_requires_the_prod_compose_file(server):
    (server[0] / ".env").write_text("ATHENA_LOG_JSON=true\n")
    result = deploy(server, "0.2.0")
    assert result.returncode == 1 and "COMPOSE_FILE" in result.stderr
    assert not (server[0] / "calls").exists()


def test_stops_when_the_release_tag_is_missing(server):
    (server[0] / ".env").write_text(ENV)
    fail_checkout = 'if [ "$1" = "-c" ]; then exit 1; fi\n'
    git = server[0] / "bin" / "git"
    git.write_text(FAKE + fail_checkout)
    result = deploy(server, "9.9.9")
    assert result.returncode == 1
    assert not any("pull" in c or " up " in c for c in calls(server))
    assert "ATHENA_VERSION" not in (server[0] / ".env").read_text()
