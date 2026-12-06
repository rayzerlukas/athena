import importlib.util
from pathlib import Path

import pytest
from pydantic_settings import SettingsConfigDict

from athena.common.config import BaseAppSettings

SCRIPTS = Path(__file__).parents[2] / "scripts"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


links = load("check_links")
settings_docs = load("check_settings_docs")


# --- check_links -------------------------------------------------------------


@pytest.mark.parametrize(
    ("heading", "anchor"),
    [
        ("Sheet rhythm (`sheets`)", "sheet-rhythm-sheets"),
        ("Making it reachable (Tailscale Funnel)", "making-it-reachable-tailscale-funnel"),
        ("Was Claude **nicht** kann", "was-claude-nicht-kann"),
        ("Übungsblätter & Fristen", "übungsblätter--fristen"),
    ],
)
def test_slug_matches_github(heading, anchor):
    assert links.slug(heading) == anchor


def test_broken_links_and_anchors_are_reported(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "b.md").write_text("# Title\n\n## Setup\n\n## Setup\n")
    (tmp_path / "docs" / "a.md").write_text(
        "\n".join(
            [
                "[ok](b.md) [ok](b.md#setup) [ok](b.md#setup-1) [ok](#local) [ok](../docs)",
                "[web](https://example.com/x.md#nope) [mail](mailto:x@example.com)",
                "[missing](c.md) [bad anchor](b.md#install) [self](#nope)",
                "`[in code](gone.md)`",
                "```",
                "[in a block](gone.md)",
                "```",
                "## Local",
            ]
        )
    )
    problems = links.check_file(tmp_path / "docs" / "a.md", tmp_path)
    assert problems == [
        "docs/a.md:3: c.md does not exist",
        "docs/a.md:3: no heading for #install in docs/b.md",
        "docs/a.md:3: no heading for #nope in docs/a.md",
    ]


def test_repository_links_are_ok():
    root = links.ROOT
    problems = [p for f in links.markdown_files(root) for p in links.check_file(f, root)]
    assert problems == []


# --- check_settings_docs -----------------------------------------------------


class FakeSettings(BaseAppSettings):
    model_config = SettingsConfigDict(env_prefix="FAKE_")
    port: int = 1
    token: str | None = None


def test_settings_missing_and_stale_names(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_docs, "load_class", lambda _: FakeSettings)
    env = tmp_path / ".env.example"
    env.write_text("FAKE_PORT=2\n# FAKE_TOKEN=\nFAKE_LOG_LEVEL=INFO\nFAKE_OLD=1\n")
    (tmp_path / "docs").mkdir()
    doc = tmp_path / "docs" / "reference.md"
    doc.write_text(
        "| `FAKE_PORT` | | |\n| `FAKE_LOG_JSON` | | |\n| `FAKE_LOG_LEVEL` | | |\n"
        "| `FAKE_ENV_FILE` | | |\n| `FAKE_GONE` | | |\n"
    )
    app = settings_docs.App("fake", "x:y", frozenset({"ENV_FILE"}))
    assert settings_docs.check_app(app, env, doc) == [
        "FAKE_HEALTHCHECK_URL missing in .env.example",
        "FAKE_LOG_JSON missing in .env.example",
        "FAKE_OLD in .env.example is not a setting of fake",
        "FAKE_HEALTHCHECK_URL not documented in docs/reference.md",
        "FAKE_TOKEN not documented in docs/reference.md",
        "FAKE_GONE in docs/reference.md is not a setting of fake",
    ]


def test_env_example_must_load(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_docs, "load_class", lambda _: FakeSettings)
    env = tmp_path / ".env.example"
    env.write_text(
        "FAKE_PORT=abc\nFAKE_TOKEN=\nFAKE_LOG_LEVEL=\nFAKE_LOG_JSON=\nFAKE_HEALTHCHECK_URL=\n"
    )
    app = settings_docs.App("fake", "x:y")
    problem, missing = settings_docs.check_app(app, env, tmp_path / "docs.md")
    assert problem.startswith(".env.example does not load as x:y")
    assert missing == "docs.md does not exist"


def test_repository_settings_are_documented():
    problems = [
        p
        for app in settings_docs.APPS
        for p in settings_docs.check_app(
            app, settings_docs.ROOT / ".env.example", settings_docs.REFERENCE
        )
    ]
    assert problems == []
