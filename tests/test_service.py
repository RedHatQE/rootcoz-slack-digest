"""Tests for digest orchestration (offline rows / API-shaped data)."""

import json
from datetime import date

import pytest

from fakes import FakeRootcozClient, StaticUsergroupResolver
from rootcoz_slack_digest.jenkins_client import JenkinsBuildRef
from rootcoz_slack_digest.models import (
    AppConfig,
    DigestConfig,
    EmailConfig,
    EmailTargetConfig,
    JenkinsConfig,
    JenkinsMissCheckConfig,
    JobRow,
    SlackTargetConfig,
    Target,
)
from rootcoz_slack_digest.service import _load_targets, run_digest


def _slack_target(team: str = "network") -> Target:
    return Target(
        team=team,
        slack=SlackTargetConfig(channel="Cnetwork", usergroup="network-qe"),
    )


def test_run_digest_dry_run_with_injected_rows() -> None:
    cfg = AppConfig()
    rows = [
        JobRow(
            job_id="j1",
            job_name="tier2-network",
            tier="gating",
            team="network",
            failure_count=4,
            reviewed_count=1,
            jenkins_url="https://jenkins.example/job/tier2-network/9/",
            rootcoz_url="https://rootcoz.example/results/j1",
        )
    ]
    result = run_digest(
        cfg,
        dry_run=True,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=rows,
        targets=[_slack_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
    )
    assert result.posted is False
    assert len(result.target_results) == 1
    assert len(result.rows) == 1
    blob = str(result.payload)
    assert "<!subteam^S42>" in blob
    assert "rootcause-summary" not in blob
    assert "HTML summary" not in blob


def test_run_digest_celebrates_when_team_has_no_unreviewed_failures() -> None:
    cfg = AppConfig()
    rows = [
        JobRow(
            job_id="j1",
            job_name="tier2-storage",
            tier="gating",
            team="storage",
            failure_count=2,
            reviewed_count=0,
            jenkins_url="https://jenkins.example/job/tier2-storage/1/",
            rootcoz_url="https://rootcoz.example/results/j1",
        )
    ]
    result = run_digest(
        cfg,
        dry_run=True,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=rows,
        targets=[_slack_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
    )
    assert result.posted is False
    assert len(result.target_results) == 1
    assert result.target_results[0].rows == []
    assert result.target_results[0].total_jobs == 0
    blob = str(result.payload)
    # Injected-rows mode skips fetch_all_jobs → treated as zero failures
    assert "Zero" in blob
    assert "failures for" in blob
    assert "*network*" in blob
    assert "<!subteam^S42>" in blob
    assert "gating" in blob


def test_run_digest_sends_email_when_enabled() -> None:
    class FakeEmail:
        def __init__(self) -> None:
            self.sent: list[dict[str, object]] = []

        def send(self, **kwargs: object) -> None:
            self.sent.append(kwargs)

    cfg = AppConfig(email=EmailConfig(enabled=True))
    rows = [
        JobRow(
            job_id="j1",
            job_name="tier2-network",
            tier="gating",
            team="network",
            failure_count=2,
            reviewed_count=0,
            jenkins_url="https://jenkins.example/job/n/1/",
            rootcoz_url="https://rootcoz.example/results/j1",
        )
    ]
    targets = [
        Target(
            team="network",
            email=EmailTargetConfig(recipients=["net@example.com"], cc=["cc@example.com"]),
        )
    ]
    fake = FakeEmail()
    result = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=rows,
        targets=targets,
        email_client=fake,  # type: ignore[arg-type]
    )
    assert result.posted is True
    assert len(fake.sent) == 1
    assert fake.sent[0]["recipients"] == ["net@example.com"]
    assert fake.sent[0]["cc"] == ["cc@example.com"]
    assert "network" in str(fake.sent[0]["subject"])
    assert "tier2-network" in str(fake.sent[0]["html_body"])


def test_run_digest_celebration_includes_rootcoz_links() -> None:
    cfg = AppConfig()
    all_jobs = [
        JobRow(
            job_id="j1",
            job_name="tier2-network-a",
            team="network",
            failure_count=2,
            reviewed_count=2,
            rootcoz_url="https://rootcoz.example/results/j1",
            bundle="v4.22.6.rhel9-9",
        ),
        JobRow(
            job_id="j2",
            job_name="tier2-network-b",
            team="network",
            failure_count=1,
            reviewed_count=1,
            rootcoz_url="https://rootcoz.example/results/j2",
        ),
    ]
    result = run_digest(
        cfg,
        dry_run=True,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=[_slack_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=FakeRootcozClient(unreviewed=[], all_jobs=all_jobs),  # type: ignore[arg-type]
    )
    assert result.target_results[0].total_jobs == 2
    assert len(result.target_results[0].celebration_jobs) == 2
    blob = str(result.payload)
    assert "All" in blob
    assert "<https://rootcoz.example/results/j1|tier2-network-a> [v4.22.6.rhel9-9]" in blob
    assert "<https://rootcoz.example/results/j2|tier2-network-b>" in blob


def test_run_digest_email_celebration_includes_job_links() -> None:
    class FakeEmail:
        def __init__(self) -> None:
            self.sent: list[dict[str, object]] = []

        def send(self, **kwargs: object) -> None:
            self.sent.append(kwargs)

    cfg = AppConfig(email=EmailConfig(enabled=True))
    all_jobs = [
        JobRow(
            job_id="j1",
            job_name="tier2-network",
            team="network",
            failure_count=1,
            reviewed_count=1,
            rootcoz_url="https://rootcoz.example/results/j1",
            bundle="v4.22.6.rhel9-9",
        )
    ]
    targets = [
        Target(
            team="network",
            email=EmailTargetConfig(recipients=["net@example.com"]),
        )
    ]
    fake = FakeEmail()
    result = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=targets,
        email_client=fake,  # type: ignore[arg-type]
        rootcoz_client=FakeRootcozClient(unreviewed=[], all_jobs=all_jobs),  # type: ignore[arg-type]
    )
    assert result.posted is True
    assert result.target_results[0].total_jobs == 1
    html_body = str(fake.sent[0]["html_body"])
    assert "All" in html_body
    assert 'href="https://rootcoz.example/results/j1"' in html_body
    assert "tier2-network" in html_body
    assert "[v4.22.6.rhel9-9]" in html_body


def test_run_digest_email_celebration_uses_total_jobs() -> None:
    class FakeEmail:
        def __init__(self) -> None:
            self.sent: list[dict[str, object]] = []

        def send(self, **kwargs: object) -> None:
            self.sent.append(kwargs)

    cfg = AppConfig(email=EmailConfig(enabled=True))
    targets = [
        Target(
            team="network",
            email=EmailTargetConfig(recipients=["net@example.com"]),
        )
    ]
    fake = FakeEmail()
    result = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],  # no matching rows → celebration with total_jobs=0
        targets=targets,
        email_client=fake,  # type: ignore[arg-type]
    )
    assert result.posted is True
    assert result.target_results[0].total_jobs == 0
    assert "Zero" in str(fake.sent[0]["html_body"])


def test_load_targets_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = [
        {
            "team": "network",
            "slack": {"channel": "C1", "usergroup": "network-qe"},
            "email": {"recipients": ["a@example.com"], "cc": ["b@example.com"]},
        }
    ]
    monkeypatch.setenv("TARGETS", json.dumps(payload))
    targets = _load_targets()
    assert len(targets) == 1
    assert targets[0].team == "network"
    assert targets[0].slack is not None
    assert targets[0].slack.channel == "C1"
    assert targets[0].email is not None
    assert targets[0].email.recipients == ["a@example.com"]


def test_load_targets_missing_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TARGETS", raising=False)
    assert _load_targets() == []


def test_load_example_has_no_html_summary_url() -> None:
    from pathlib import Path

    from rootcoz_slack_digest.models import load_config

    cfg = load_config(Path(__file__).resolve().parents[1] / "config" / "config.example.toml")
    assert "rootcause_summary_url" not in type(cfg.digest).model_fields
    assert cfg.schedule.cron == "0 10 * * 0"
    assert "job_name" in [c.value for c in cfg.digest.columns]
    assert cfg.rootcoz.field_map.team == "metadata.team"
    assert "gating" in cfg.rootcoz.tier_labels.labels
    assert cfg.email.enabled is False


class _FakeSlack:
    def __init__(self) -> None:
        self.posted: list[dict[str, object]] = []

    def post(
        self,
        payload: list[dict[str, object]] | str,
        *,
        channel: str | None = None,
    ) -> None:
        self.posted.append({"payload": payload, "channel": channel})


class _FakeEmail:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    def send(self, **kwargs: object) -> None:
        self.sent.append(kwargs)


def _slack_and_email_target(team: str = "network") -> Target:
    return Target(
        team=team,
        slack=SlackTargetConfig(channel="Cnetwork", usergroup="network-qe"),
        email=EmailTargetConfig(recipients=["net@example.com"]),
    )


def test_run_digest_excludes_zero_failure_jobs_injected_rows() -> None:
    cfg = AppConfig(email=EmailConfig(enabled=True))
    rows = [
        JobRow(
            job_id="j-fail",
            job_name="tier2-network-failing",
            tier="gating",
            team="network",
            failure_count=3,
            reviewed_count=1,
            jenkins_url="https://jenkins.example/job/tier2-network-failing/9/",
            rootcoz_url="https://rootcoz.example/results/j-fail",
        ),
        JobRow(
            job_id="j-zero",
            job_name="tier2-network-passing",
            tier="gating",
            team="network",
            failure_count=0,
            reviewed_count=0,
            jenkins_url="https://jenkins.example/job/tier2-network-passing/10/",
            rootcoz_url="https://rootcoz.example/results/j-zero",
        ),
        JobRow(
            job_id="j-neg",
            job_name="tier2-network-negative",
            tier="gating",
            team="network",
            failure_count=-1,
            reviewed_count=0,
            jenkins_url="https://jenkins.example/job/tier2-network-negative/11/",
            rootcoz_url="https://rootcoz.example/results/j-neg",
        ),
    ]
    fake_slack = _FakeSlack()
    fake_email = _FakeEmail()
    result = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=rows,
        targets=[_slack_and_email_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=fake_slack,  # type: ignore[arg-type]
        email_client=fake_email,  # type: ignore[arg-type]
    )

    assert [r.job_id for r in result.rows] == ["j-fail"]
    assert [r.job_id for r in result.all_rows] == ["j-fail"]
    assert all(r.failure_count > 0 for r in result.rows)
    assert all(r.failure_count > 0 for r in result.all_rows)

    assert isinstance(result.payload, list)
    slack_blob = str(result.payload)
    assert "tier2-network-failing" in slack_blob
    assert "tier2-network-passing" not in slack_blob
    assert "tier2-network-negative" not in slack_blob

    html_body = str(fake_email.sent[0]["html_body"])
    assert "tier2-network-failing" in html_body
    assert "tier2-network-passing" not in html_body
    assert "tier2-network-negative" not in html_body


def test_run_digest_excludes_zero_failure_jobs_live_client() -> None:
    cfg = AppConfig(email=EmailConfig(enabled=True))
    failing = JobRow(
        job_id="j-fail",
        job_name="tier2-network-failing",
        tier="gating",
        team="network",
        failure_count=2,
        reviewed_count=0,
        jenkins_url="https://jenkins.example/job/tier2-network-failing/9/",
        rootcoz_url="https://rootcoz.example/results/j-fail",
    )
    passing = JobRow(
        job_id="j-zero",
        job_name="tier2-network-passing",
        tier="gating",
        team="network",
        failure_count=0,
        reviewed_count=0,
        jenkins_url="https://jenkins.example/job/tier2-network-passing/10/",
        rootcoz_url="https://rootcoz.example/results/j-zero",
    )
    fake_slack = _FakeSlack()
    fake_email = _FakeEmail()
    result = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=[_slack_and_email_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=FakeRootcozClient(unreviewed=[failing, passing]),  # type: ignore[arg-type]
        slack_client=fake_slack,  # type: ignore[arg-type]
        email_client=fake_email,  # type: ignore[arg-type]
    )

    assert [r.job_id for r in result.rows] == ["j-fail"]
    assert [r.job_id for r in result.all_rows] == ["j-fail"]

    slack_blob = str(result.payload)
    assert "tier2-network-failing" in slack_blob
    assert "tier2-network-passing" not in slack_blob

    html_body = str(fake_email.sent[0]["html_body"])
    assert "tier2-network-failing" in html_body
    assert "tier2-network-passing" not in html_body


def test_run_digest_only_zero_failure_jobs_celebrates_zero_failures() -> None:
    cfg = AppConfig(email=EmailConfig(enabled=True))
    passing = JobRow(
        job_id="j-zero",
        job_name="tier2-network-passing",
        tier="gating",
        team="network",
        failure_count=0,
        reviewed_count=0,
        rootcoz_url="https://rootcoz.example/results/j-zero",
    )
    fake_slack = _FakeSlack()
    fake_email = _FakeEmail()
    result = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=[_slack_and_email_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=FakeRootcozClient(
            unreviewed=[passing],
            all_jobs=[passing],
        ),  # type: ignore[arg-type]
        slack_client=fake_slack,  # type: ignore[arg-type]
        email_client=fake_email,  # type: ignore[arg-type]
    )

    assert result.rows == []
    assert result.all_rows == []
    assert result.target_results[0].total_jobs == 0
    assert result.target_results[0].celebration_jobs == []

    slack_blob = str(result.payload)
    assert "Zero" in slack_blob
    assert "failures for" in slack_blob
    assert "All" not in slack_blob
    assert "tier2-network-passing" not in slack_blob

    html_body = str(fake_email.sent[0]["html_body"])
    assert "Zero" in html_body
    assert "failures for" in html_body
    assert "All" not in html_body
    assert "tier2-network-passing" not in html_body


def test_run_digest_celebration_counts_only_failing_jobs() -> None:
    cfg = AppConfig(email=EmailConfig(enabled=True))
    reviewed_failure = JobRow(
        job_id="j-rev",
        job_name="tier2-network-reviewed",
        tier="gating",
        team="network",
        failure_count=2,
        reviewed_count=2,
        rootcoz_url="https://rootcoz.example/results/j-rev",
        bundle="v4.22.6.rhel9-9",
    )
    passing1 = JobRow(
        job_id="j-pass-1",
        job_name="tier2-network-pass-1",
        tier="gating",
        team="network",
        failure_count=0,
        reviewed_count=0,
        rootcoz_url="https://rootcoz.example/results/j-pass-1",
    )
    passing2 = JobRow(
        job_id="j-pass-2",
        job_name="tier2-network-pass-2",
        tier="gating",
        team="network",
        failure_count=0,
        reviewed_count=0,
        rootcoz_url="https://rootcoz.example/results/j-pass-2",
    )
    fake_slack = _FakeSlack()
    fake_email = _FakeEmail()
    fake_rootcoz = FakeRootcozClient(
        unreviewed=[],
        all_jobs=[reviewed_failure, passing1, passing2],
    )
    result = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=[_slack_and_email_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=fake_rootcoz,  # type: ignore[arg-type]
        slack_client=fake_slack,  # type: ignore[arg-type]
        email_client=fake_email,  # type: ignore[arg-type]
    )

    assert len(fake_rootcoz.all_jobs_calls) == 1
    assert fake_rootcoz.all_jobs_calls[0]["only_with_failures"] is True
    assert result.target_results[0].total_jobs == 1
    assert result.target_results[0].celebration_jobs == [reviewed_failure]

    slack_blob = str(result.payload)
    assert "All *1*" in slack_blob
    assert "tier2-network-reviewed" in slack_blob
    assert "tier2-network-pass-1" not in slack_blob
    assert "tier2-network-pass-2" not in slack_blob

    html_body = str(fake_email.sent[0]["html_body"])
    assert "All <strong>1</strong>" in html_body
    assert "tier2-network-reviewed" in html_body
    assert "tier2-network-pass-1" not in html_body
    assert "tier2-network-pass-2" not in html_body


def test_run_digest_injected_rows_applies_exclude_versions_and_patterns() -> None:
    cfg = AppConfig(
        digest=DigestConfig(
            exclude_versions=["4.99"],
            exclude_job_patterns=["s390x"],
        ),
        email=EmailConfig(enabled=True),
    )
    kept = JobRow(
        job_id="j-keep",
        job_name="tier2-network-4.22-gating",
        tier="gating",
        team="network",
        version="4.22",
        failure_count=2,
        reviewed_count=0,
        jenkins_url="https://jenkins.example/job/tier2-network-4.22-gating/1/",
        rootcoz_url="https://rootcoz.example/results/j-keep",
    )
    excluded_version = JobRow(
        job_id="j-499",
        job_name="tier2-network-4.99-gating",
        tier="gating",
        team="network",
        version="4.99",
        failure_count=3,
        reviewed_count=0,
        jenkins_url="https://jenkins.example/job/tier2-network-4.99-gating/2/",
        rootcoz_url="https://rootcoz.example/results/j-499",
    )
    excluded_pattern = JobRow(
        job_id="j-s390x",
        job_name="tier2-network-s390x-gating",
        tier="gating",
        team="network",
        version="4.22",
        failure_count=4,
        reviewed_count=0,
        jenkins_url="https://jenkins.example/job/tier2-network-s390x-gating/3/",
        rootcoz_url="https://rootcoz.example/results/j-s390x",
    )
    fake_slack = _FakeSlack()
    fake_email = _FakeEmail()
    result = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[kept, excluded_version, excluded_pattern],
        targets=[_slack_and_email_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=fake_slack,  # type: ignore[arg-type]
        email_client=fake_email,  # type: ignore[arg-type]
    )

    assert [r.job_id for r in result.rows] == ["j-keep"]
    assert [r.job_id for r in result.all_rows] == ["j-keep"]

    slack_blob = str(result.payload)
    assert "tier2-network-4.22-gating" in slack_blob
    assert "tier2-network-4.99-gating" not in slack_blob
    assert "tier2-network-s390x-gating" not in slack_blob

    html_body = str(fake_email.sent[0]["html_body"])
    assert "tier2-network-4.22-gating" in html_body
    assert "tier2-network-4.99-gating" not in html_body
    assert "tier2-network-s390x-gating" not in html_body


def test_run_digest_only_with_failures_flag_celebration_vs_miss_check_inventory() -> None:
    class _FakeJenkins:
        def __init__(self, builds: list[JenkinsBuildRef]) -> None:
            self._builds = builds

        def fetch_builds_in_window(self, window: object) -> list[JenkinsBuildRef]:
            del window
            return list(self._builds)

        def close(self) -> None:
            return None

    cfg = AppConfig(
        jenkins=JenkinsConfig(
            url="https://jenkins.example",
            user="u",
            token="t",
            miss_check=JenkinsMissCheckConfig(
                enabled=True,
                scopes=["gating"],
                attach_to_slack=True,
            ),
            team_map={"Network": "network"},
        ),
    )
    reviewed_failure = JobRow(
        job_id="j-rev",
        job_name="tier2-network-reviewed",
        tier="gating",
        team="network",
        failure_count=2,
        reviewed_count=2,
        build_number=5,
        jenkins_url="https://jenkins.example/job/tier2-network-reviewed/5/",
        rootcoz_url="https://rootcoz.example/results/j-rev",
    )
    passing_inventory = JobRow(
        job_id="j-pass",
        job_name="tier2-network-passing",
        tier="gating",
        team="network",
        failure_count=0,
        reviewed_count=0,
        build_number=7,
        jenkins_url="https://jenkins.example/job/tier2-network-passing/7/",
        rootcoz_url="https://rootcoz.example/results/j-pass",
    )
    jenkins_build = JenkinsBuildRef(
        job_name="tier2-network-passing",
        build_number=7,
        jenkins_url="https://jenkins.example/job/tier2-network-passing/7/",
        result="FAILURE",
        timestamp_ms=1,
        team_display="Network",
        team="network",
        rootcoz_url="",
        version="4.22",
        bundle="v4.22.0",
        labels=("gating",),
    )
    fake_rootcoz = FakeRootcozClient(
        unreviewed=[],
        all_jobs=[reviewed_failure, passing_inventory],
    )
    result = run_digest(
        cfg,
        dry_run=True,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=[_slack_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=fake_rootcoz,  # type: ignore[arg-type]
        jenkins_client=_FakeJenkins([jenkins_build]),  # type: ignore[arg-type]
    )

    assert len(fake_rootcoz.all_jobs_calls) == 2
    celebration_call, inventory_call = fake_rootcoz.all_jobs_calls
    assert celebration_call["team"] == "network"
    assert celebration_call["only_with_failures"] is True
    assert inventory_call["team"] == ""
    assert inventory_call["only_with_failures"] is False

    # Defense-in-depth: celebration filters out failure_count == 0 even when returned by client,
    # while miss-check inventory still retains the zero-failure row to suppress false misses.
    assert result.target_results[0].total_jobs == 1
    assert result.target_results[0].celebration_jobs == [reviewed_failure]
    assert result.rows == []
    blob = str(result.payload)
    assert "tier2-network-reviewed" in blob
    assert "tier2-network-passing" not in blob
    assert "missing" not in blob.lower()


def test_run_digest_celebration_falls_back_for_legacy_rootcoz_client() -> None:
    class _LegacyRootcozClient:
        def __init__(self, all_jobs: list[JobRow]) -> None:
            self._all_jobs = all_jobs
            self.all_jobs_calls: list[dict[str, object]] = []

        def fetch_job_rows(
            self,
            window: object,
            *,
            team: str = "",
            labels: list[str] | None = None,
            exclude_labels: list[str] | None = None,
            exclude_versions: list[str] | None = None,
            include_tags: list[str] | None = None,
        ) -> list[JobRow]:
            del window, team, labels, exclude_labels, exclude_versions, include_tags
            return []

        def fetch_all_jobs(
            self,
            window: object,
            *,
            team: str = "",
            labels: list[str] | None = None,
            exclude_labels: list[str] | None = None,
            exclude_versions: list[str] | None = None,
            include_tags: list[str] | None = None,
        ) -> list[JobRow]:
            self.all_jobs_calls.append(
                {
                    "window": window,
                    "team": team,
                    "labels": labels,
                    "exclude_labels": exclude_labels,
                    "exclude_versions": exclude_versions,
                    "include_tags": include_tags,
                }
            )
            return [r for r in self._all_jobs if not team or r.team == team]

    reviewed_failure = JobRow(
        job_id="j-rev",
        job_name="tier2-network-reviewed",
        tier="gating",
        team="network",
        failure_count=2,
        reviewed_count=2,
        rootcoz_url="https://rootcoz.example/results/j-rev",
    )
    passing = JobRow(
        job_id="j-pass",
        job_name="tier2-network-passing",
        tier="gating",
        team="network",
        failure_count=0,
        reviewed_count=0,
        rootcoz_url="https://rootcoz.example/results/j-pass",
    )
    legacy_client = _LegacyRootcozClient([reviewed_failure, passing])

    result = run_digest(
        AppConfig(),
        dry_run=True,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=[_slack_target()],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=legacy_client,  # type: ignore[arg-type]
    )

    assert len(legacy_client.all_jobs_calls) == 1
    assert legacy_client.all_jobs_calls[0]["team"] == "network"
    assert "only_with_failures" not in legacy_client.all_jobs_calls[0]
    assert result.target_results[0].total_jobs == 1
    assert result.target_results[0].celebration_jobs == [reviewed_failure]
    blob = str(result.payload)
    assert "All *1*" in blob
    assert "tier2-network-reviewed" in blob
    assert "tier2-network-passing" not in blob
