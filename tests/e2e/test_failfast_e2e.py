"""End-to-end fail-fast tests for invalid or missing CLI configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from .fakes import E2EHelpers, FakeRootcozServer, FakeSlackServer, SMTPCaptureServer

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize("targets_value", [None, "", "[]"])
def test_missing_or_empty_targets_fails_fast(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
    targets_value: str | None,
) -> None:
    """Missing/empty ``TARGETS`` exits non-zero with clear error and zero deliveries."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-job",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
        ),
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        smtp=smtp_capture,
        email_enabled=True,
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, targets=targets_value)

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode != 0
    combined = proc.stdout + proc.stderr
    assert "No TARGETS configured" in combined
    assert fake_slack.chat_posts == []
    assert smtp_capture.messages == []
    assert fake_rootcoz.requests == []


def test_malformed_targets_json_fails_fast(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """Malformed ``TARGETS`` JSON exits non-zero with clear error and zero deliveries."""
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        smtp=smtp_capture,
        email_enabled=True,
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, targets="{not valid json")

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode != 0
    combined = proc.stdout + proc.stderr
    assert "TARGETS is not valid JSON" in combined
    assert fake_slack.chat_posts == []
    assert smtp_capture.messages == []
    assert fake_rootcoz.requests == []


def test_webhook_mode_multiple_slack_targets_fails_fast(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """Webhook mode with >1 Slack target exits non-zero with zero deliveries."""
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        slack_mode="webhook",
        slack_webhook_url=f"{fake_slack.base_url}/webhook",
        smtp=smtp_capture,
        email_enabled=True,
    )
    env = e2e.build_env(
        rootcoz=fake_rootcoz,
        targets=e2e.default_two_team_targets(include_email=True),
    )

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode != 0
    combined = proc.stdout + proc.stderr
    assert "webhook mode does not support per-target channel routing" in combined
    assert fake_slack.chat_posts == []
    assert fake_slack.requests == []
    assert smtp_capture.messages == []
    assert fake_rootcoz.requests == []
