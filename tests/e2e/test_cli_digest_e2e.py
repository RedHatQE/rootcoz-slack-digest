"""End-to-end happy-path tests for CLI digest, celebration, dry-run, and render."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .fakes import E2EHelpers, FakeRootcozServer, FakeSlackServer, SMTPCaptureServer

pytestmark = pytest.mark.e2e


def test_multi_team_digest_and_email(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """Two teams receive separate Slack Block Kit digests + emails; zero-failure rows excluded."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-fail",
            job_name="gating-alpha-net",
            team="alpha",
            failure_count=3,
            reviewed_count=1,
            build_number=11,
            tags=["v4.22.6.rhel9-9"],
        ),
        e2e.make_rootcoz_job(
            job_id="a-zero",
            job_name="gating-alpha-clean",
            team="alpha",
            failure_count=0,
            reviewed_count=0,
            build_number=12,
        ),
        e2e.make_rootcoz_job(
            job_id="b-fail",
            job_name="gating-beta-store",
            team="beta",
            failure_count=2,
            reviewed_count=0,
            build_number=21,
            tags=["v4.22.7.rhel9-1"],
        ),
        e2e.make_rootcoz_job(
            job_id="b-zero",
            job_name="gating-beta-clean",
            team="beta",
            failure_count=0,
            reviewed_count=0,
            build_number=22,
        ),
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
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

    assert proc.returncode == 0, proc.stderr
    assert "Posted digest (2 jobs, 2 targets)." in proc.stdout

    # Slack: one post per team with resolved usergroup mentions and Block Kit table rows.
    assert len(fake_slack.chat_posts) == 2
    posts_by_channel = {post["channel"]: post for post in fake_slack.chat_posts}
    assert set(posts_by_channel) == {"C_ALPHA", "C_BETA"}

    alpha_blocks = posts_by_channel["C_ALPHA"]["blocks"]
    alpha_blob = e2e.blocks_text_blob(alpha_blocks)
    alpha_rows = e2e.extract_table_rows(alpha_blocks)
    assert "<!subteam^S_ALPHA>" in alpha_blob
    assert any("gating-alpha-net" in row and "1/3" in row for row in alpha_rows)
    assert "gating-alpha-clean" not in alpha_blob
    assert "gating-beta-store" not in alpha_blob

    beta_blocks = posts_by_channel["C_BETA"]["blocks"]
    beta_blob = e2e.blocks_text_blob(beta_blocks)
    beta_rows = e2e.extract_table_rows(beta_blocks)
    assert "<!subteam^S_BETA>" in beta_blob
    assert any("gating-beta-store" in row and "0/2" in row for row in beta_rows)
    assert "gating-beta-clean" not in beta_blob
    assert "gating-alpha-net" not in beta_blob

    # SMTP: one email per team with recipients/CC from TARGETS and no zero-failure rows.
    assert len(smtp_capture.messages) == 2
    by_rcpt = {msg.rcpt_tos[0]: msg for msg in smtp_capture.messages}
    assert set(by_rcpt) == {"alpha@example.test", "beta@example.test"}

    alpha_mail = by_rcpt["alpha@example.test"]
    assert alpha_mail.mail_from == "digest@example.test"
    assert alpha_mail.rcpt_tos == ["alpha@example.test", "alpha-cc@example.test"]
    assert "alpha" in alpha_mail.subject
    assert "gating-alpha-net" in alpha_mail.html_body
    assert "gating-alpha-clean" not in alpha_mail.html_body

    beta_mail = by_rcpt["beta@example.test"]
    assert beta_mail.rcpt_tos == ["beta@example.test"]
    assert "beta" in beta_mail.subject
    assert "gating-beta-store" in beta_mail.html_body
    assert "gating-beta-clean" not in beta_mail.html_body


def test_all_reviewed_celebration(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """Empty unreviewed + failing-but-reviewed jobs posts all-reviewed celebration."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="rev-1",
            job_name="gating-alpha-one",
            team="alpha",
            failure_count=2,
            reviewed_count=2,
            build_number=31,
        ),
        e2e.make_rootcoz_job(
            job_id="rev-2",
            job_name="gating-alpha-two",
            team="alpha",
            failure_count=1,
            reviewed_count=1,
            build_number=32,
        ),
    ]
    targets = [
        {"team": "alpha", "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"}},
    ]
    cfg = e2e.write_config(tmp_path, slack_api_base_url=fake_slack.api_base_url)
    env = e2e.build_env(rootcoz=fake_rootcoz, targets=targets)

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr
    assert len(fake_slack.chat_posts) == 1
    post = fake_slack.chat_posts[0]
    assert post["channel"] == "C_ALPHA"
    blocks = post["blocks"]
    assert not any(b.get("type") == "table" for b in blocks)
    blob = e2e.blocks_text_blob(blocks)
    assert "All *2* gating jobs (*3* failures) for *alpha* have been reviewed!" in blob
    assert "<!subteam^S_ALPHA>" in blob
    assert "<https://" not in blob
    assert "gating-alpha-one" not in blob
    assert "gating-alpha-two" not in blob


def test_zero_failures_celebration(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """No jobs at all posts the zero-failures celebration without a digest table."""
    fake_rootcoz.jobs = []
    targets = [
        {"team": "alpha", "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"}},
    ]
    cfg = e2e.write_config(tmp_path, slack_api_base_url=fake_slack.api_base_url)
    env = e2e.build_env(rootcoz=fake_rootcoz, targets=targets)

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr
    assert len(fake_slack.chat_posts) == 1
    post = fake_slack.chat_posts[0]
    assert post["channel"] == "C_ALPHA"
    blocks = post["blocks"]
    assert not any(b.get("type") == "table" for b in blocks)
    blob = e2e.blocks_text_blob(blocks)
    assert "Zero gating failures for *alpha* this week!" in blob
    assert "<!subteam^S_ALPHA>" in blob


def test_dry_run_skips_slack_and_smtp(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """``run --dry-run`` exits 0 and makes zero Slack posts and zero SMTP deliveries."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-dry",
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
    env = e2e.build_env(
        rootcoz=fake_rootcoz,
        targets=e2e.default_two_team_targets(include_email=True),
    )

    proc = e2e.run_cli(
        [
            "run",
            "--config",
            str(cfg),
            "--dry-run",
            "--from",
            e2e.WEEK_FROM,
            "--to",
            e2e.WEEK_TO,
        ],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr
    assert "# team=alpha" in proc.stdout
    assert "gating-alpha-dry" in proc.stdout
    assert fake_slack.chat_posts == []
    assert smtp_capture.messages == []


def test_render_subcommand_outputs_payload_without_delivery(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    smtp_capture: SMTPCaptureServer,
    e2e: E2EHelpers,
) -> None:
    """``render`` subcommand prints rendered payloads to stdout with zero Slack/SMTP deliveries."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="b-1",
            job_name="gating-beta-render",
            team="beta",
            failure_count=4,
            reviewed_count=1,
        ),
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        smtp=smtp_capture,
        email_enabled=True,
    )
    env = e2e.build_env(
        rootcoz=fake_rootcoz,
        targets=e2e.default_two_team_targets(include_email=True),
    )

    proc = e2e.run_cli(
        ["render", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr
    assert "# team=alpha" in proc.stdout
    assert "# team=beta" in proc.stdout
    assert "gating-beta-render" in proc.stdout
    assert fake_slack.chat_posts == []
    assert smtp_capture.messages == []


def test_duplicate_post_protection_skips_second_cli_run(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """Running CLI twice for the same week posts once per team and skips the second run."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-shared",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
        ),
        e2e.make_rootcoz_job(
            job_id="b-1",
            job_name="gating-beta-shared",
            team="beta",
            failure_count=1,
            reviewed_count=0,
        ),
    ]
    targets = [
        {"team": "alpha", "slack": {"channel": "C_SHARED", "usergroup": "alpha-qe"}},
        {"team": "beta", "slack": {"channel": "C_SHARED", "usergroup": "beta-qe"}},
    ]
    cfg = e2e.write_config(tmp_path, slack_api_base_url=fake_slack.api_base_url)
    env = e2e.build_env(rootcoz=fake_rootcoz, targets=targets)
    cli_args = ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO]

    first = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert first.returncode == 0, first.stderr
    assert "Posted digest (2 jobs, 2 targets)." in first.stdout
    assert len(fake_slack.chat_posts) == 2
    assert [p["channel"] for p in fake_slack.chat_posts] == ["C_SHARED", "C_SHARED"]
    assert [p["blocks"][0]["block_id"] for p in fake_slack.chat_posts] == [
        f"rootcoz-digest:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:alpha",
        f"rootcoz-digest:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:beta",
    ]

    second = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert second.returncode == 0, second.stderr
    assert "Nothing posted (all targets already posted or skipped)." in second.stdout
    assert len(fake_slack.chat_posts) == 2


def test_per_team_slack_error_isolation(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """A Slack error on team 1 fails the CLI run but still delivers team 2's digest."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-fail",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
        ),
        e2e.make_rootcoz_job(
            job_id="b-1",
            job_name="gating-beta-ok",
            team="beta",
            failure_count=3,
            reviewed_count=1,
        ),
    ]
    fake_slack.fail_post_channels["C_ALPHA"] = "channel_not_found"
    cfg = e2e.write_config(tmp_path, slack_api_base_url=fake_slack.api_base_url)
    env = e2e.build_env(
        rootcoz=fake_rootcoz,
        targets=e2e.default_two_team_targets(include_email=False),
    )

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode != 0
    assert "channel_not_found" in proc.stderr
    assert len(fake_slack.chat_posts) == 1
    post = fake_slack.chat_posts[0]
    assert post["channel"] == "C_BETA"
    assert post["blocks"][0]["block_id"] == f"rootcoz-digest:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:beta"
    assert "gating-beta-ok" in e2e.blocks_text_blob(post["blocks"])


def test_state_file_persists_deliveries_and_fills_gaps_after_failure(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """PVC state file persists deliveries across CLI runs and fills gaps without Slack history."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-pvc",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
        ),
        e2e.make_rootcoz_job(
            job_id="b-1",
            job_name="gating-beta-pvc",
            team="beta",
            failure_count=1,
            reviewed_count=0,
        ),
    ]
    state_file = tmp_path / "sent.json"
    cfg = e2e.write_config(tmp_path, slack_api_base_url=fake_slack.api_base_url)
    env = e2e.build_env(
        rootcoz=fake_rootcoz,
        targets=e2e.default_two_team_targets(include_email=False),
    )
    env["DIGEST_STATE_FILE"] = str(state_file)
    cli_args = ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO]

    alpha_key = f"slack:rootcoz-digest:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:alpha:C_ALPHA"
    beta_key = f"slack:rootcoz-digest:{e2e.WEEK_FROM}:{e2e.WEEK_TO}:beta:C_BETA"

    # Run 1: fail C_BETA → exits non-zero, C_ALPHA posted and recorded in state_file only.
    fake_slack.fail_post_channels["C_BETA"] = "channel_not_found"
    run1 = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert run1.returncode != 0
    assert "channel_not_found" in run1.stderr
    assert [p["channel"] for p in fake_slack.chat_posts] == ["C_ALPHA"]
    assert state_file.exists()
    state1 = json.loads(state_file.read_text(encoding="utf-8"))
    assert state1["version"] == 1
    assert set(state1["sent"]) == {alpha_key}

    # Run 2: clear error AND wipe Slack history so only Layer 1 state_file can skip alpha.
    fake_slack.fail_post_channels.clear()
    fake_slack.clear_chat_posts()
    run2 = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert run2.returncode == 0, run2.stderr
    assert [p["channel"] for p in fake_slack.chat_posts] == ["C_BETA"]
    state2 = json.loads(state_file.read_text(encoding="utf-8"))
    assert set(state2["sent"]) == {alpha_key, beta_key}

    # Run 3: re-run posts nothing and reports all targets already posted/skipped.
    run3 = e2e.run_cli(cli_args, env=env, cwd=tmp_path)
    assert run3.returncode == 0, run3.stderr
    assert [p["channel"] for p in fake_slack.chat_posts] == ["C_BETA"]
    assert "Nothing posted (all targets already posted or skipped)." in run3.stdout
