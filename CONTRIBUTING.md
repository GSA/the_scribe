# Contributing to The Scribe

Read [AGENTS.md](AGENTS.md) and [`docs/design/architecture.md`](docs/design/architecture.md) first.

## Core invariants

- **Dry-run by default**: nothing changes upstream without an explicit `--apply`.
- **Fail-closed scope**: targets outside the profile allowlists are refused before any network call.
- **Audited mutations**: each applied change appends a `scribe.action/v1` record; no bodies or secrets.
- **Public-repository hygiene**: synthetic fixtures only; no real names, keys, URLs, addresses or credentials.

Deliver on feature branches through pull requests against `main`; never push directly to `main`.

## Before opening a PR

Python 3.14+:

```bash
python3 -m pip install -e .
ruff check src tests
ruff format --check src tests
python3 -X dev -W error::ResourceWarning -m unittest discover -s tests -p 'test_*.py' -v
```

AI-assisted work meets the same standard. End the PR description with `Model used:` and the model name, and add a
`Co-authored-by:` trailer for the tool to each commit it wrote.

## Public domain (CC0 1.0)

Contributions are released under the [CC0 1.0 dedication](LICENSE.md) and the
[GSA Code of Conduct](https://github.com/GSA/open-source-policy/blob/master/CODE_OF_CONDUCT.md).
