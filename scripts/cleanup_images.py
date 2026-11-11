"""Delete old container image versions from GHCR, keep everything that matters.

Kept:
- every version with a tag other than `sha-*` (`main`, `latest`, `X.Y.Z`, `X.Y`),
- untagged versions (they can be parts of a multi-platform image or attestations),
- the newest `--keep` versions that only have `sha-*` tags,
- anything younger than `--min-age-days`.
Deleted: older versions whose tags are all `sha-*` (one per merged commit).

Usage (GITHUB_TOKEN with packages:write; the package must grant the repo admin access):
    uv run python scripts/cleanup_images.py --owner rayzerlukas            # dry run
    uv run python scripts/cleanup_images.py --owner rayzerlukas --delete
"""

import argparse
import datetime as dt
import os
import sys
from dataclasses import dataclass
from typing import Any

import httpx

API = "https://api.github.com"
DEFAULT_PACKAGES = ["olymp-athena", "olymp-apollo"]


@dataclass(frozen=True)
class Version:
    id: int
    created_at: dt.datetime
    tags: tuple[str, ...]

    @property
    def only_sha_tags(self) -> bool:
        return bool(self.tags) and all(t.startswith("sha-") for t in self.tags)


def select_deletions(
    versions: list[Version], keep: int, min_age_days: int, now: dt.datetime
) -> list[Version]:
    """Versions that may be deleted (pure function, see module docstring)."""
    candidates = sorted(
        (v for v in versions if v.only_sha_tags), key=lambda v: v.created_at, reverse=True
    )
    cutoff = now - dt.timedelta(days=min_age_days)
    return [v for v in candidates[keep:] if v.created_at < cutoff]


def _parse(raw: dict[str, Any]) -> Version:
    tags = raw.get("metadata", {}).get("container", {}).get("tags", [])
    created = dt.datetime.fromisoformat(raw["created_at"].replace("Z", "+00:00"))
    return Version(id=raw["id"], created_at=created, tags=tuple(tags))


def _base(client: httpx.Client, owner: str) -> str:
    kind = client.get(f"{API}/users/{owner}").raise_for_status().json()["type"]
    return f"{API}/orgs/{owner}" if kind == "Organization" else f"{API}/users/{owner}"


def list_versions(client: httpx.Client, base: str, package: str) -> list[Version]:
    versions, page = [], 1
    while True:
        response = client.get(
            f"{base}/packages/container/{package}/versions",
            params={"per_page": 100, "page": page},
        )
        if response.status_code == 404:
            return []  # package doesn't exist (yet)
        batch = response.raise_for_status().json()
        versions += [_parse(v) for v in batch]
        if len(batch) < 100:
            return versions
        page += 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--owner", required=True)
    parser.add_argument("--package", action="append", dest="packages")
    parser.add_argument("--keep", type=int, default=10)
    parser.add_argument("--min-age-days", type=int, default=7)
    parser.add_argument("--delete", action="store_true", help="really delete (default: dry run)")
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("GITHUB_TOKEN is not set", file=sys.stderr)
        return 2
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    now = dt.datetime.now(dt.UTC)
    with httpx.Client(headers=headers, timeout=30) as client:
        base = _base(client, args.owner)
        for package in args.packages or DEFAULT_PACKAGES:
            versions = list_versions(client, base, package)
            doomed = select_deletions(versions, args.keep, args.min_age_days, now)
            print(f"{package}: {len(versions)} versions, {len(doomed)} to delete")
            for v in doomed:
                print(f"  {'delete' if args.delete else 'would delete'} {v.id} {', '.join(v.tags)}")
                if args.delete:
                    url = f"{base}/packages/container/{package}/versions/{v.id}"
                    response = client.delete(url)
                    if response.status_code == 403:
                        print(
                            "  403: give this repository admin access in the package settings "
                            "(Package settings -> Manage Actions access)",
                            file=sys.stderr,
                        )
                        return 1
                    response.raise_for_status()
    return 0


if __name__ == "__main__":
    sys.exit(main())
