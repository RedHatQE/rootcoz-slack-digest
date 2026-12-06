# AGENTS.md — rootcoz-slack-digest

REPLACE_ORG tool for weekly Slack (and optional email) digests of rootcoz
failures/reviews for CNV QE.

## Commands

```bash
uv sync --group dev
uv run ruff check src tests
uv run ruff format --check src tests
uv run pytest                                  # unit + E2E
uv run pytest -m "not e2e"                     # unit only
uv run pytest -m e2e --no-cov                  # E2E only — required on every code change
tox                                            # run all: lint + unit tests + E2E
tox -e lint                                    # lint only
tox -e tests                                   # unit only (-m "not e2e")
tox -e e2e                                     # E2E only (-m e2e --no-cov)
uv run rootcoz-slack-digest run --config config/config.toml --dry-run
```

## What this is

Always query the **rootcoz API** (`GET /api/dashboard/filtered` with Bearer
auth) before posting when available. Never depend on HTML summary URLs.
Optional Jenkins miss-check / rootcoz-down fallback for Slack (`[jenkins]`).
Default week window is the last complete Sun–Sat (UTC).

## Layout

- `src/rootcoz_slack_digest/` — application code
- `tests/` — pytest (mirrors modules)
- `tests/e2e/` — CLI subprocess E2E against local stdlib fake servers
- `config/` — example TOML (real `config.toml` gitignored)
- `deploy/` — OpenShift CronJob / ConfigMap / Secret templates
- `docs/design.md` — product boundaries

## Conventions

- Python ≥ 3.14, managed with `uv`
- Ruff lint + format; pre-commit required
- Builtin types only (`list`, `dict` — not `List`/`Dict`)
- Frozen Pydantic models for config and rows
- No mocks/stubs in `src/` — doubles stay in `tests/`
- Secrets via env / K8s Secret only — never commit tokens or real internal hosts
- Team routing via `TARGETS` JSON env (team → optional slack/email); do not hardcode people
- Jenkins display teams → TARGETS slugs via `[jenkins.team_map]` (REPLACE_* in examples)
- Rootcoz field paths and display tiers are configurable (`[rootcoz.field_map]`,
  `[rootcoz.tier_labels]`, `bundle_pattern`, `default_tier`)
- End-to-end tests are mandatory: every code change must run `tox -e e2e` (or
  `uv run pytest -m e2e --no-cov`) and pass before it is considered done
- Every new feature or behavior change must add or extend a test under
  `tests/e2e/` (marked `@pytest.mark.e2e`) covering the real CLI path

## Definition of Done

- `tox` (`lint`, `tests`, `e2e`) exits `0`
- `uv run mypy src tests` exits `0`
- `pre-commit run --all-files` exits `0`
- Any new feature or behavior change adds or extends a `@pytest.mark.e2e` test
  in `tests/e2e/`

## Escalation

Stop and ask the user before proceeding when:

- Product behavior, filtering rules, or message formatting requirements are ambiguous
- Changes affect production OpenShift ConfigMaps, Secrets, or CronJobs (never
  trigger prod CronJobs or post to prod Slack channels for testing)
- Required credentials, environment variables, or cluster access are missing

## Deploy notes

- Namespace: `REPLACE_NAMESPACE`
- Do not edit rootcoz or coverage-reports HTML CronJobs from this repo
