"""Tests of the test setup itself: the test database URL must not get lost silently."""

from pathlib import Path

from conftest import resolve_test_database_url

URL = "postgresql+asyncpg://athena:athena@localhost:5432/athena_test"


def test_url_from_environment_wins(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("ATHENA_TEST_DATABASE_URL=postgresql+asyncpg://other/db\n")
    assert resolve_test_database_url({"ATHENA_TEST_DATABASE_URL": URL}, env_file) == URL


def test_url_from_env_file(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"ATHENA_LOG_LEVEL=INFO\nATHENA_TEST_DATABASE_URL={URL}\n")
    assert resolve_test_database_url({}, env_file) == URL


def test_url_missing_or_empty(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    assert resolve_test_database_url({}, env_file) is None
    env_file.write_text("ATHENA_TEST_DATABASE_URL=\n")
    assert resolve_test_database_url({"ATHENA_TEST_DATABASE_URL": ""}, env_file) is None
