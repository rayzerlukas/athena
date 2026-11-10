"""Run PFERD for all ILIAS courses of the modules (`ilias_ref`).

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
from athena.ilias.exercises import DUMP_DIR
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
    """One target per ILIAS course of every module, optionally limited to some module ids.

    A module with one course downloads into `<semester>/<module>/`; with several, each
    course gets a subfolder (`<semester>/<module>/<folder or ref id>/`), so PFERD's state
    files don't collide.

    Output directories are absolute: PFERD joins relative paths onto its `working_dir`,
    which would turn `data` into `data/data/...`.
    """
    data_dir = data_dir.resolve()
    targets = []
    for sem in semesters:
        for mod in sem.modules:
            if modules is not None and mod.id not in modules:
                continue
            courses = mod.ilias_courses
            for course in courses:
                name, output_dir = f"{sem.id}-{mod.id}", data_dir / sem.id / mod.id
                if len(courses) > 1:
                    name, output_dir = (
                        f"{name}-{course.folder_name}",
                        output_dir / course.folder_name,
                    )
                targets.append(
                    CrawlTarget(
                        name=name,
                        semester_id=sem.id,
                        module_id=mod.id,
                        ilias_ref=course.ref,
                        output_dir=output_dir,
                    )
                )
    return targets


def stray_paths(semesters: list[Semester], data_dir: Path) -> list[str]:
    """Files and folders directly in a multi-course module folder that belong to no course.

    They are left over from before the module listed several ILIAS courses (downloads then
    went into the module folder itself) and are indexed in addition to the new copies.
    """
    stray = []
    for sem in semesters:
        for mod in sem.modules:
            courses = mod.ilias_courses
            mod_dir = data_dir / sem.id / mod.id
            if len(courses) < 2 or not mod_dir.is_dir():
                continue
            expected = {c.folder_name for c in courses}
            stray += sorted(
                f"{sem.id}/{mod.id}/{p.name}"
                for p in mod_dir.iterdir()
                if not p.name.startswith(".") and p.name not in expected
            )
    return stray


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
