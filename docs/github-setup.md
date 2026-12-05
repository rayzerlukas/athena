# GitHub setup checklist

Settings that can't live in the repo and have to be clicked in GitHub. Tick them off in
this file (via a PR) when done. Several need **GitHub Pro** (free with the GitHub Student
Developer Pack), because rulesets and protected branches are not available for private
repositories on the free plan.

## Now (no Pro needed)

- [ ] **Delete old branches** that are already merged (*Repo → Branches*): e.g.
      `claude/festive-faraday-8ocy2g`, `test` (after moving the test report's findings into
      issues).
- [ ] **Pull request settings** (*Settings → General → Pull Requests*): allow only
      *squash merging* (default message: PR title), enable *Always suggest updating
      pull request branches*, enable *Automatically delete head branches*.
- [ ] **Actions permissions** (*Settings → Actions → General → Workflow permissions*):
      *Read repository contents and packages permissions* (workflows request more
      themselves where needed).
- [ ] **Image cleanup may delete**: for the package `athena`
      (*Profile → Packages → package → Package settings → Manage Actions access*): add
      repository `athena` with role **Admin**. Then run *Actions → Cleanup images* once by
      hand (dry run) and check the list.
- [ ] **Public image**: package `athena` (*Profile → Packages → package → Package
      settings → Danger Zone → Change visibility*): **Public**
      ([decisions.md](decisions.md#public-images-private-repository)). Check that it works
      without a login: `docker logout ghcr.io; docker pull ghcr.io/rayzerlukas/athena:main`.
- [ ] **Dependabot alerts** on (*Settings → Code security*).
- [ ] **Local**: `uv run pre-commit install` once per clone.

- [ ] **Store token** for the Release workflow's `store` job
      ([development.md](development.md#versioning-and-releases)): a fine-grained personal
      access token with access to **only** `rayzerlukas/olymp`, permissions *Contents:
      write* and *Pull requests: write*. Save it as the Actions secret `OLYMP_STORE_TOKEN`
      in this repository (*Settings → Secrets and variables → Actions*). Until then the job
      prints the store change instead of opening a PR.

## When GitHub Pro is active

- [ ] **Ruleset for `main`** (*Settings → Rules → Rulesets → New branch ruleset*):
  - name `main`, enforcement *Active*, target *Default branch*, no bypass list
  - ✅ Restrict deletions
  - ✅ Block force pushes
  - ✅ Require linear history
  - ✅ Require a pull request before merging, **0** required approvals (single maintainer)
  - ✅ Require status checks to pass, *require branches to be up to date*, checks:
    - `lint-test` (CI)
    - `e2e` (E2E)
    - add new required checks here as they are introduced in `docs/quality.md`
- [ ] **Secret scanning + push protection** (*Settings → Code security*), if offered for
      private repositories on your plan.
- [ ] **Check**: open a test PR with a failing test; *Merge* must be blocked.
