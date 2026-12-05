"""Run PFERD for all ILIAS courses of the modules (`modules.ilias_refs`).

Files land in `<data_dir>/<module>/...`; athena's indexer picks them up afterwards.
PFERD keeps its own state (cookies, reports) in hidden files inside the data directory.
"""

from collections.abc import Iterable
from configparser import ConfigParser
from dataclasses import dataclass
from pathlib import Path

from PFERD.auth import AUTHENTICATORS
from PFERD.config import Config
from PFERD.pferd import Pferd

from athena.config import Settings
from athena.db.models import Module
from athena.ilias.auth import CredentialsAuthenticator, NoTotpAuthenticator, TotpAuthenticator
from athena.ilias.exercises import DUMP_DIR

CREDENTIALS_TYPE = "athena-credentials"
TOTP_TYPE = "athena-totp"
NO_TOTP_TYPE = "athena-no-totp"
"""Without a TOTP secret: fails cleanly if KIT asks for a code. Without any `tfa_auth`,
PFERD would prompt on the terminal, and with stdin at /dev/null that never returns (the
crawl, and every job behind it, would hang)."""


def crawler_names(key: str, refs: Iterable[int]) -> dict[int, str]:
    """PFERD crawler name per course ref of a module: the key for a single course,
    `<key>.<ref>` for several. Module keys never contain a dot, so names of different
    modules can't collide (`la` with refs 1, 2 vs. a module `la-1`). The names are also
    the folders of the saved pages (`.pferd-pages/<crawler>/`)."""
    refs = list(refs)
    if len(refs) == 1:
        return {refs[0]: key}
    return {ref: f"{key}.{ref}" for ref in refs}


@dataclass(frozen=True)
class CrawlTarget:
    name: str  # see crawler_names
    module_key: str
    ilias_ref: int
    output_dir: Path


def crawl_targets(
    modules: Iterable[Module], data_dir: Path, keys: set[str] | None = None
) -> list[CrawlTarget]:
    """One target per ILIAS course of every module, optionally limited to some module keys.

    A module with one course downloads into `<module>/`; with several, each course gets a
    subfolder named by its ref id (`<module>/<ref>/`), so PFERD's state files don't collide.

    Output directories are absolute: PFERD joins relative paths onto its `working_dir`,
    which would turn `data` into `data/data/...`.
    """
    data_dir = data_dir.resolve()
    targets = []
    for mod in sorted(modules, key=lambda m: m.key):
        if keys is not None and mod.key not in keys:
            continue
        names = crawler_names(mod.key, mod.ilias_refs)
        for ref, name in names.items():
            output_dir = data_dir / mod.key
            if len(names) > 1:
                output_dir = output_dir / str(ref)
            targets.append(
                CrawlTarget(name=name, module_key=mod.key, ilias_ref=ref, output_dir=output_dir)
            )
    return targets


def build_config(settings: Settings, targets: list[CrawlTarget]) -> ConfigParser:
    parser = ConfigParser(interpolation=None)
    parser[parser.default_section] = {
        "working_dir": str(settings.data_dir.resolve()),
        "check_for_updates": "no",
        "share_cookies": "yes",
        "status": "no",  # no progress bars in logs
        "report": "yes",
        "show_not_deleted": "no",
    }
    parser["auth:athena"] = {"type": CREDENTIALS_TYPE}
    has_secret = settings.ilias_totp_secret is not None
    parser["auth:athena-tfa"] = {"type": TOTP_TYPE if has_secret else NO_TOTP_TYPE}
    tfa = {"tfa_auth": "auth:athena-tfa"}  # always: PFERD's fallback prompts on stdin

    for t in targets:
        parser[f"crawl:{t.name}"] = {
            "type": "kit-ilias-web",
            "target": str(t.ilias_ref),
            "auth": "auth:athena",
            **tfa,
            "output_dir": str(t.output_dir),
            "videos": "yes" if settings.crawl_videos else "no",
            "forums": "no",
            "links": "ignore",
            "redownload": "never-smart",
            "on_conflict": "no-delete",  # never prompt, never delete local copies
            "tasks": "1",
            "downloads": "1",
            "task_delay": "1",  # be polite to ILIAS
            # Save crawled pages: athena reads exercise deadlines from them (exercises.py).
            "dump_pages": DUMP_DIR,
        }
    return parser


def register_authenticators(settings: Settings) -> None:
    """Make athena's authenticators known to PFERD (idempotent)."""
    if not settings.ilias_configured:
        raise RuntimeError("ILIAS credentials missing: set ATHENA_ILIAS_USERNAME and _PASSWORD")
    username = settings.ilias_username or ""
    password = settings.ilias_password.get_secret_value() if settings.ilias_password else ""
    secret = settings.ilias_totp_secret

    AUTHENTICATORS[CREDENTIALS_TYPE] = lambda name, _s, _c: CredentialsAuthenticator(
        name, username, password
    )
    if secret is not None:
        AUTHENTICATORS[TOTP_TYPE] = lambda name, _s, _c: TotpAuthenticator(
            name, secret.get_secret_value()
        )
    AUTHENTICATORS[NO_TOTP_TYPE] = lambda name, _s, _c: NoTotpAuthenticator(name)


async def run_pferd(settings: Settings, targets: list[CrawlTarget]) -> bool:
    """Crawl and download. Returns False if any crawler failed."""
    if not targets:
        return True
    register_authenticators(settings)
    for t in targets:
        t.output_dir.mkdir(parents=True, exist_ok=True)
    pferd = Pferd(Config(build_config(settings, targets)), None, None)
    await pferd.run(debug_transforms=False)
    pferd.print_report()
    return not pferd.failed
