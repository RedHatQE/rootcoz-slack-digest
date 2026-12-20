# rootcoz-slack-digest

Slack (and optional email) digest of [rootcoz](https://github.com/myk-org/rootcoz)
failures and review progress for CNV QE teams.

**Data source:** rootcoz HTTP API (`GET /api/dashboard/filtered` with Bearer
auth). `RootcozClient` manages `test_result` automatically: digest and
celebration queries send `test_result=has_failures` server-side and retain
client-side `failure_count > 0` filtering as defense-in-depth for older
rootcoz servers, excluding passing (`SUCCESS`) jobs from digest tables and
celebration counts. Jenkins miss-check presence inventory omits both
`review_status` and `test_result` and retains `failure_count == 0` builds so
recorded passing builds are not flagged as misses. This tool does **not** use
or link to HTML coverage/rootcause summary pages. Jenkins and rootcoz result
URLs usually come from the API response.

**Optional Slack miss-check:** when `[jenkins.miss_check] enabled = true`, failed
builds from a Jenkins view are reconciled before post (per-team via
`JOB_METADATA.team` → `[jenkins.team_map]`). Missing builds whose Jenkins console
tail shows a Jenkins/agent/remoting exception are labeled
`missing (Jenkins exception)` in Slack. If rootcoz is down, Slack falls back to
Jenkins-only rows. Credentials: `JENKINS_USER` / `JENKINS_TOKEN` (Secret);
`JENKINS_URL` / `JENKINS_VERIFY_SSL` in ConfigMap. Examples use `REPLACE_*` only.

On a configurable schedule (or on demand via CLI), it queries rootcoz for a date
window (default: last complete Sun–Sat UTC; `[schedule].week_start` can be
`monday`), formats a configurable table (defaults: job, bundle, reviewed,
rootcoz links), and posts to Slack and/or email.
Teams are CC'd via **Slack usergroups** they manage themselves.

## Quick start

```bash
git clone git@github.com:REPLACE_ORG/rootcoz-slack-digest.git
cd rootcoz-slack-digest
uv sync --group dev
cp config/config.example.toml config/config.toml
# set ROOTCOZ_URL, ROOTCOZ_API_KEY, SLACK_BOT_TOKEN, TARGETS
uv run rootcoz-slack-digest run --config config/config.toml --dry-run
```

## CLI

| Command | Description |
|---------|-------------|
| `rootcoz-slack-digest run` | Query API + post (or `--dry-run`) |
| `rootcoz-slack-digest render` | Alias for dry-run payload to stdout |

`--config` selects the TOML file. `--from`, `--to`, `--dry-run`, and
`--verbose` are **CLI-only** (not TOML keys).

`--dry-run` / `render` print one Block Kit payload per `TARGETS` entry
(with a target header), or `(no matching targets to render)` if none match.

## Configuration highlights

TOML sections: `schedule`, `digest`, `message`, `slack`, `rootcoz`, `email`, `jenkins`.

```toml
[schedule]
# Sync marker only — OpenShift CronJob spec.schedule is what triggers runs.
# Default week window is last complete Sun–Sat UTC; set week_start = "monday" for Mon–Sun.
cron = "0 13 * * 0"

[digest]
columns = ["job_name", "bundle", "reviewed", "rootcoz"]
# Also: exclude_labels, exclude_job_patterns, exclude_versions, include_tags,
# sort_by, max_rows, tiers (default: ["gating"])

[message]
format = "blocks"           # blocks | mrkdwn | plain
header_template = "*rootcoz digest* — {week_label}{excluded_versions}{mention_suffix}"
# Also: celebration_*_template, email_subject_template, totals/row/omitted templates

[rootcoz]
# field_map, tier_labels (incl. default_tier), bundle_pattern, endpoint/params

[email]
enabled = false
```

See `config/config.example.toml` for all keys (columns, message templates, tiers,
`exclude_labels`, `exclude_job_patterns`, `exclude_versions`, `include_tags`,
celebration templates, `email_subject_template`, `bundle_pattern`, `default_tier`,
and more).
Team routing is via `TARGETS`, not `[digest]` config.

## Mentions (no people lists in git)

```text
# Team routing via TARGETS env / ConfigMap (JSON):
#   [{"team": "virt-node",
#     "slack": {"channel": "C...", "usergroup": "virt-node-qe"},
#     "email": {"recipients": ["team@example.com"], "cc": []}}]
```

Each entry posts a team-filtered digest — rows are matched by `row.team == target.team`,
including only rootcoz jobs with failed tests (client-managed `test_result=has_failures`
server-side plus client-side `failure_count > 0` filtering as defense-in-depth; passing
`SUCCESS` jobs recorded in rootcoz are excluded from digest tables and celebration counts).
When a team has zero unreviewed failures, a **celebration** message is posted instead:
- **Zero failures this week** — no failed rootcoz jobs (`failure_count > 0`) for that team
- **All failures reviewed** — failed rootcoz jobs existed and all were reviewed;
  `celebration_reviewed_template` summarizes totals via `{total_jobs}` and
  `{total_failures}` (no per-job links)
Celebration templates (`celebration_no_failures_template`,
`celebration_reviewed_template`) are configurable under `[message]`.
Team strings must exactly match rootcoz job metadata.
If jobs exist but no team matches any `TARGETS` entry, the run fails with an error (likely a team name mismatch in config).
Dry-run prints `(no matching targets to render)` when nothing matches.
Multi-target Slack routing requires `slack.mode = "bot"`; webhook mode supports at most one `TARGETS` entry with Slack.
Slack posting is isolated per team: if one channel fails, the error is logged
and remaining teams still receive their digest (the run then exits non-zero).
Duplicate-post protection is two-layered:
- **Layer 1 (PVC state file):** optional `digest.state_file` /
  `DIGEST_STATE_FILE` (mounted at `/state/sent.json` via `deploy/pvc.yaml`)
  atomically records each delivered `(week, team, target)` for **both Slack
  (all formats) and email**. A corrupt state file fails closed (the run errors)
  rather than silently double-posting.
- **Layer 2 (Slack `block_id` + `conversations.history`):** in bot mode with
  `message.format = "blocks"`, the digest's first block is tagged with a
  deterministic `block_id` per `(week, team)` (a separate `rootcoz-outage`
  prefix is used for both-down notices, so they never block a recovery re-run
  of the real digest) and `conversations.history` is scanned since
  `window.date_to` (00:00 UTC) up to 50 pages (~10,000 messages). If the
  50-page cap is reached without finding the digest, the check **fails closed**
  (raises an error rather than blindly double-posting); `missing_scope` /
  `not_in_channel` (bot lacks `channels:history`/`groups:history`) only logs a
  warning. `mrkdwn`/`plain` payloads and webhook mode have no `block_id` dedup.

Requires Slack bot scopes: `chat:write`, `usergroups:read`,
`channels:history`, `groups:history` (history scopes power duplicate-post
detection in public/private channels).

## Deploy (OpenShift)

Manifests under `deploy/` target namespace `REPLACE_NAMESPACE`.
The CronJob installs the package from the **public** GitHub repo via
`git+https` (no `GITHUB_TOKEN` required). `deploy/pvc.yaml` provisions the
`rootcoz-slack-digest-state` PVC (100Mi), mounted at `/state` with
`DIGEST_STATE_FILE=/state/sent.json` for duplicate-post protection.
`deploy/cronjob.yaml` runs on UTC (`0 13 * * 0`) with `restartPolicy: Never`
and `backoffLimit: 1`, so a replacement pod after a crash/eviction
automatically skips already-delivered teams (via the PVC state file + Slack
dedup) and sends only the missing gaps, without duplicates.

| Source | Keys |
|--------|------|
| **ConfigMap** | `ROOTCOZ_URL`, `ROOTCOZ_VERIFY_SSL`, `TARGETS` (JSON array, **mandatory** for posting); optional `JENKINS_URL`, `JENKINS_VERIFY_SSL` |
| **Secret** | `ROOTCOZ_API_KEY`, `SLACK_BOT_TOKEN`; optional `JENKINS_USER`, `JENKINS_TOKEN` |

`TARGETS` format:

```json
[
  {
    "team": "virt-node",
    "slack": {"channel": "C...", "usergroup": "virt-node-qe"},
    "email": {"recipients": ["team@example.com"]}
  }
]
```

1. Create Secret `rootcoz-slack-digest-credentials`
2. Apply ConfigMap + PVC + CronJob — set CronJob `spec.schedule` to match
   `[schedule].cron` in the ConfigMap (the TOML value is a sync marker only;
   the CronJob schedule is what actually triggers runs)
3. Manual test: `oc create job --from=cronjob/rootcoz-slack-digest manual-$(date +%s) -n REPLACE_NAMESPACE`

### Staging

Staging uses the same `deploy/*.yaml.example` templates with a test Slack channel
in `TARGETS` (`suspend: true` — trigger manually). Do not commit live staging
manifests; keep filled copies local or in cluster only. Reuse the production
Secret for credentials; apply ConfigMap + CronJob separately from prod.

```bash
# Fill examples locally (not committed), then:
# configmap.yaml is your filled local copy of deploy/configmap.yaml.example
oc apply -f deploy/configmap.yaml -f deploy/pvc.yaml -f deploy/cronjob.yaml -n REPLACE_NAMESPACE
oc create job --from=cronjob/rootcoz-slack-digest staging-$(date +%s) -n REPLACE_NAMESPACE
```

## Development

Run the full check suite (lint + unit tests + E2E) with `tox`, or invoke
individual environments (matching `tox.ini` and `.github/workflows/ci.yml`):

```bash
tox                            # lint + unit tests + E2E
tox -e lint                    # lint only
tox -e tests                   # unit tests only (-m "not e2e")
tox -e e2e                     # end-to-end tests only (-m e2e --no-cov)
uv run ruff check src tests
uv run ruff format src tests
uv run pytest                  # unit + E2E
uv run pytest -m "not e2e"     # unit tests only
uv run pytest -m e2e --no-cov  # E2E only (no subprocess coverage)
pre-commit run --all-files
```

### End-to-end tests

The end-to-end suite in `tests/e2e/` (marked `@pytest.mark.e2e`) executes the
real CLI (`python -m rootcoz_slack_digest run` and `render`) as a subprocess
against local `127.0.0.1` fake Rootcoz, Jenkins, Slack, and SMTP servers. It
needs no credentials and makes no external network calls. Because the CLI runs
out-of-process, pass `--no-cov` when invoking pytest directly so `pyproject.toml`
coverage options do not report misleading 0% subprocess coverage.

Running `tox -e e2e` (or `uv run pytest -m e2e --no-cov`) is **required on every
code change** and runs in CI (`tox -e e2e`, alongside unit tests via
`tox -e tests`) on every PR and push to `main`. New features or behavior changes
must add or extend E2E coverage in `tests/e2e/`.

See [docs/design.md](docs/design.md) and [AGENTS.md](AGENTS.md).
