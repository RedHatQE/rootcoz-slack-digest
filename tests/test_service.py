"""Tests for digest orchestration (offline rows / API-shaped data)."""

import json
import logging
from datetime import UTC, date, datetime, tzinfo
from pathlib import Path
from typing import Self

import httpx
import pytest

import rootcoz_slack_digest.service as service_module
from fakes import FakeRootcozClient, StaticUsergroupResolver
from rootcoz_slack_digest.delivery_state import DeliveryState
from rootcoz_slack_digest.jenkins_client import JenkinsBuildRef
from rootcoz_slack_digest.models import (
    AppConfig,
    DigestConfig,
    EmailConfig,
    EmailTargetConfig,
    JenkinsConfig,
    JenkinsMissCheckConfig,
    JobRow,
    MessageConfig,
    MessageFormat,
    SlackConfig,
    SlackTargetConfig,
    Target,
)
from rootcoz_slack_digest.service import _load_targets, apply_env_overrides, run_digest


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


def test_run_digest_celebration_summarizes_jobs_and_failures_without_links() -> None:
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
    assert "All *2* gating jobs (*3* failures) for *network* have been reviewed!" in blob
    assert "<https://" not in blob
    assert "tier2-network-a" not in blob
    assert "tier2-network-b" not in blob


def test_run_digest_email_celebration_summarizes_counts_without_links() -> None:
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
            failure_count=3,
            reviewed_count=3,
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
    assert len(result.target_results[0].celebration_jobs) == 1
    html_body = str(fake.sent[0]["html_body"])
    assert (
        "All <strong>1</strong> gating jobs (<strong>3</strong> failures) "
        "for <strong>network</strong> have been reviewed!" in html_body
    )
    assert "href=" not in html_body
    assert "tier2-network" not in html_body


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
    assert cfg.schedule.cron == "0 13 * * 0"
    assert "job_name" in [c.value for c in cfg.digest.columns]
    assert cfg.rootcoz.field_map.team == "metadata.team"
    assert "gating" in cfg.rootcoz.tier_labels.labels
    assert cfg.email.enabled is False


class _FakeSlack:
    def __init__(self) -> None:
        self.posted: list[dict[str, object]] = []

    def already_posted(
        self,
        channel: str,
        *,
        dedup_id: str,
        oldest: float | None = None,
    ) -> bool:
        del channel, dedup_id, oldest
        return False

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
    assert "All *1* gating jobs (*2* failures)" in slack_blob
    assert "<https://" not in slack_blob
    assert "tier2-network-reviewed" not in slack_blob
    assert "tier2-network-pass-1" not in slack_blob
    assert "tier2-network-pass-2" not in slack_blob

    html_body = str(fake_email.sent[0]["html_body"])
    assert "All <strong>1</strong> gating jobs (<strong>2</strong> failures)" in html_body
    assert "href=" not in html_body
    assert "tier2-network-reviewed" not in html_body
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
    assert "All *1* gating jobs (*2* failures)" in blob
    assert "<https://" not in blob
    assert "tier2-network-reviewed" not in blob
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
    assert "All *1* gating jobs (*2* failures)" in blob
    assert "<https://" not in blob
    assert "tier2-network-reviewed" not in blob
    assert "tier2-network-passing" not in blob


class _DedupFakeSlack:
    """Fake Slack client tracking already_posted checks, posted payloads, and injected errors."""

    def __init__(
        self,
        *,
        already_posted_ids: set[tuple[str, str]] | None = None,
        fail_post_channels: dict[str, Exception] | None = None,
        fail_check_channels: dict[str, Exception] | None = None,
    ) -> None:
        self.already_posted_ids = already_posted_ids or set()
        self.fail_post_channels = fail_post_channels or {}
        self.fail_check_channels = fail_check_channels or {}
        self.checked: list[dict[str, object]] = []
        self.posted: list[dict[str, object]] = []

    def already_posted(
        self,
        channel: str,
        *,
        dedup_id: str,
        oldest: float | None = None,
    ) -> bool:
        self.checked.append({"channel": channel, "dedup_id": dedup_id, "oldest": oldest})
        if channel in self.fail_check_channels:
            raise self.fail_check_channels[channel]
        return (channel, dedup_id) in self.already_posted_ids

    def post(
        self,
        payload: list[dict[str, object]] | str,
        *,
        channel: str | None = None,
    ) -> None:
        if channel and channel in self.fail_post_channels:
            raise self.fail_post_channels[channel]
        self.posted.append({"payload": payload, "channel": channel})


def test_run_digest_attaches_deterministic_block_id_without_mutating_payload() -> None:
    fake_slack = _DedupFakeSlack()
    rows = [
        JobRow(
            job_id="j1",
            job_name="tier2-network",
            tier="gating",
            team="network",
            failure_count=2,
            reviewed_count=0,
            jenkins_url="https://jenkins.example/job/tier2-network/1/",
            rootcoz_url="https://rootcoz.example/results/j1",
        )
    ]

    result = run_digest(
        AppConfig(),
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=rows,
        targets=[_slack_target("network")],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=fake_slack,  # type: ignore[arg-type]
    )

    expected_id = "rootcoz-digest:2026-07-27:2026-08-02:network"
    assert result.posted is True
    assert len(fake_slack.checked) == 1
    assert fake_slack.checked[0]["channel"] == "Cnetwork"
    assert fake_slack.checked[0]["dedup_id"] == expected_id
    assert len(fake_slack.posted) == 1

    sent_payload = fake_slack.posted[0]["payload"]
    assert isinstance(sent_payload, list)
    assert sent_payload[0]["block_id"] == expected_id

    # TargetResult.payload must not be mutated with block_id.
    original_payload = result.target_results[0].payload
    assert isinstance(original_payload, list)
    assert "block_id" not in original_payload[0]


def test_run_digest_skips_post_when_already_posted() -> None:
    expected_id = "rootcoz-digest:2026-07-27:2026-08-02:network"
    fake_slack = _DedupFakeSlack(already_posted_ids={("Cnetwork", expected_id)})

    result = run_digest(
        AppConfig(),
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=[_slack_target("network")],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=fake_slack,  # type: ignore[arg-type]
    )

    assert result.posted is False
    assert fake_slack.posted == []
    assert len(fake_slack.checked) == 1
    assert fake_slack.checked[0]["dedup_id"] == expected_id


def test_run_digest_two_teams_sharing_channel_get_distinct_block_ids() -> None:
    team1_id = "rootcoz-digest:2026-07-27:2026-08-02:network"
    team2_id = "rootcoz-digest:2026-07-27:2026-08-02:storage"
    fake_slack = _DedupFakeSlack(already_posted_ids={("Cshared", team1_id)})
    targets = [
        Target(team="network", slack=SlackTargetConfig(channel="Cshared")),
        Target(team="storage", slack=SlackTargetConfig(channel="Cshared")),
    ]

    result = run_digest(
        AppConfig(),
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=targets,
        slack_client=fake_slack,  # type: ignore[arg-type]
    )

    assert result.posted is True
    assert [c["dedup_id"] for c in fake_slack.checked] == [team1_id, team2_id]
    assert len(fake_slack.posted) == 1
    posted_payload = fake_slack.posted[0]["payload"]
    assert isinstance(posted_payload, list)
    assert posted_payload[0]["block_id"] == team2_id


@pytest.mark.parametrize("failure_stage", ["post", "already_posted"])
def test_run_digest_isolates_per_team_slack_errors_and_raises_summary(
    failure_stage: str,
) -> None:
    err = RuntimeError("Slack API error: channel_not_found")
    fake_slack = _DedupFakeSlack(
        fail_post_channels={"Cteam1": err} if failure_stage == "post" else None,
        fail_check_channels={"Cteam1": err} if failure_stage == "already_posted" else None,
    )
    targets = [
        Target(team="team1", slack=SlackTargetConfig(channel="Cteam1")),
        Target(team="team2", slack=SlackTargetConfig(channel="Cteam2")),
    ]

    with pytest.raises(RuntimeError, match="team1.*Cteam1.*channel_not_found"):
        run_digest(
            AppConfig(),
            dry_run=False,
            date_from=date(2026, 7, 27),
            date_to=date(2026, 8, 2),
            rows=[],
            targets=targets,
            slack_client=fake_slack,  # type: ignore[arg-type]
        )

    assert len(fake_slack.posted) == 1
    assert fake_slack.posted[0]["channel"] == "Cteam2"
    posted_payload = fake_slack.posted[0]["payload"]
    assert isinstance(posted_payload, list)
    assert posted_payload[0]["block_id"] == "rootcoz-digest:2026-07-27:2026-08-02:team2"


class _FailingRootcoz:
    def fetch_job_rows(self, *args: object, **kwargs: object) -> list[JobRow]:
        del args, kwargs
        raise httpx.ConnectError("rootcoz unavailable")

    def close(self) -> None:
        pass


class _FailingJenkins:
    def fetch_builds_in_window(self, window: object) -> list[JenkinsBuildRef]:
        del window
        raise RuntimeError("jenkins unavailable")

    def close(self) -> None:
        pass


def test_run_digest_both_down_uses_outage_block_id_so_recovery_is_not_skipped() -> None:
    cfg = AppConfig(
        jenkins=JenkinsConfig(
            url="https://jenkins.example",
            user="u",
            token="t",
            miss_check=JenkinsMissCheckConfig(enabled=True, fallback_when_rootcoz_down=True),
        )
    )
    fake_slack = _DedupFakeSlack()
    targets = [_slack_target("network")]

    outage_res = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=targets,
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=_FailingRootcoz(),  # type: ignore[arg-type]
        jenkins_client=_FailingJenkins(),  # type: ignore[arg-type]
        slack_client=fake_slack,  # type: ignore[arg-type]
    )

    outage_id = "rootcoz-outage:2026-07-27:2026-08-02:network"
    digest_id = "rootcoz-digest:2026-07-27:2026-08-02:network"
    assert outage_res.posted is True
    assert len(fake_slack.posted) == 1
    outage_payload = fake_slack.posted[0]["payload"]
    assert isinstance(outage_payload, list)
    assert outage_payload[0]["block_id"] == outage_id

    # Simulate the outage notice living in Slack channel history; healthy recovery must still post.
    fake_slack.already_posted_ids.add(("Cnetwork", outage_id))
    recovery_res = run_digest(
        AppConfig(),
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=targets,
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=fake_slack,  # type: ignore[arg-type]
    )

    assert recovery_res.posted is True
    assert len(fake_slack.posted) == 2
    recovery_payload = fake_slack.posted[1]["payload"]
    assert isinstance(recovery_payload, list)
    assert recovery_payload[0]["block_id"] == digest_id
    assert [c["dedup_id"] for c in fake_slack.checked] == [outage_id, digest_id, digest_id]


def test_run_digest_both_down_skips_outage_notice_when_digest_already_posted() -> None:
    cfg = AppConfig(
        jenkins=JenkinsConfig(
            url="https://jenkins.example",
            user="u",
            token="t",
            miss_check=JenkinsMissCheckConfig(enabled=True, fallback_when_rootcoz_down=True),
        )
    )
    outage_id = "rootcoz-outage:2026-07-27:2026-08-02:network"
    digest_id = "rootcoz-digest:2026-07-27:2026-08-02:network"
    fake_slack = _DedupFakeSlack(already_posted_ids={("Cnetwork", digest_id)})

    res = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=[_slack_target("network")],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=_FailingRootcoz(),  # type: ignore[arg-type]
        jenkins_client=_FailingJenkins(),  # type: ignore[arg-type]
        slack_client=fake_slack,  # type: ignore[arg-type]
    )

    assert res.posted is False
    assert fake_slack.posted == []
    assert [c["dedup_id"] for c in fake_slack.checked] == [outage_id, digest_id]


@pytest.mark.parametrize("msg_format", [MessageFormat.PLAIN, MessageFormat.MRKDWN])
def test_run_digest_warns_when_non_blocks_payload_in_bot_mode(
    msg_format: MessageFormat,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = AppConfig(
        slack=SlackConfig(mode="bot"),
        message=MessageConfig(format=msg_format),
    )
    fake_slack = _DedupFakeSlack()

    with caplog.at_level(logging.WARNING, logger="rootcoz_slack_digest.service"):
        result = run_digest(
            cfg,
            dry_run=False,
            date_from=date(2026, 7, 27),
            date_to=date(2026, 8, 2),
            rows=[],
            targets=[_slack_target("network")],
            usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
            slack_client=fake_slack,  # type: ignore[arg-type]
        )

    assert result.posted is True
    assert fake_slack.checked == []
    assert len(fake_slack.posted) == 1
    assert any(
        "Duplicate-post protection is unavailable" in rec.getMessage()
        and "network" in rec.getMessage()
        for rec in caplog.records
    )


def test_run_digest_isolates_combined_slack_and_email_failures() -> None:
    class _SelectiveFailEmail:
        def __init__(self, fail_recipients: dict[str, Exception]) -> None:
            self._fail_recipients = fail_recipients
            self.sent: list[dict[str, object]] = []

        def send(self, **kwargs: object) -> None:
            recipients = kwargs.get("recipients")
            assert isinstance(recipients, list)
            for addr in recipients:
                if isinstance(addr, str) and addr in self._fail_recipients:
                    raise self._fail_recipients[addr]
            self.sent.append(kwargs)

    fake_slack = _DedupFakeSlack(
        fail_post_channels={"CteamA": RuntimeError("Slack API error: channel_not_found")}
    )
    fake_email = _SelectiveFailEmail(
        fail_recipients={"teamB@example.com": RuntimeError("SMTP 550 mailbox unavailable")}
    )
    targets = [
        Target(
            team="teamA",
            slack=SlackTargetConfig(channel="CteamA"),
            email=EmailTargetConfig(recipients=["teamA@example.com"]),
        ),
        Target(
            team="teamB",
            slack=SlackTargetConfig(channel="CteamB"),
            email=EmailTargetConfig(recipients=["teamB@example.com"]),
        ),
    ]

    with pytest.raises(RuntimeError) as exc_info:
        run_digest(
            AppConfig(email=EmailConfig(enabled=True)),
            dry_run=False,
            date_from=date(2026, 7, 27),
            date_to=date(2026, 8, 2),
            rows=[],
            targets=targets,
            slack_client=fake_slack,  # type: ignore[arg-type]
            email_client=fake_email,  # type: ignore[arg-type]
        )

    err_msg = str(exc_info.value)
    assert "teamA" in err_msg and "channel_not_found" in err_msg
    assert "teamB" in err_msg and "SMTP 550 mailbox unavailable" in err_msg
    # Remaining deliveries succeeded despite failures on other teams/channels.
    assert [p["channel"] for p in fake_slack.posted] == ["CteamB"]
    assert [s["recipients"] for s in fake_email.sent] == [["teamA@example.com"]]


def test_apply_env_overrides_sets_trimmed_state_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DIGEST_STATE_FILE", "  /data/sent.json \n")
    updated = apply_env_overrides(AppConfig())
    assert updated.digest.state_file == "/data/sent.json"


@pytest.mark.parametrize("corrupt", [False, True])
def test_run_digest_dry_run_skips_state_file(tmp_path: Path, corrupt: bool) -> None:
    state_file = tmp_path / "sent.json"
    if corrupt:
        state_file.write_text("{corrupt", encoding="utf-8")

    cfg = AppConfig(digest=DigestConfig(state_file=str(state_file)))
    result = run_digest(
        cfg,
        dry_run=True,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=[_slack_target("network")],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
    )

    assert result.posted is False
    if corrupt:
        assert state_file.read_text(encoding="utf-8") == "{corrupt"
    else:
        assert not state_file.exists()


def test_run_digest_state_file_skips_slack_and_email_on_rerun(tmp_path: Path) -> None:
    state_file = tmp_path / "sent.json"
    cfg = AppConfig(
        digest=DigestConfig(state_file=str(state_file)),
        email=EmailConfig(enabled=True),
    )
    targets = [_slack_and_email_target("network")]

    slack1 = _DedupFakeSlack()
    email1 = _FakeEmail()
    first = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=targets,
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=slack1,  # type: ignore[arg-type]
        email_client=email1,  # type: ignore[arg-type]
    )
    assert first.posted is True
    assert len(slack1.checked) == 1
    assert len(slack1.posted) == 1
    assert len(email1.sent) == 1

    # Fresh Slack/email fakes with empty history: Layer 1 state skips both with 0 Slack lookups.
    slack2 = _DedupFakeSlack()
    email2 = _FakeEmail()
    second = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=targets,
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=slack2,  # type: ignore[arg-type]
        email_client=email2,  # type: ignore[arg-type]
    )
    assert second.posted is False
    assert slack2.checked == []
    assert slack2.posted == []
    assert email2.sent == []


def test_run_digest_layer2_hit_backfills_state_file(tmp_path: Path) -> None:
    state_file = tmp_path / "sent.json"
    cfg = AppConfig(digest=DigestConfig(state_file=str(state_file)))
    expected_id = "rootcoz-digest:2026-07-27:2026-08-02:network"
    state_key = f"slack:{expected_id}:Cnetwork"

    slack1 = _DedupFakeSlack(already_posted_ids={("Cnetwork", expected_id)})
    first = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=[_slack_target("network")],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=slack1,  # type: ignore[arg-type]
    )
    assert first.posted is False
    assert slack1.posted == []
    assert len(slack1.checked) == 1
    assert DeliveryState(state_file).is_sent(state_key) is True

    # Subsequent run skips locally without calling already_posted.
    slack2 = _DedupFakeSlack()
    second = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=[_slack_target("network")],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=slack2,  # type: ignore[arg-type]
    )
    assert second.posted is False
    assert slack2.checked == []
    assert slack2.posted == []


def test_run_digest_state_file_fills_gap_after_partial_failure(tmp_path: Path) -> None:
    state_file = tmp_path / "sent.json"
    cfg = AppConfig(digest=DigestConfig(state_file=str(state_file)))
    targets = [
        Target(team="teamA", slack=SlackTargetConfig(channel="CteamA")),
        Target(team="teamB", slack=SlackTargetConfig(channel="CteamB")),
    ]
    key_a = "slack:rootcoz-digest:2026-07-27:2026-08-02:teamA:CteamA"
    key_b = "slack:rootcoz-digest:2026-07-27:2026-08-02:teamB:CteamB"

    slack1 = _DedupFakeSlack(
        fail_post_channels={"CteamB": RuntimeError("Slack API error: channel_not_found")}
    )
    with pytest.raises(RuntimeError, match="teamB.*CteamB.*channel_not_found"):
        run_digest(
            cfg,
            dry_run=False,
            date_from=date(2026, 7, 27),
            date_to=date(2026, 8, 2),
            rows=[],
            targets=targets,
            slack_client=slack1,  # type: ignore[arg-type]
        )

    assert [p["channel"] for p in slack1.posted] == ["CteamA"]
    state_after_run1 = DeliveryState(state_file)
    assert state_after_run1.is_sent(key_a) is True
    assert state_after_run1.is_sent(key_b) is False

    # Run 2 with fresh Slack client (no history): teamA skipped via state_file, only teamB posted.
    slack2 = _DedupFakeSlack()
    res2 = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        rows=[],
        targets=targets,
        slack_client=slack2,  # type: ignore[arg-type]
    )
    assert res2.posted is True
    assert [c["channel"] for c in slack2.checked] == ["CteamB"]
    assert [p["channel"] for p in slack2.posted] == ["CteamB"]
    state_after_run2 = DeliveryState(state_file)
    assert state_after_run2.is_sent(key_a) is True
    assert state_after_run2.is_sent(key_b) is True


def test_run_digest_both_down_skips_outage_via_state_file(tmp_path: Path) -> None:
    state_file = tmp_path / "sent.json"
    digest_state_key = "slack:rootcoz-digest:2026-07-27:2026-08-02:network:Cnetwork"
    DeliveryState(state_file).mark_sent(digest_state_key)

    cfg = AppConfig(
        digest=DigestConfig(state_file=str(state_file)),
        jenkins=JenkinsConfig(
            url="https://jenkins.example",
            user="u",
            token="t",
            miss_check=JenkinsMissCheckConfig(enabled=True, fallback_when_rootcoz_down=True),
        ),
    )
    fake_slack = _DedupFakeSlack()

    res = run_digest(
        cfg,
        dry_run=False,
        date_from=date(2026, 7, 27),
        date_to=date(2026, 8, 2),
        targets=[_slack_target("network")],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        rootcoz_client=_FailingRootcoz(),  # type: ignore[arg-type]
        jenkins_client=_FailingJenkins(),  # type: ignore[arg-type]
        slack_client=fake_slack,  # type: ignore[arg-type]
    )

    assert res.posted is False
    assert fake_slack.checked == []
    assert fake_slack.posted == []


@pytest.mark.parametrize(
    ("window_from", "window_to", "expected_oldest_date"),
    [
        # Past week (today > window.date_to): starts at window.date_to (00:00 UTC).
        (date(2026, 7, 20), date(2026, 7, 26), date(2026, 7, 26)),
        # Mid-week (window.date_from < today < window.date_to): min(date_from, today) == date_from.
        (date(2026, 7, 27), date(2026, 8, 2), date(2026, 7, 27)),
        # Final day of window (today == window.date_to): min(date_from, today) == date_from.
        (date(2026, 7, 24), date(2026, 7, 30), date(2026, 7, 24)),
        # Future window (today < window.date_from): clamped to today.
        (date(2099, 1, 1), date(2099, 1, 7), date(2026, 7, 30)),
    ],
)
def test_run_digest_passes_narrowed_oldest_to_already_posted(
    monkeypatch: pytest.MonkeyPatch,
    window_from: date,
    window_to: date,
    expected_oldest_date: date,
) -> None:
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return cls(2026, 7, 30, 12, 0, tzinfo=tz or UTC)

    monkeypatch.setattr(service_module, "datetime", _FixedDatetime)
    fake_slack = _DedupFakeSlack()
    run_digest(
        AppConfig(),
        dry_run=False,
        date_from=window_from,
        date_to=window_to,
        rows=[],
        targets=[_slack_target("network")],
        usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
        slack_client=fake_slack,  # type: ignore[arg-type]
    )

    assert len(fake_slack.checked) == 1
    expected_ts = datetime(
        expected_oldest_date.year,
        expected_oldest_date.month,
        expected_oldest_date.day,
        tzinfo=UTC,
    ).timestamp()
    assert fake_slack.checked[0]["oldest"] == expected_ts


@pytest.mark.parametrize(
    ("scenario", "expected_context", "expected_posted"),
    [
        ("slack_post", "slack post", True),
        ("slack_backfill", "slack backfill", False),
        ("email_send", "email send", True),
    ],
)
def test_run_digest_mark_sent_oserror_logs_without_raising_delivery_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    scenario: str,
    expected_context: str,
    expected_posted: bool,
) -> None:
    state_file = tmp_path / "sent.json"

    def _fail_mark_sent(self: DeliveryState, key: str) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(DeliveryState, "mark_sent", _fail_mark_sent)

    expected_dedup = "rootcoz-digest:2026-07-27:2026-08-02:network"
    already_ids = {("Cnetwork", expected_dedup)} if scenario == "slack_backfill" else set()
    fake_slack = _DedupFakeSlack(already_posted_ids=already_ids)
    fake_email = _FakeEmail()

    if scenario == "email_send":
        cfg = AppConfig(
            digest=DigestConfig(state_file=str(state_file)),
            email=EmailConfig(enabled=True),
        )
        targets = [Target(team="network", email=EmailTargetConfig(recipients=["net@example.com"]))]
    else:
        cfg = AppConfig(digest=DigestConfig(state_file=str(state_file)))
        targets = [_slack_target("network")]

    with caplog.at_level(logging.ERROR, logger="rootcoz_slack_digest.service"):
        result = run_digest(
            cfg,
            dry_run=False,
            date_from=date(2026, 7, 27),
            date_to=date(2026, 8, 2),
            rows=[],
            targets=targets,
            usergroup_resolver=StaticUsergroupResolver({"network-qe": "S42"}),
            slack_client=fake_slack,  # type: ignore[arg-type]
            email_client=fake_email,  # type: ignore[arg-type]
        )

    assert result.posted is expected_posted
    messages = [rec.getMessage() for rec in caplog.records]
    assert any(f"Failed to persist delivery state ({expected_context})" in msg for msg in messages)
    assert not any("Failed to post digest" in msg for msg in messages)
    assert not any("Failed to send digest email" in msg for msg in messages)
