# Design: rootcoz weekly Slack digest

## Goal

On a configurable Cron schedule, query the **rootcoz API** for the last complete
Sun–Sat week (default; optional Mon–Sun via `week_start`) and post a Slack message
(job, bundle, reviewed, links by default).
Optional HTML email delivery uses the same API rows.

## Boundaries

| In scope | Out of scope |
|----------|--------------|
| Slack / email digest from rootcoz API | HTML reports (`rootcause-summary` / coverage) |
| Configurable columns / message templates | Changing rootcoz analysis/review |
| Team usergroup mentions + email recipients | Maintaining individual people lists in git |

## Data path (mandatory)

```text
Bearer auth → GET /api/dashboard/filtered → format message → Slack and/or email
```

No HTML summary URLs. When a team has zero unreviewed failures, a celebration
message is posted instead of a digest table — either "Zero failures this week"
or "All failures reviewed", a totals-only summary via `{total_jobs}` and
`{total_failures}` (no per-job links or lists). Templates live under `[message]`.

### Optional Jenkins miss-check (Slack)

When `[jenkins.miss_check] enabled = true`, before Slack post the digest may:

1. List non-success builds from a Jenkins view (`FAILURE`/`UNSTABLE` by default;
   never `SUCCESS`)
2. Keep only gating jobs: name contains `require_name_substring` (default `gating`)
   and `JOB_METADATA.labels` includes `require_labels` (default `gate`) — drops
   non-gating view members such as `test-ssp-cnv-4.18`
3. Read `JOB_METADATA.team` (mapped via `[jenkins.team_map]` to `TARGETS`
   slugs), `JOB_METADATA.version` (used by `digest.exclude_versions`; builds
   with missing/empty `JOB_METADATA.version` are kept), and bundle from
   `DATA_BUNDLE_VERSION`
4. Diff against the unfiltered rootcoz presence inventory (queried without
   `review_status` or `test_result` and retaining `failure_count == 0`, so
   recorded builds are not flagged as false-positive misses); merge misses into
   the **same** Slack digest table with
   rootcoz=`missing` (Job / Bundle / reviewed / rootcoz). For displayed miss
   rows, the digest inspects the Jenkins build console tail (same-origin,
   bounded) and renders `missing (Jenkins exception)` in the `rootcoz` column
   when the build terminated due to a Jenkins/agent/remoting/JVM exception
   (e.g. `AgentOfflineException`, `FlowInterruptedException`, remoting
   `IOException`, `OutOfMemoryError`). Jenkins miss rows (before
   `max_miss_rows` capping) and fallback rows apply
   `digest.exclude_job_patterns` and `digest.exclude_versions` (excluded builds
   do not emit unmapped-team warnings) and remain governed by `build_results`
   (never `SUCCESS`)
5. If Jenkins is down: still send rootcoz digests + Slack comment
6. If rootcoz is down: per-team Slack digests from Jenkins + comment; include
   rootcoz `/results/` links when found on the job/build

Jenkins credentials: `JENKINS_USER` / `JENKINS_TOKEN` (Secret). Non-secrets:
`JENKINS_URL`, `JENKINS_VERIFY_SSL` (ConfigMap). Committed examples use
`REPLACE_*` only — never real hosts or tokens.

## Data Flow

- **Week window:** last complete week in UTC (`week.py`; default Sun–Sat, or Mon–Sun when `week_start = "monday"`)
- **Rootcoz API:** `GET /api/dashboard/filtered` with `Authorization: Bearer <api_key>`,
  `date_from`/`date_to`, `review_status=not_reviewed`, `limit=0`, and client-managed
  `test_result=has_failures`. Multiple digest `tiers` are queried as separate `label=`
  requests and merged (OR); the API ANDs multiple labels in one request. `RootcozClient`
  manages `test_result` automatically (not configured via `[rootcoz.params]`): digest
  queries (`review_status=not_reviewed`) and celebration queries (without `review_status`)
  both send `test_result=has_failures` server-side and retain client-side
  `failure_count > 0` filtering as defense-in-depth for older rootcoz servers,
  excluding `SUCCESS`/zero-failure builds from digest tables (Slack and email) and
  celebration totals (`{total_jobs}`, `{total_failures}`). Unfiltered presence inventory queries for Jenkins
  miss-check omit both `review_status` and `test_result` and retain
  `failure_count == 0` builds.
- **Job links:** rootcoz `/results/{job_id}`; Jenkins URLs from the API response
  (`jenkins_url` / `build_url`)
- **Routing:** `TARGETS` JSON maps each team to optional Slack (`channel` + `usergroup`)
  and/or email (`recipients` + optional `cc`)
- **Duplicate-post protection & isolation:** two layers. Layer 1: optional
  `digest.state_file` / `DIGEST_STATE_FILE` (atomic PVC state file, e.g.
  `/state/sent.json` from `deploy/pvc.yaml`) records each delivered
  `(week, team, target)` for Slack (all formats) and email — a corrupt state
  file fails closed rather than silently double-posting. Layer 2: bot mode
  with `blocks` format tags the first block with a deterministic `block_id`
  per `(week, team)` and checks `conversations.history` since
  `window.date_to` (00:00 UTC) up to 50 pages (~10,000 messages) — hitting the
  cap without finding the digest fails closed (raises), while
  `missing_scope`/`not_in_channel` only logs a warning, so retries/re-runs
  never double-post. Per-team posting errors are logged and remaining teams
  still receive their digest, with the run exiting non-zero if any post failed

## Configurability

| Area | Config |
|------|--------|
| Cron | `[schedule] cron` is a sync marker — CronJob `spec.schedule` triggers runs; week window is always UTC |
| Columns | `[digest] columns` ordered list |
| Message | `[message] format` + templates |
| Email SMTP | `[email]` host/port/from/tls; delivery toggled with `enabled` |

## Mentions / recipients

`TARGETS` JSON env maps team → Slack and/or email. Slack usergroup membership is managed in
Slack. Runtime resolves handle → `<!subteam^ID>` (`usergroups:read` + bot token).

Webhook mode (`slack.mode = "webhook"`) supports at most one `TARGETS` entry with Slack;
use bot mode for multi-target channel routing. Email-only targets do not count toward that limit.

## Verification (E2E)

End-to-end verification (`tests/e2e/`, marked `@pytest.mark.e2e`, executed via
`tox -e e2e` or `uv run pytest -m e2e --no-cov`) exercises the real CLI
subprocess (`python -m rootcoz_slack_digest run` / `render`) end to end against
deterministic stdlib `127.0.0.1` fake servers for Rootcoz, Jenkins, Slack, and
SMTP — no external network access or real credentials are permitted. `--no-cov`
avoids misleading 0% subprocess coverage from `pyproject.toml` `addopts`.
Running `uv run pytest` executes both unit and E2E tests (`uv run pytest -m "not e2e"`
or `tox -e tests` runs unit tests only). Passing both unit (`tox -e tests`) and
E2E (`tox -e e2e`) suites is a required gate on every code change (locally and
in `.github/workflows/ci.yml`), and any new feature or behavior change must
extend `tests/e2e/` to cover its CLI path.

## Deploy

Namespace `REPLACE_NAMESPACE`. Secret for credentials; ConfigMap for `config.toml`;
ConfigMap also provides `ROOTCOZ_URL`, `ROOTCOZ_VERIFY_SSL`, optional
`JENKINS_URL` / `JENKINS_VERIFY_SSL`, and `TARGETS` (mandatory JSON routing).
Secret holds `ROOTCOZ_API_KEY`, `SLACK_BOT_TOKEN`, and optional
`JENKINS_USER` / `JENKINS_TOKEN`. CronJob schedule must match `[schedule].cron`.
