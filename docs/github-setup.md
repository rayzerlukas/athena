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
- [ ] **Image cleanup may delete**: for each package `olymp-athena` and `olymp-apollo`
      (*Profile → Packages → package → Package settings → Manage Actions access*): add
      repository `olymp` with role **Admin**. Then run *Actions → Cleanup images* once by
      hand (dry run) and check the list.
- [ ] **Dependabot alerts** on (*Settings → Code security*).
- [ ] **Local**: `uv run pre-commit install` once per clone.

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

## For hephaistos (later)

See [hephaistos/README.md](../hephaistos/README.md); needed only when its phases start.

- [ ] *Allow auto-merge* (*Settings → General*), so Talos can enable it.
- [ ] GitHub App for the orchestrator (minimal permissions, never `workflows`), installed
      only on the repositories it works on.
- [ ] Repository secrets / server env: Claude token from `claude setup-token`, Telegram
      bot token and chat id.
