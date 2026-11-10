import datetime as dt
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "cleanup_images", Path(__file__).parents[2] / "scripts" / "cleanup_images.py"
)
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)
Version = cleanup.Version

NOW = dt.datetime(2026, 11, 10, tzinfo=dt.UTC)


def v(id: int, days_old: int, *tags: str):
    return Version(id=id, created_at=NOW - dt.timedelta(days=days_old), tags=tags)


def test_keeps_releases_main_untagged_recent_and_young():
    versions = [
        v(1, 30, "sha-aaa", "0.1.0", "0.1", "latest"),  # release
        v(2, 29, "sha-bbb", "main"),  # current main
        v(3, 28),  # untagged (may belong to an index)
        *[v(10 + i, 20 + i, f"sha-{i}") for i in range(5)],  # old sha-only
        v(20, 2, "sha-new1"),  # young
        v(21, 1, "sha-new2"),
    ]
    doomed = cleanup.select_deletions(versions, keep=3, min_age_days=7, now=NOW)
    # sha-only, newest first: 20, 21 (young), 10, 11, 12, 13, 14 -> keep 21, 20, 10
    assert [d.id for d in doomed] == [11, 12, 13, 14]


def test_min_age_protects_even_beyond_keep():
    versions = [v(i, 1, f"sha-{i}") for i in range(20)]
    assert cleanup.select_deletions(versions, keep=2, min_age_days=7, now=NOW) == []


def test_parse_github_response():
    raw = {
        "id": 7,
        "created_at": "2026-11-01T10:00:00Z",
        "metadata": {"container": {"tags": ["sha-x", "main"]}},
    }
    parsed = cleanup._parse(raw)
    assert parsed.tags == ("sha-x", "main") and not parsed.only_sha_tags
    assert cleanup._parse({**raw, "metadata": {"container": {"tags": []}}}).only_sha_tags is False
