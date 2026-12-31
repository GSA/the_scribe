# Working agreements (`the_scribe`)

- Read `docs/design/architecture.md` for the modules you touch. Keep documentation concise and aligned with shipped
  behavior.
- Document a new connector or command in a new file under `docs/` named for it, with one link line in its sorted
  position in `README.md` or `docs/design/architecture.md`. In those shared docs change only the lines the change
  makes wrong, so parallel workspaces merge cleanly.
- Centralize names, schema identifiers, environment variables and paths in `src/scribe/constants.py` and
  `src/scribe/config.py`.
- Write side only. Every mutation goes through `scribe.gate.run_gate`: dry-run by default, `--apply` explicit,
  scope checked by `Policy` before any network call, each applied mutation audited in the `scribe.action/v1` ledger.
- Never reuse `the_collector` read-only credentials. Write credentials live in their own `0600` files.
- Enforce `0700` directories and `0600` files for config, credentials and the ledger; refuse symlinks.
- Evolve `scribe.profiles/v1`, `scribe.plan/v1` and `scribe.action/v1` additively only.
- Keep this public GSA repository free of real organization data: no customer data, internal project names, real
  Jira keys or URLs, real hostnames or domains, CUI, credentials, or machine-specific paths. Use synthetic fixtures
  (`example.org`, `DEMO-1`).
- Validate only what you changed: run the affected test modules plus `ruff check src tests` and
  `ruff format --check src tests`; run the full suite at most once before opening a PR.
- Track tasks with `kata` (`.kata.toml` binds `the_scribe`). Search before creating, claim before editing, deliver on
  feature branches through pull requests (never commit or push to `main`), run `roborev review --branch --wait
  --min-severity medium` at most once per delivery, and leave Kata tasks open with `work.pr_url` and `needs-review`
  until the pull request merges.
