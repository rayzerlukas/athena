"""Run PFERD for all modules that have an `ilias_ref`.

Files land in `<data_dir>/<semester>/<module>/...`; athena's indexer picks them
up afterwards. PFERD keeps its own state (cookies, reports) in hidden files
inside the data directory.
"""

from configparser import ConfigParser
from dataclasses import dataclass
from pathlib import Path

from PFERD.auth import AUTHENTICATORS
from PFERD.config import Config
from PFERD.pferd import Pferd

from athena.config import Settings
from athena.ilias.auth import CredentialsAuthenticator, TotpAuthenticator
from athena.semester import Semester

CREDENTIALS_TYPE = "athena-credentials"
TOTP_TYPE = "athena-totp"


@dataclass(frozen=True)
class CrawlTarget:
    name: str  # "<semester>-<module>"
    semester_id: str
    module_id: str
    ilias_ref: int
    output_dir: Path


def crawl_targets(
    semesters: list[Semester], data_dir: Path, modules: set[str] | None = None
) -> list[CrawlTarget]:
    """All modules with an `ilias_ref`, optionally limited to the given module ids.

    Output directories are absolute: PFERD joins relative paths onto its `working_dir`,
    which would turn `data` into `data/data/...`.
    """
    data_dir = data_dir.resolve()
    return [
        CrawlTarget(
            name=f"{sem.id}-{mod.id}",
            semester_id=sem.id,
            module_id=mod.id,
            ilias_ref=mod.ilias_ref,
            output_dir=data_dir / sem.id / mod.id,
        )
        for sem in semesters
        for mod in sem.modules
        if mod.ilias_ref is not None and (modules is None or mod.id in modules)
    ]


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
    tfa = {}
    if settings.ilias_totp_secret is not None:
        parser["auth:athena-tfa"] = {"type": TOTP_TYPE}
        tfa = {"tfa_auth": "auth:athena-tfa"}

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
