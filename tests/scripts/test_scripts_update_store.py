import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "update_store", Path(__file__).parents[2] / "scripts" / "update_store.py"
)
assert spec and spec.loader
update_store = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_store)

OLD = "sha256:" + "0" * 64
NEW = "sha256:" + "ab" * 32

MANIFEST = """manifestVersion: 1
id: olymp-athena
# Placeholder until the first athena release
version: "0.0.0"
port: 8471
"""

COMPOSE = f"""x-athena: &athena
  image: ghcr.io/rayzerlukas/athena:0.0.0@{OLD}
services:
  postgres:
    image: postgres:17-alpine@sha256:{"1" * 64}
  backup-script:
    image: "ghcr.io/rayzerlukas/athena:0.0.0@{OLD}"
"""


@pytest.fixture
def store(tmp_path: Path) -> Path:
    app = tmp_path / "olymp-athena"
    app.mkdir()
    (app / "umbrel-app.yml").write_text(MANIFEST)
    (app / "docker-compose.yml").write_text(COMPOSE)
    return tmp_path


def test_updates_version_and_every_athena_image(store: Path, capsys: pytest.CaptureFixture[str]):
    assert update_store.main(["--store", str(store), "--version", "1.2.3", "--digest", NEW]) == 0
    manifest = (store / "olymp-athena" / "umbrel-app.yml").read_text()
    compose = (store / "olymp-athena" / "docker-compose.yml").read_text()
    assert 'version: "1.2.3"\n' in manifest and "manifestVersion: 1" in manifest
    assert compose.count(f"ghcr.io/rayzerlukas/athena:1.2.3@{NEW}") == 2
    assert OLD not in compose
    assert f"postgres:17-alpine@sha256:{'1' * 64}" in compose  # other images untouched
    assert capsys.readouterr().out.count("updated ") == 2


def test_second_run_changes_nothing(store: Path, capsys: pytest.CaptureFixture[str]):
    args = ["--store", str(store), "--version", "1.2.3", "--digest", NEW]
    assert update_store.main(args) == 0
    capsys.readouterr()
    assert update_store.main(args) == 0
    assert capsys.readouterr().out == "store already up to date\n"


def test_image_without_digest_gets_one():
    text = "image: ghcr.io/rayzerlukas/athena:main\n"
    assert update_store.update_compose(text, "2.0.0", NEW) == (
        f"image: ghcr.io/rayzerlukas/athena:2.0.0@{NEW}\n"
    )


@pytest.mark.parametrize(
    ("version", "digest"),
    [("v1.2.3", NEW), ("1.2", NEW), ("1.2.3", "sha256:abc"), ("1.2.3", "0" * 64)],
)
def test_rejects_bad_input(store: Path, version: str, digest: str):
    args = ["--store", str(store), "--version", version, "--digest", digest]
    assert update_store.main(args) == 1
    assert (store / "olymp-athena" / "umbrel-app.yml").read_text() == MANIFEST


def test_fails_without_athena_image(store: Path):
    (store / "olymp-athena" / "docker-compose.yml").write_text("services: {}\n")
    assert update_store.main(["--store", str(store), "--version", "1.2.3", "--digest", NEW]) == 1


def test_fails_without_single_version_line():
    with pytest.raises(ValueError, match="one version line"):
        update_store.update_manifest("id: x\n", "1.0.0")


def test_fails_when_the_store_is_missing(tmp_path: Path):
    args = ["--store", str(tmp_path / "nope"), "--version", "1.2.3", "--digest", NEW]
    assert update_store.main(args) == 1
