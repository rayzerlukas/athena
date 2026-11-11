"""App version, injected at image build time.

Releases are tagged in git (e.g. `athena-v1.2.0`). The release
workflow passes the version to `docker build` as `APP_VERSION`; local runs
report `dev`.
"""

import os


def app_version() -> str:
    return os.environ.get("APP_VERSION", "dev")
