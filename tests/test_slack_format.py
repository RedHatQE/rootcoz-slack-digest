"""Tests for Slack message formatting from API rows."""

from datetime import date
from typing import Any

from rootcoz_slack_digest.models import (
    DEFAULT_BLOCK_COLUMNS,
    DigestColumn,
    JobRow,
    MessageConfig,
    MessageFormat,
    SortBy,
)
from rootcoz_slack_digest.slack_format import build_message, sort_rows
from rootcoz_slack_digest.week import week_from_dates


def _row(
    name: str,
    failures: int,
    reviewed: int,
    *,
    tier: str = "gating",
    version: str = "",
    bundle: str = "",
) -> JobRow:
    return JobRow(
        job_id=name,
        job_name=name,
        tier=tier,
        failure_count=failures,
        reviewed_count=reviewed,
        jenkins_url=f"https://jenkins.example/job/{name}/1/",
        rootcoz_url=f"https://rootcoz.example/results/{name}",
        version=version,
        bundle=bundle,
    )


def test_sort_by_not_reviewed() -> None:
    rows = [
        _row("a", 10, 9),
        _row("b", 5, 0),
        _row("c", 3, 3),
    ]
    ordered = sort_rows(rows, SortBy.NOT_REVIEWED)
    assert [r.job_name for r in ordered] == ["b", "a", "c"]


def test_build_message_blocks_no_html_summary() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    rows = [
        _row("job-a", 14, 0, tier="gating"),
        _row("job-b", 23, 0, tier="gating"),
        _row("job-c", 14, 0, tier="release-checklist"),
        _row("job-d", 23, 0, tier="other"),
        _row("job-e", 2, 0, tier="other"),
    ]
    payload = build_message(
        window=window,
        rows=rows,
        max_rows=2,
        sort_by=SortBy.NOT_REVIEWED,
        columns=list(DEFAULT_BLOCK_COLUMNS),
        message=MessageConfig(),
        mention="<!subteam^S1>",
    )
    assert isinstance(payload, list)
    blob = str(payload)
    # Header title + mention in a section block (mrkdwn)
    assert payload[0] == {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": "*rootcoz  weekly digest* — Jul 26 – Aug 01, 2026 — <!subteam^S1>",
        },
    }
    tables = [b for b in payload if b.get("type") == "table"]
    assert tables
    assert "HTML summary" not in blob
    assert "rootcause-summary" not in blob
    assert "```" not in blob
    assert "*gating*" in blob
    assert "https://jenkins.example/job/" in blob
    # rootcoz column uses rich_text link with label "view"
    rootcoz_cells: list[Any] = []
    for table in tables:
        table_rows = table["rows"]
        assert isinstance(table_rows, list)
        rootcoz_cells.extend(row[3] for row in table_rows[1:])
    assert any(
        cell.get("type") == "rich_text" and cell["elements"][0]["elements"][0].get("text") == "view"
        for cell in rootcoz_cells
    )
    assert "+3 more" in blob


def test_build_message_max_rows_zero_shows_all() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    rows = [_row(f"job-{i}", i + 1, 0) for i in range(5)]
    payload = build_message(
        window=window,
        rows=rows,
        max_rows=0,
        sort_by=SortBy.NOT_REVIEWED,
        columns=[DigestColumn.JOB_NAME, DigestColumn.FAILURES],
        message=MessageConfig(format=MessageFormat.MRKDWN),
    )
    assert isinstance(payload, str)
    assert "more jobs not shown" not in payload
    for row in rows:
        assert row.job_name in payload


def test_grouped_by_tier_order_and_links() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    rows = [
        _row("other-job", 5, 0, tier="other"),
        _row("rc-job", 14, 0, tier="release-checklist"),
        _row("gate-low", 10, 0, tier="gating"),
        _row("gate-high", 23, 0, tier="gating"),
    ]
    payload = build_message(
        window=window,
        rows=rows,
        max_rows=10,
        sort_by=SortBy.FAILURES,
        columns=list(DigestColumn),
        message=MessageConfig(format=MessageFormat.MRKDWN),
        tiers=["gating", "release-checklist", "other"],
    )
    assert isinstance(payload, str)
    gating_idx = payload.index("*gating*")
    rc_idx = payload.index("*release-checklist*")
    other_idx = payload.index("*other*")
    assert gating_idx < rc_idx < other_idx
    # Within gating: higher failures first (sort_by=failures)
    assert payload.index("gate-high") < payload.index("gate-low")
    assert "<https://jenkins.example/job/gate-high/1/|gate-high>" in payload
    assert "0/23 reviewed · <https://rootcoz.example/results/gate-high|rootcoz>" in payload


def test_grouped_by_tier_sorts_by_version_then_bundle_then_failures() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    rows = [
        _row("job-4.22-high", 14, 0, version="4.22", bundle="v4.22.6.rhel9-9"),
        _row("job-5.0", 3, 0, version="5.0", bundle="v5.0.0.rhel9-9"),
        _row("job-4.22-older", 2, 0, version="4.22", bundle="v4.22.5.rhel9-8"),
        _row("job-4.22-low", 1, 0, version="4.22", bundle="v4.22.6.rhel9-9"),
        _row("job-4.23", 1, 0, version="4.23", bundle="v4.23.0.rhel9-9"),
    ]
    payload = build_message(
        window=window,
        rows=rows,
        max_rows=10,
        sort_by=SortBy.FAILURES,
        columns=list(DigestColumn),
        message=MessageConfig(format=MessageFormat.MRKDWN),
    )
    assert isinstance(payload, str)
    assert payload.index("job-5.0") < payload.index("job-4.23")
    assert payload.index("job-4.23") < payload.index("job-4.22-high")
    assert payload.index("job-4.22-high") < payload.index("job-4.22-low")
    assert payload.index("job-4.22-low") < payload.index("job-4.22-older")
    assert "[v5.0.0.rhel9-9] 0/3 reviewed" in payload
    assert "[v4.22.6.rhel9-9] 0/14 reviewed" in payload


def test_columns_omit_jenkins() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    payload = build_message(
        window=window,
        rows=[_row("only", 1, 0)],
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=[DigestColumn.JOB_NAME, DigestColumn.FAILURES, DigestColumn.ROOTCOZ],
        message=MessageConfig(format=MessageFormat.MRKDWN, table_code_fence=True),
        mention="",
    )
    assert isinstance(payload, str)
    # Job name is the Jenkins link label; no separate "Jenkins" column label
    assert "Jenkins" not in payload
    assert "rootcoz" in payload


def test_plain_format_is_string() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    payload = build_message(
        window=window,
        rows=[_row("j", 1, 0)],
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=[DigestColumn.JOB_NAME, DigestColumn.FAILURES],
        message=MessageConfig(format=MessageFormat.PLAIN),
    )
    assert isinstance(payload, str)
    assert "HTML" not in payload


def test_build_message_blocks_use_table() -> None:
    """BLOCKS format uses table blocks (one per tier) instead of text sections."""
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    rows = [
        _row("gate-a", 2, 0, tier="gating", bundle="v4.22.6.rhel9-9"),
        _row("other-a", 3, 0, tier="other", bundle="v5.0.0.rhel9-9"),
    ]
    payload = build_message(
        window=window,
        rows=rows,
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=list(DEFAULT_BLOCK_COLUMNS),
        message=MessageConfig(format=MessageFormat.BLOCKS),
    )
    assert isinstance(payload, list)
    types = [b.get("type") for b in payload]
    assert "divider" not in types
    tables = [b for b in payload if b.get("type") == "table"]
    assert len(tables) == 2
    # Tier headers before tables when multiple tiers
    assert "*gating*" in str(payload)
    assert "*other*" in str(payload)
    gate_table = tables[0]
    assert gate_table["column_settings"] == [
        {"is_wrapped": True},
        {},
        {"align": "right"},
        {},
    ]
    gate_rows = gate_table["rows"]
    assert isinstance(gate_rows, list)
    header = gate_rows[0]
    assert [c["text"] for c in header] == ["Jobs (2)", "Bundle", "Reviewed (0/5)", "rootcoz"]
    job_cell = gate_rows[1][0]
    assert job_cell["type"] == "rich_text"
    link = job_cell["elements"][0]["elements"][0]
    assert link["type"] == "link"
    assert link["url"] == "https://jenkins.example/job/gate-a/1/"
    assert link["text"] == "gate-a"
    assert gate_rows[1][1]["text"] == "v4.22.6.rhel9-9"
    assert gate_rows[1][2]["text"] == "0/2"
    rootcoz_link = gate_rows[1][3]["elements"][0]["elements"][0]
    assert rootcoz_link["url"] == "https://rootcoz.example/results/gate-a"
    assert rootcoz_link["text"] == "view"


def test_build_message_includes_lanes_in_header() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    payload = build_message(
        window=window,
        rows=[_row("j", 1, 0)],
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=[DigestColumn.JOB_NAME],
        message=MessageConfig(format=MessageFormat.MRKDWN),
        tiers=["gating", "release-checklist"],
    )
    assert isinstance(payload, str)
    assert "*rootcoz gating, release-checklist weekly digest*" in payload


def test_build_message_includes_excluded_versions_in_header() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    payload = build_message(
        window=window,
        rows=[_row("j", 1, 0)],
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=[DigestColumn.JOB_NAME],
        message=MessageConfig(format=MessageFormat.MRKDWN),
        tiers=["gating"],
        excluded_versions=["4.99", "5.0"],
    )
    assert isinstance(payload, str)
    assert "(excl. 4.99, 5.0)" in payload
    empty = build_message(
        window=window,
        rows=[_row("j", 1, 0)],
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=[DigestColumn.JOB_NAME],
        message=MessageConfig(format=MessageFormat.MRKDWN),
        tiers=["gating"],
        excluded_versions=None,
    )
    assert isinstance(empty, str)
    assert "excl." not in empty


def test_rootcoz_missing_reason_rendering_across_formats() -> None:
    window = week_from_dates(date(2026, 7, 26), date(2026, 8, 1))
    exc_row = JobRow(
        job_id="jenkins:job-exc:1",
        job_name="job-exc",
        tier="gating",
        jenkins_url="https://jenkins.example/job/job-exc/1/",
        bundle="v4.22.1.rhel9-1",
        rootcoz_missing=True,
        rootcoz_missing_reason="Jenkins exception",
    )
    plain_row = JobRow(
        job_id="jenkins:job-plain:2",
        job_name="job-plain",
        tier="gating",
        jenkins_url="https://jenkins.example/job/job-plain/2/",
        bundle="v4.22.1.rhel9-1",
        rootcoz_missing=True,
        rootcoz_missing_reason="",
    )

    blocks_payload = build_message(
        window=window,
        rows=[exc_row, plain_row],
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=list(DEFAULT_BLOCK_COLUMNS),
        message=MessageConfig(format=MessageFormat.BLOCKS),
    )
    assert isinstance(blocks_payload, list)
    tables = [b for b in blocks_payload if b.get("type") == "table"]
    assert len(tables) == 1
    table_rows = tables[0]["rows"]
    assert isinstance(table_rows, list)
    rootcoz_by_job = {
        row[0]["elements"][0]["elements"][0]["text"]: row[3]["text"] for row in table_rows[1:]
    }
    assert rootcoz_by_job == {
        "job-exc": "missing (Jenkins exception)",
        "job-plain": "missing",
    }

    plain_payload = build_message(
        window=window,
        rows=[exc_row, plain_row],
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=list(DEFAULT_BLOCK_COLUMNS),
        message=MessageConfig(format=MessageFormat.PLAIN),
    )
    assert isinstance(plain_payload, str)
    assert "job-exc | missing (Jenkins exception)" in plain_payload
    assert "job-plain | missing\n" in f"{plain_payload}\n"
    assert "job-plain | missing (" not in plain_payload

    mrkdwn_payload = build_message(
        window=window,
        rows=[exc_row, plain_row],
        max_rows=10,
        sort_by=SortBy.JOB_NAME,
        columns=list(DEFAULT_BLOCK_COLUMNS),
        message=MessageConfig(format=MessageFormat.MRKDWN),
    )
    assert isinstance(mrkdwn_payload, str)
    assert (
        "<https://jenkins.example/job/job-exc/1/|job-exc> [v4.22.1.rhel9-1] "
        "missing from rootcoz (Jenkins exception)" in mrkdwn_payload
    )
    assert (
        "<https://jenkins.example/job/job-plain/2/|job-plain> [v4.22.1.rhel9-1] "
        "missing from rootcoz\n" in f"{mrkdwn_payload}\n"
    )
    assert "job-plain> [v4.22.1.rhel9-1] missing from rootcoz (" not in mrkdwn_payload
