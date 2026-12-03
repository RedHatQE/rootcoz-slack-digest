"""End-to-end tests for Rootcoz server-side filter query contract and compatibility."""

from __future__ import annotations

from pathlib import Path

import pytest

from .fakes import E2EHelpers, FakeJenkinsServer, FakeRootcozServer, FakeSlackServer

pytestmark = pytest.mark.e2e


def test_query_params_for_digest_celebration_and_inventory(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_jenkins: FakeJenkinsServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """Verify exact ``review_status`` and ``test_result`` params across all three fetch paths."""
    fake_rootcoz.jobs = [
        # Team alpha: unreviewed failing job → digest path only
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-unrev",
            team="alpha",
            failure_count=3,
            reviewed_count=1,
        ),
        # Team beta: all reviewed → triggers celebration fetch_all_jobs(only_with_failures=True)
        e2e.make_rootcoz_job(
            job_id="b-1",
            job_name="gating-beta-rev",
            team="beta",
            failure_count=2,
            reviewed_count=2,
        ),
    ]
    fake_jenkins.jobs = []

    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        jenkins_enabled=True,
        jenkins_team_map={"Alpha Display": "alpha", "Beta Display": "beta"},
    )
    env = e2e.build_env(
        rootcoz=fake_rootcoz,
        jenkins=fake_jenkins,
        targets=e2e.default_two_team_targets(include_email=False),
    )

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr

    # Expect 4 Rootcoz requests:
    # 1) digest for alpha, 2) digest for beta, 3) celebration for beta, 4) presence inventory.
    reqs = fake_rootcoz.requests
    assert len(reqs) == 4
    for req in reqs:
        assert req.query["date_from"] == [e2e.WEEK_FROM]
        assert req.query["date_to"] == [e2e.WEEK_TO]
        assert req.query["label"] == ["gating"]
        assert req.headers["authorization"] == f"Bearer {fake_rootcoz.expected_api_key}"

    digest_reqs = [r for r in reqs if "team" in r.query and "review_status" in r.query]
    celebration_reqs = [r for r in reqs if "team" in r.query and "review_status" not in r.query]
    inventory_reqs = [r for r in reqs if "team" not in r.query]

    assert len(digest_reqs) == 2
    for req in digest_reqs:
        assert req.query["review_status"] == ["not_reviewed"]
        assert req.query["test_result"] == ["has_failures"]

    assert len(celebration_reqs) == 1
    assert celebration_reqs[0].query["team"] == ["beta"]
    assert "review_status" not in celebration_reqs[0].query
    assert celebration_reqs[0].query["test_result"] == ["has_failures"]

    assert len(inventory_reqs) == 1
    assert "review_status" not in inventory_reqs[0].query
    assert "test_result" not in inventory_reqs[0].query


def test_pre_upgrade_rootcoz_client_side_filters_zero_failure_rows(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """When server ignores ``test_result`` and returns 0-failure rows, CLI still drops them."""
    fake_rootcoz.honor_test_result = False
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-fail",
            job_name="gating-alpha-real-failure",
            team="alpha",
            failure_count=3,
            reviewed_count=0,
        ),
        e2e.make_rootcoz_job(
            job_id="a-zero",
            job_name="gating-alpha-zero-failure",
            team="alpha",
            failure_count=0,
            reviewed_count=0,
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
    assert len(fake_rootcoz.requests) == 1
    assert fake_rootcoz.requests[0].query["test_result"] == ["has_failures"]

    assert len(fake_slack.chat_posts) == 1
    blob = e2e.blocks_text_blob(fake_slack.chat_posts[0]["blocks"])
    assert "gating-alpha-real-failure" in blob
    assert "gating-alpha-zero-failure" not in blob


def test_stray_config_test_result_overridden_with_warning(
    tmp_path: Path,
    fake_rootcoz: FakeRootcozServer,
    fake_slack: FakeSlackServer,
    e2e: E2EHelpers,
) -> None:
    """Stray ``[rootcoz.params] test_result = 'all'`` still sends one ``has_failures`` + warns."""
    fake_rootcoz.jobs = [
        e2e.make_rootcoz_job(
            job_id="a-1",
            job_name="gating-alpha-job",
            team="alpha",
            failure_count=2,
            reviewed_count=0,
        ),
        e2e.make_rootcoz_job(
            job_id="b-1",
            job_name="gating-beta-reviewed",
            team="beta",
            failure_count=1,
            reviewed_count=1,
        ),
    ]
    cfg = e2e.write_config(
        tmp_path,
        slack_api_base_url=fake_slack.api_base_url,
        rootcoz_params={
            "review_status": "not_reviewed",
            "limit": "0",
            "test_result": "all",
        },
    )
    env = e2e.build_env(
        rootcoz=fake_rootcoz,
        targets=e2e.default_two_team_targets(include_email=False),
    )

    proc = e2e.run_cli(
        ["run", "--config", str(cfg), "--from", e2e.WEEK_FROM, "--to", e2e.WEEK_TO],
        env=env,
        cwd=tmp_path,
    )

    assert proc.returncode == 0, proc.stderr
    assert "Ignoring configured rootcoz.params.test_result='all'" in proc.stderr

    # Every digest + celebration request must send exactly one test_result=has_failures.
    assert len(fake_rootcoz.requests) == 3
    for req in fake_rootcoz.requests:
        assert req.query.get("test_result") == ["has_failures"]
