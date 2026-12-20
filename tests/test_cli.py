"""Unit tests for Typer CLI output branches."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from rootcoz_slack_digest import cli
from rootcoz_slack_digest.models import SlackTargetConfig, Target
from rootcoz_slack_digest.service import DigestResult, TargetResult


@pytest.mark.parametrize(
    ("posted", "has_targets", "expected_stdout"),
    [
        (False, True, "Nothing posted (all targets already posted or skipped)."),
        (False, False, "No failures in window — nothing posted."),
        (True, True, "Posted digest (0 jobs, 1 targets)."),
    ],
)
def test_run_cmd_reports_posting_outcome(
    monkeypatch: pytest.MonkeyPatch,
    posted: bool,
    has_targets: bool,
    expected_stdout: str,
) -> None:
    target_results = (
        [
            TargetResult(
                target=Target(team="alpha", slack=SlackTargetConfig(channel="C_ALPHA")),
                payload=[],
                rows=[],
            )
        ]
        if has_targets
        else []
    )
    stub_result = DigestResult(target_results=target_results, all_rows=[], posted=posted)
    monkeypatch.setattr(cli, "run_digest", lambda *args, **kwargs: stub_result)

    runner = CliRunner()
    res = runner.invoke(cli.app, ["run", "--from", "2026-07-27", "--to", "2026-08-02"])

    assert res.exit_code == 0, res.output
    assert expected_stdout in res.stdout
