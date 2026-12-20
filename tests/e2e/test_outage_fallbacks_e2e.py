"""End-to-end tests for Jenkins and Rootcoz outage fallbacks."""

from __future__ import annotations

from pathlib import Path

import pytest

from .fakes import (
    E2EHelpers,
    FakeJenkinsServer,
    FakeRootcozServer,
    FakeSlackServer,
    SMTPCaptureServer,
)

pytestmark = pytest.mark.e2e


def test_jenkins_503_posts_rootcoz_digest_with_warning(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """Jenkins 503 still posts Rootcoz digest + appends Jenkins-unavailable warning, exit 0."""
    fake_jenkins.status_code = 503
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-ok",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
            build_number=70,
        ),
    ]
    targets = [
        {
            "team": "alpha",
            "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"},
            "email": {"recipients": ["alpha@example.test"], "cc": []},
        }
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        smtp=smtp_capture,
        email_enabled=True,
        jenkins_enabled=True,
        jenkins_team_map={"Alpha Display": "alpha"},
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, jenkins=fake_jenkins, targets=targets)

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr
    assert len(fake_jenkins.requests) >= 1

    assert len(fake_slack.chat_posts) == 1
    blocks = fake_slack.chat_posts[0]["blocks"]
    rows = e2e.extract_table_rows(blocks)
    blob = e2e.blocks_text_blob(blocks)
    assert any("gating-alpha-ok" in r for r in rows)
    assert "Jenkins miss-check skipped (Jenkins unreachable)" in blob

    assert len(smtp_capture.messages) == 1
    assert "gating-alpha-ok" in smtp_capture.messages[0].html_body


def test_rootcoz_500_falls_back_to_jenkins_and_skips_email(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """Rootcoz 500 posts Jenkins fallback digest + warning comment to Slack, skips email, exit 0."""
    fake_rootcoz.status_code = 500
    fake_jenkins.jobs = [
        e2e.JenkinsJob(
            name="gating-alpha-fallback",
            builds=[
                e2e.JenkinsBuild(
                    number=401,
                    result="FAILURE",
                    team_display="Alpha Display",
                    version="4.22",
                    labels=["gate"],
                    bundle="v4.22.6.rhel9-9",
                )
            ],
        ),
    ]
    targets = [
        {
            "team": "alpha",
            "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"},
            "email": {"recipients": ["alpha@example.test"], "cc": []},
        }
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        smtp=smtp_capture,
        email_enabled=True,
        jenkins_enabled=True,
        jenkins_team_map={"Alpha Display": "alpha"},
        fallback_when_rootcoz_down=True,
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, jenkins=fake_jenkins, targets=targets)

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr
    assert len(fake_rootcoz.requests) >= 1

    assert len(fake_slack.chat_posts) == 1
    blocks = fake_slack.chat_posts[0]["blocks"]
    rows = e2e.extract_table_rows(blocks)
    blob = e2e.blocks_text_blob(blocks)
    assert any("gating-alpha-fallback" in r for r in rows)
    assert "rootcoz unavailable — showing Jenkins gating failures only" in blob

    # Email must be skipped when Rootcoz is down.
    assert smtp_capture.messages == []


def test_rootcoz_500_and_jenkins_503_posts_both_down_warning_and_skips_email(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """Simultaneous Rootcoz 500 and Jenkins 503 posts both-down warning, skips email, exit 0."""
    fake_rootcoz.status_code = 500
    fake_jenkins.status_code = 503
    targets = [
        {
            "team": "alpha",
            "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"},
            "email": {"recipients": ["alpha@example.test"], "cc": []},
        }
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        smtp=smtp_capture,
        email_enabled=True,
        jenkins_enabled=True,
        jenkins_team_map={"Alpha Display": "alpha"},
        fallback_when_rootcoz_down=True,
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, jenkins=fake_jenkins, targets=targets)

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr
    assert len(fake_rootcoz.requests) >= 1
    assert len(fake_jenkins.requests) >= 1

    assert len(fake_slack.chat_posts) == 1
    post = fake_slack.chat_posts[0]
    assert post["channel"] == "C_ALPHA"
    blocks = post["blocks"]
    assert not any(b.get("type") == "table" for b in blocks)
    blob = e2e.blocks_text_blob(blocks)
    assert "rootcoz and Jenkins unavailable — no digest data." in blob
    assert "<!subteam^S_ALPHA>" in blob
    assert smtp_capture.messages == []


def test_rootcoz_500_without_fallback_exits_nonzero_with_zero_deliveries(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """Rootcoz 500 with ``fallback_when_rootcoz_down = false`` exits non-zero, zero deliveries."""
    fake_rootcoz.status_code = 500
    targets = [
        {
            "team": "alpha",
            "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"},
            "email": {"recipients": ["alpha@example.test"], "cc": []},
        }
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        smtp=smtp_capture,
        email_enabled=True,
        jenkins_enabled=True,
        jenkins_team_map={"Alpha Display": "alpha"},
        fallback_when_rootcoz_down=False,
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, jenkins=fake_jenkins, targets=targets)

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode != 0
    assert "500" in proc.stderr
    assert len(fake_rootcoz.requests) >= 1
    assert fake_jenkins.requests == []
    assert fake_slack.chat_posts == []
    assert smtp_capture.messages == []


def test_both_down_double_run_skips_duplicate_outage_notice(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """Running CLI twice while both Rootcoz and Jenkins fail posts only one outage notice."""
    fake_rootcoz.status_code = 500
    fake_jenkins.status_code = 503
    targets = [{"team": "alpha", "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"}}]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        jenkins_enabled=True,
        jenkins_team_map={"Alpha Display": "alpha"},
        fallback_when_rootcoz_down=True,
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, jenkins=fake_jenkins, targets=targets)
    cli_args = ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO]

    first = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert first.returncode == 0, first.stderr
    assert len(fake_slack.chat_posts) == 1
    assert (
        fake_slack.chat_posts[0]["blocks"][0]["block_id"]
        == f"rootcoz-outage:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:alpha"
    )

    second = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert second.returncode == 0, second.stderr
    assert "Nothing posted (all targets already posted or skipped)." in second.stdout
    assert len(fake_slack.chat_posts) == 1


def test_recovery_after_both_down_still_posts_digest(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """Once services recover after a both-down outage notice, CLI still posts the real digest."""
    fake_rootcoz.status_code = 500
    fake_jenkins.status_code = 503
    targets = [{"team": "alpha", "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"}}]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        jenkins_enabled=True,
        jenkins_team_map={"Alpha Display": "alpha"},
        fallback_when_rootcoz_down=True,
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, jenkins=fake_jenkins, targets=targets)
    cli_args = ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO]

    outage = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert outage.returncode == 0, outage.stderr
    assert len(fake_slack.chat_posts) == 1
    assert (
        fake_slack.chat_posts[0]["blocks"][0]["block_id"]
        == f"rootcoz-outage:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:alpha"
    )

    fake_rootcoz.status_code = 200
    fake_jenkins.status_code = 200
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-recovered",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
            build_number=70,
        ),
    ]

    recovered = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert recovered.returncode == 0, recovered.stderr
    assert len(fake_slack.chat_posts) == 2
    assert (
        fake_slack.chat_posts[1]["blocks"][0]["block_id"]
        == f"rootcoz-digest:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:alpha"
    )
    rows = e2e.extract_table_rows(fake_slack.chat_posts[1]["blocks"])
    assert any("gating-alpha-recovered" in r for r in rows)


def test_both_down_skips_outage_notice_when_digest_already_posted(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """Once the weekly digest is posted, a later both-down run skips the outage notice."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-initial",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
            build_number=70,
        ),
    ]
    targets = [{"team": "alpha", "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"}}]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        jenkins_enabled=True,
        jenkins_team_map={"Alpha Display": "alpha"},
        fallback_when_rootcoz_down=True,
    )
    env = e2e.build_env(rootcoz=fake_rootcoz, jenkins=fake_jenkins, targets=targets)
    cli_args = ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO]

    initial = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert initial.returncode == 0, initial.stderr
    assert len(fake_slack.chat_posts) == 1
    assert (
        fake_slack.chat_posts[0]["blocks"][0]["block_id"]
        == f"rootcoz-digest:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:alpha"
    )

    fake_rootcoz.status_code = 500
    fake_jenkins.status_code = 503

    later_outage = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert later_outage.returncode == 0, later_outage.stderr
    assert "Nothing posted (all targets already posted or skipped)." in later_outage.stdout
    assert len(fake_slack.chat_posts) == 1
