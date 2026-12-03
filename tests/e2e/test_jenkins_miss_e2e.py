"""End-to-end tests for Jenkins miss-check, console exception detection, and version filtering."""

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


def test_missing_gating_build_reported_and_present_zero_failure_not_missing(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """Absent gating build renders as ``missing``; present 0-failure inventory row is not."""
    fake_jenkins.jobs = [
        e2e.JenkinsJob(
            name="gating-alpha-missing",
            builds=[
                e2e.JenkinsBuild(
                    number=101,
                    result="FAILURE",
                    team_display="Alpha Display",
                    version="4.22",
                    labels=["gate"],
                    bundle="v4.22.6.rhel9-9",
                )
            ],
        ),
        e2e.JenkinsJob(
            name="gating-alpha-present-zero",
            builds=[
                e2e.JenkinsBuild(
                    number=102,
                    result="FAILURE",
                    team_display="Alpha Display",
                    version="4.22",
                    labels=["gate"],
                    bundle="v4.22.6.rhel9-9",
                )
            ],
        ),
    ]
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-normal",
            job_name="gating-alpha-normal",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
            build_number=50,
            jenkins_url=f"{fake_jenkins.base_url}/job/gating-alpha-normal/50/",
        ),
        # Present in Rootcoz inventory with failure_count == 0 → must NOT be reported missing.
        e2e.make_rootcoz_job(
            job_id="a-present-zero",
            job_name="gating-alpha-present-zero",
            team="alpha",
            failure_count=0,
            reviewed_count=0,
            build_number=102,
            jenkins_url=f"{fake_jenkins.base_url}/job/gating-alpha-present-zero/102/",
        ),
    ]
    targets = [
        {"team": "alpha", "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"}},
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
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
    assert len(fake_slack.chat_posts) == 1
    blocks = fake_slack.chat_posts[0]["blocks"]
    rows = e2e.extract_table_rows(blocks)
    blob = e2e.blocks_text_blob(blocks)

    assert any("gating-alpha-normal" in r and "view" in r for r in rows)
    assert any("gating-alpha-missing" in r and "missing" in r for r in rows)
    assert "gating-alpha-present-zero" not in blob


def test_console_agent_offline_exception_renders_reason_and_excluded_from_email(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """``AgentOfflineException`` renders ``missing (Jenkins exception)``; email omits misses."""
    fake_jenkins.jobs = [
        e2e.JenkinsJob(
            name="gating-alpha-offline",
            builds=[
                e2e.JenkinsBuild(
                    number=201,
                    result="FAILURE",
                    team_display="Alpha Display",
                    version="4.22",
                    labels=["gate"],
                    bundle="v4.22.6.rhel9-9",
                    console_text=(
                        "Running tests...\n"
                        "hudson.remoting.AgentOfflineException: Unable to create live FilePath\n"
                        "Finished: FAILURE\n"
                    ),
                )
            ],
        ),
    ]
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-normal",
            job_name="gating-alpha-normal",
            team="alpha",
            failure_count=2,
            reviewed_count=1,
            build_number=51,
            jenkins_url=f"{fake_jenkins.base_url}/job/gating-alpha-normal/51/",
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

    # Verify progressiveText console endpoint was queried for the missing build.
    prog_requests = [
        r
        for r in fake_jenkins.requests
        if r.path == "/job/gating-alpha-offline/201/logText/progressiveText"
    ]
    assert {r.method for r in prog_requests} == {"HEAD", "GET"}

    assert len(fake_slack.chat_posts) == 1
    rows = e2e.extract_table_rows(fake_slack.chat_posts[0]["blocks"])
    assert any("gating-alpha-offline" in r and "missing (Jenkins exception)" in r for r in rows)

    # Email contains normal Rootcoz job only — never miss rows.
    assert len(smtp_capture.messages) == 1
    html = smtp_capture.messages[0].html_body
    assert "gating-alpha-normal" in html
    assert "gating-alpha-offline" not in html
    assert "Jenkins exception" not in html


def test_exclude_versions_filters_rootcoz_miss_and_unmapped_builds(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """``exclude_versions`` drops Rootcoz rows, miss rows, and unmapped-team notes."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="v420-job",
            job_name="gating-alpha-v420",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
            build_number=60,
            version="4.20",
            tags=["v4.20.1.rhel9-1"],
        ),
        e2e.make_rootcoz_job(
            job_id="v419-job",
            job_name="gating-alpha-v419",
            team="alpha",
            failure_count=3,
            reviewed_count=0,
            build_number=61,
            version="4.19",
            tags=["v4.19.9.rhel9-2"],
        ),
    ]
    fake_jenkins.jobs = [
        e2e.JenkinsJob(
            name="gating-alpha-miss-v419",
            builds=[
                e2e.JenkinsBuild(
                    number=301,
                    result="FAILURE",
                    team_display="Alpha Display",
                    version="4.19",
                    labels=["gate"],
                    bundle="v4.19.9.rhel9-2",
                )
            ],
        ),
        e2e.JenkinsJob(
            name="gating-unmapped-v419",
            builds=[
                e2e.JenkinsBuild(
                    number=302,
                    result="FAILURE",
                    team_display="Legacy Unmapped Team",
                    version="4.19",
                    labels=["gate"],
                    bundle="v4.19.9.rhel9-2",
                )
            ],
        ),
        e2e.JenkinsJob(
            name="gating-alpha-miss-v420",
            builds=[
                e2e.JenkinsBuild(
                    number=303,
                    result="FAILURE",
                    team_display="Alpha Display",
                    version="4.20",
                    labels=["gate"],
                    bundle="v4.20.1.rhel9-1",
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
        exclude_versions=["4.19"],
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

    queried_paths = {r.path for r in fake_jenkins.requests}
    assert "/job/gating-alpha-miss-v419/301/api/json" in queried_paths
    assert "/job/gating-unmapped-v419/302/api/json" in queried_paths
    assert "/job/gating-alpha-miss-v420/303/api/json" in queried_paths

    assert len(fake_slack.chat_posts) == 1
    slack_blocks = fake_slack.chat_posts[0]["blocks"]
    slack_rows = e2e.extract_table_rows(slack_blocks)
    slack_blob = e2e.blocks_text_blob(slack_blocks)
    assert "gating-alpha-v420" in slack_blob
    assert any("gating-alpha-miss-v420" in r and "missing" in r for r in slack_rows)
    assert "(excl. 4.19)" in slack_blob
    assert "gating-alpha-v419" not in slack_blob
    assert "gating-alpha-miss-v419" not in slack_blob
    assert "gating-unmapped-v419" not in slack_blob
    assert "Legacy Unmapped Team" not in slack_blob
    assert "Unmapped Jenkins team" not in slack_blob
    assert "Jenkins unreachable" not in slack_blob
    assert "Jenkins miss-check skipped" not in slack_blob

    assert len(smtp_capture.messages) == 1
    html = smtp_capture.messages[0].html_body
    assert "gating-alpha-v420" in html
    assert "gating-alpha-v419" not in html
    assert "gating-alpha-miss-v419" not in html
    assert "gating-alpha-miss-v420" not in html
