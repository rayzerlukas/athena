# GitHub settings

The settings the repository needs that can't live in it and are set in the GitHub UI.
Rulesets and protected branches for private repositories need **GitHub Pro** (free with
the GitHub Student Developer Pack).

## Repository

The repository needs:

- **Pull request settings** (*Settings → General → Pull Requests*): only *squash
  merging* allowed (default message: PR title), *Always suggest updating pull request
  branches* and *Automatically delete head branches* on.
- **Actions permissions** (*Settings → Actions → General → Workflow permissions*):
  *Read repository contents and packages permissions* (workflows request more
  themselves where needed).
- **Dependabot alerts** on (*Settings → Code security*).
- **Secret scanning + push protection** (*Settings → Code security*), where the plan
  offers it for private repositories.
- **Store token** for the Release workflow's `store` job
  ([development.md](development.md#versioning-and-releases)): a fine-grained personal
  access token with access to **only** `rayzerlukas/olymp`, permissions *Contents:
  write* and *Pull requests: write*, saved as the Actions secret `OLYMP_STORE_TOKEN`
  (*Settings → Secrets and variables → Actions*). Without it the job prints the store
  change instead of opening a PR.

## Ruleset for `main`

`main` needs an active branch ruleset (*Settings → Rules → Rulesets*) with:

- name `main`, enforcement *Active*, target *Default branch*, no bypass list
- restrict deletions
- block force pushes
- require linear history
- require a pull request before merging, **0** required approvals (single maintainer)
- require status checks to pass, *require branches to be up to date*, checks:
  - `lint-test` (CI)
  - `e2e` (E2E)
  - `image / build` (athena image)
  - any new required check added to [quality.md](quality.md)

To verify: open a test PR with a failing test; *Merge* must be blocked.

## Package `athena`

The package needs (*Profile → Packages → athena → Package settings*):

- **Public visibility** (*Danger Zone → Change visibility*)
  ([decisions.md](decisions.md#public-images-private-repository)). Check that it works
  without a login: `docker logout ghcr.io; docker pull ghcr.io/rayzerlukas/athena:main`.
- **Admin access for this repository** (*Manage Actions access*), so
  `cleanup-images.yml` can delete old versions. Run *Actions → Cleanup images* once by
  hand (dry run by default) and check the list.

## Local

- `uv run pre-commit install` once per clone.
