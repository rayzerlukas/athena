"""Check that every app setting is documented and listed in `.env.example`.

For each app:
- `.env.example` must load with the app's settings class,
- every setting (`<PREFIX><FIELD>`) must appear in `.env.example` (also as a commented
  line like `# ATHENA_X=`) and, if the app has `docs/<app>/configuration.md`, in that table,
- every `<PREFIX>…` variable named in `.env.example` or the docs must be a setting
  (or one of the known extra variables), so removed settings don't linger.

Run: uv run python scripts/check_settings_docs.py   (exit code 1 on problems)
"""

import importlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class App:
    name: str
    settings: str
    """Import path of the settings class, `module:Class`."""
    extra: frozenset[str] = frozenset()
    """Variables read outside the settings class (without prefix)."""


APPS = [
    App(
        "athena",
        "athena.config:Settings",
        # ENV_FILE: read by BaseAppSettings.load; the rest: Docker Compose only
        frozenset(
            {
                "ENV_FILE",
                "TEST_DATABASE_URL",
                "IMAGE",
                "VERSION",
                "MCP_PUBLISH_PORT",
                "STATUS_PUBLISH_PORT",
            }
        ),
    ),
]


def load_class(path: str) -> type:
    module, name = path.split(":")
    return getattr(importlib.import_module(module), name)


def env_names(settings_cls: type) -> set[str]:
    prefix = settings_cls.model_config.get("env_prefix", "")
    return {f"{prefix}{field}".upper() for field in settings_cls.model_fields}


def env_example_names(text: str, prefix: str) -> set[str]:
    """Variables set in `.env.example`, including commented-out `# NAME=` lines."""
    pattern = re.compile(rf"^\s*#?\s*({re.escape(prefix)}[A-Z0-9_]+)=", re.MULTILINE)
    return set(pattern.findall(text))


def doc_names(text: str, prefix: str) -> set[str]:
    return set(re.findall(rf"`({re.escape(prefix)}[A-Z0-9_]+)`", text))


def check_app(app: App, env_example: Path, docs_dir: Path) -> list[str]:
    settings_cls = load_class(app.settings)
    prefix = settings_cls.model_config.get("env_prefix", "")
    settings = env_names(settings_cls)
    allowed = settings | {prefix + e for e in app.extra}
    problems = []

    try:
        settings_cls(_env_file=env_example)
    except Exception as e:  # pydantic ValidationError and friends
        problems.append(f"{env_example.name} does not load as {app.settings}: {e}")

    in_example = env_example_names(env_example.read_text(), prefix)
    for name in sorted(settings - in_example):
        problems.append(f"{name} missing in {env_example.name}")
    for name in sorted(in_example - allowed):
        problems.append(f"{name} in {env_example.name} is not a setting of {app.name}")

    doc = docs_dir / app.name / "configuration.md"
    if doc.is_file():
        in_doc = doc_names(doc.read_text(), prefix)
        rel = doc.relative_to(docs_dir.parent)
        for name in sorted(settings - in_doc):
            problems.append(f"{name} not documented in {rel}")
        for name in sorted(in_doc - allowed):
            problems.append(f"{name} in {rel} is not a setting of {app.name}")
    return problems


def main() -> int:
    problems = [p for app in APPS for p in check_app(app, ROOT / ".env.example", ROOT / "docs")]
    for p in problems:
        print(p)
    if not problems:
        print(f"settings ok ({', '.join(a.name for a in APPS)})")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
