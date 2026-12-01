"""Format digest rows into Slack payloads from API data + config templates."""

from __future__ import annotations

from rootcoz_slack_digest.models import (
    DEFAULT_BLOCK_COLUMNS,
    DEFAULT_COLUMNS,
    DigestColumn,
    JobRow,
    MessageConfig,
    MessageFormat,
    SortBy,
    WeekWindow,
)
from rootcoz_slack_digest.utils import version_sort_key


def sort_rows(rows: list[JobRow], sort_by: SortBy) -> list[JobRow]:
    """Return a new list sorted per ``sort_by``."""
    if sort_by is SortBy.FAILURES:
        return sorted(rows, key=lambda r: (-r.failure_count, r.job_name))
    if sort_by is SortBy.JOB_NAME:
        return sorted(rows, key=lambda r: r.job_name.lower())
    return sorted(rows, key=lambda r: (-r.not_reviewed, -r.failure_count, r.job_name))


def _link(label: str, url: str) -> str:
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        return label.replace("|", "/").replace("<", "").replace(">", "")
    safe_url = url.replace("|", "%7C").replace("<", "%3C").replace(">", "%3E")
    safe_label = label.replace("|", "/").replace("<", "").replace(">", "")
    return f"<{safe_url}|{safe_label}>"


def _missing_rootcoz_label(row: JobRow, *, verbose: bool = False) -> str:
    """Render the rootcoz-missing text, appending reason when present."""
    base = "missing from rootcoz" if verbose else "missing"
    if row.rootcoz_missing_reason:
        return f"{base} ({row.rootcoz_missing_reason})"
    return base


def _column_value(row: JobRow, column: DigestColumn, *, mrkdwn: bool) -> str:
    """Render one cell for a job row."""
    if column is DigestColumn.JOB_NAME:
        return row.job_name
    if column is DigestColumn.TIER:
        return row.tier
    if column is DigestColumn.TEAM:
        return row.team or "-"
    if column is DigestColumn.FAILURES:
        return str(row.failure_count)
    if column is DigestColumn.REVIEWED:
        return str(row.reviewed_count)
    if column is DigestColumn.NOT_REVIEWED:
        return str(row.not_reviewed)
    if column is DigestColumn.BUILD:
        return str(row.build_number) if row.build_number is not None else "-"
    if column is DigestColumn.BUNDLE:
        return row.bundle or "-"
    if column is DigestColumn.VERSION:
        return row.version or "-"
    if column is DigestColumn.JENKINS:
        if not row.jenkins_url:
            return "-"
        return _link("Jenkins", row.jenkins_url) if mrkdwn else row.jenkins_url
    if column is DigestColumn.ROOTCOZ:
        if row.rootcoz_missing:
            return _missing_rootcoz_label(row)
        if not row.rootcoz_url:
            return "-"
        return _link("rootcoz", row.rootcoz_url) if mrkdwn else row.rootcoz_url
    return ""


_COLUMN_HEADERS: dict[DigestColumn, str] = {
    DigestColumn.JOB_NAME: "Job",
    DigestColumn.TIER: "Lane",
    DigestColumn.TEAM: "Team",
    DigestColumn.FAILURES: "Fail",
    DigestColumn.REVIEWED: "Rev",
    DigestColumn.NOT_REVIEWED: "Open",
    DigestColumn.BUILD: "Build",
    DigestColumn.BUNDLE: "Bundle",
    DigestColumn.VERSION: "Version",
    DigestColumn.JENKINS: "Jenkins",
    DigestColumn.ROOTCOZ: "rootcoz",
}

_RIGHT_ALIGNED_COLUMNS = {
    DigestColumn.FAILURES,
    DigestColumn.REVIEWED,
    DigestColumn.NOT_REVIEWED,
}


def _row_template_vars(row: JobRow) -> dict[str, str]:
    jenkins_link = _link("Jenkins", row.jenkins_url)
    rootcoz_link = _link("rootcoz", row.rootcoz_url)
    return {
        "job_id": row.job_id,
        "job_name": row.job_name,
        "tier": row.tier,
        "team": row.team or "-",
        "failures": str(row.failure_count),
        "reviewed": str(row.reviewed_count),
        "not_reviewed": str(row.not_reviewed),
        "build": str(row.build_number) if row.build_number is not None else "-",
        "jenkins_url": row.jenkins_url,
        "rootcoz_url": row.rootcoz_url,
        "jenkins_link": jenkins_link,
        "rootcoz_link": rootcoz_link,
        "jenkins_part": f" · {jenkins_link}" if jenkins_link else "",
        "rootcoz_part": f" · {rootcoz_link}" if rootcoz_link else "",
        "created_at": row.created_at,
        "date": row.created_at[:10] if row.created_at else "",
        "version": row.version,
        "bundle": row.bundle,
    }


def _sort_tier_rows(rows: list[JobRow], sort_by: SortBy) -> list[JobRow]:
    """Sort rows within a tier: version/bundle desc, then ``sort_by``."""
    if sort_by is SortBy.JOB_NAME:
        return sorted(
            rows,
            key=lambda r: (
                version_sort_key(r.version),
                version_sort_key(r.bundle.lstrip("v")),
                r.job_name.lower(),
            ),
        )

    def _sort_key(r: JobRow) -> tuple:
        base = (version_sort_key(r.version), version_sort_key(r.bundle.lstrip("v")))
        if sort_by is SortBy.FAILURES:
            return (*base, r.failure_count)
        return (*base, r.not_reviewed)

    return sorted(rows, key=_sort_key, reverse=True)


def format_rows_text(
    rows: list[JobRow],
    columns: list[DigestColumn],
    message: MessageConfig,
    *,
    mrkdwn: bool,
    tiers: list[str] | None = None,
    sort_by: SortBy = SortBy.NOT_REVIEWED,
) -> str:
    """Render job rows grouped by tier with inline links (mrkdwn) or as a table."""
    if not rows:
        return message.empty_template if mrkdwn else message.empty_template_plain

    if mrkdwn:
        return _format_grouped_by_tier(rows, tiers, sort_by=sort_by)

    # Plain/non-mrkdwn: keep the column table
    if message.table_code_fence and columns:
        return _format_column_table(rows, columns, mrkdwn=False)

    lines = [_safe_format(message.row_template, "row", **_row_template_vars(row)) for row in rows]
    return "\n".join(lines)


def _format_grouped_by_tier(
    rows: list[JobRow],
    tiers: list[str] | None = None,
    *,
    sort_by: SortBy = SortBy.NOT_REVIEWED,
) -> str:
    """Format rows grouped by tier with inline mrkdwn links.

    Order follows ``tiers`` config when provided; unknown tiers sort after, alphabetically.
    Within each tier, sorted by version/bundle then ``sort_by``.
    """
    groups: dict[str, list[JobRow]] = {}
    for row in rows:
        groups.setdefault(row.tier, []).append(row)

    tier_order = {t: i for i, t in enumerate(tiers)} if tiers else {}
    sorted_tiers = sorted(
        groups.keys(),
        key=lambda t: (tier_order.get(t, 99), t),
    )

    sections: list[str] = []
    for tier in sorted_tiers:
        tier_rows = _sort_tier_rows(groups[tier], sort_by)
        lines = [f"*{tier}*"] if len(sorted_tiers) > 1 else []
        for row in tier_rows:
            if row.jenkins_url:
                name_part = _link(row.job_name, row.jenkins_url)
            else:
                name_part = f"*{row.job_name}*"

            bundle_part = f" [{row.bundle}]" if row.bundle else ""
            if row.rootcoz_missing:
                reviewed = _missing_rootcoz_label(row, verbose=True)
            else:
                reviewed = f"{row.reviewed_count}/{row.failure_count} reviewed"
            parts = [f"• {name_part}{bundle_part} {reviewed}"]
            if row.rootcoz_url and not row.rootcoz_missing:
                parts.append(_link("rootcoz", row.rootcoz_url))

            lines.append(" · ".join(parts))
        sections.append("\n".join(lines))

    return "\n\n".join(sections)


def _link_cell(url: str, text: str) -> dict[str, object]:
    """Build a rich_text table cell with a single link (http/https only)."""
    if not url.startswith(("http://", "https://")):
        return {"type": "raw_text", "text": text}
    safe_text = text.replace("|", "/").replace("<", "").replace(">", "")
    return {
        "type": "rich_text",
        "elements": [
            {
                "type": "rich_text_section",
                "elements": [{"type": "link", "url": url, "text": safe_text}],
            }
        ],
    }


def _column_setting(column: DigestColumn) -> dict[str, object]:
    if column is DigestColumn.JOB_NAME:
        return {"is_wrapped": True}
    if column in _RIGHT_ALIGNED_COLUMNS:
        return {"align": "right"}
    return {}


def _header_cell(
    column: DigestColumn,
    *,
    total_jobs: int,
    total_reviewed: int,
    total_failures: int,
) -> dict[str, object]:
    if column is DigestColumn.JOB_NAME:
        text = f"Jobs ({total_jobs})"
    elif column is DigestColumn.REVIEWED:
        text = f"Reviewed ({total_reviewed}/{total_failures})"
    elif column is DigestColumn.BUNDLE:
        text = "Bundle"
    else:
        text = _COLUMN_HEADERS[column]
    return {"type": "raw_text", "text": text}


def _data_cell(row: JobRow, column: DigestColumn) -> dict[str, object]:
    if column is DigestColumn.JOB_NAME:
        if row.jenkins_url:
            return _link_cell(row.jenkins_url, row.job_name)
        return {"type": "raw_text", "text": row.job_name}
    if column is DigestColumn.JENKINS:
        if row.jenkins_url:
            return _link_cell(row.jenkins_url, "Jenkins")
        return {"type": "raw_text", "text": "-"}
    if column is DigestColumn.ROOTCOZ:
        if row.rootcoz_missing:
            return {"type": "raw_text", "text": _missing_rootcoz_label(row)}
        if row.rootcoz_url:
            return _link_cell(row.rootcoz_url, "view")
        return {"type": "raw_text", "text": "-"}
    if column is DigestColumn.REVIEWED:
        if row.rootcoz_missing:
            return {"type": "raw_text", "text": "-"}
        return {
            "type": "raw_text",
            "text": f"{row.reviewed_count}/{row.failure_count}",
        }
    text = _column_value(row, column, mrkdwn=False) or "-"
    return {"type": "raw_text", "text": text}


def _build_table_blocks(
    rows: list[JobRow],
    tiers: list[str] | None = None,
    columns: list[DigestColumn] | None = None,
    *,
    sort_by: SortBy = SortBy.NOT_REVIEWED,
    total_jobs: int = 0,
    total_reviewed: int = 0,
    total_failures: int = 0,
) -> list[dict[str, object]]:
    """Build Slack table blocks grouped by tier with links."""
    cols = list(columns) if columns is not None else list(DEFAULT_BLOCK_COLUMNS)
    groups: dict[str, list[JobRow]] = {}
    for row in rows:
        groups.setdefault(row.tier, []).append(row)

    tier_order = {t: i for i, t in enumerate(tiers)} if tiers else {}
    sorted_tiers = sorted(
        groups.keys(),
        key=lambda t: (tier_order.get(t, 99), t),
    )

    blocks: list[dict[str, object]] = []
    show_tier_header = len(sorted_tiers) > 1

    for tier in sorted_tiers:
        tier_rows = _sort_tier_rows(groups[tier], sort_by)

        if show_tier_header:
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"*{tier}*"},
                }
            )

        header_row = [
            _header_cell(
                col,
                total_jobs=total_jobs,
                total_reviewed=total_reviewed,
                total_failures=total_failures,
            )
            for col in cols
        ]
        data_rows = [[_data_cell(row, col) for col in cols] for row in tier_rows]

        table_block: dict[str, object] = {
            "type": "table",
            "column_settings": [_column_setting(col) for col in cols],
            "rows": [header_row] + data_rows,
        }
        blocks.append(table_block)

    return blocks


def _format_column_table(
    rows: list[JobRow],
    columns: list[DigestColumn],
    *,
    mrkdwn: bool,
) -> str:
    """Build a simple aligned table for plain (non-mrkdwn) output."""
    link_cols = {DigestColumn.JENKINS, DigestColumn.ROOTCOZ}
    text_cols = [c for c in columns if c not in link_cols]
    if not text_cols:
        text_cols = [c for c in columns]

    headers = [_COLUMN_HEADERS[c] for c in text_cols]
    widths = [max(len(h), 5) for h in headers]
    for row in rows:
        for i, col in enumerate(text_cols):
            widths[i] = max(widths[i], len(_column_value(row, col, mrkdwn=False)))

    def fmt_line(cells: list[str]) -> str:
        parts = [cell[: widths[i]].ljust(widths[i]) for i, cell in enumerate(cells)]
        return " ".join(parts)

    body_lines = [fmt_line(headers), fmt_line(["-" * w for w in widths])]
    for row in rows:
        body_lines.append(fmt_line([_column_value(row, c, mrkdwn=False) for c in text_cols]))

    if not mrkdwn:
        # Append raw URLs for link columns (only if any link columns selected)
        link_selected = [col for col in columns if col in link_cols]
        if link_selected:
            extra: list[str] = []
            for row in rows:
                bits = [row.job_name]
                for col in columns:
                    if col in link_cols:
                        bits.append(_column_value(row, col, mrkdwn=False))
                extra.append(" | ".join(bits))
            return "\n".join(body_lines + extra)
        return "\n".join(body_lines)

    fenced = "```\n" + "\n".join(body_lines) + "\n```"
    return fenced


def _safe_format(template: str, template_name: str, **kwargs: object) -> str:
    """Format a template string with clear error on unknown placeholders."""
    try:
        return template.format(**kwargs)
    except KeyError as exc:
        allowed = ", ".join(sorted(str(k) for k in kwargs))
        msg = f"{template_name} template has unknown placeholder {exc}; allowed: {allowed}"
        raise ValueError(msg) from exc


def build_message(
    *,
    window: WeekWindow,
    rows: list[JobRow],
    max_rows: int,
    sort_by: SortBy,
    columns: list[DigestColumn],
    message: MessageConfig,
    mention: str = "",
    tiers: list[str] | None = None,
    excluded_versions: list[str] | None = None,
) -> list[dict[str, object]] | str:
    """Build Slack blocks or a single text body from rootcoz API rows.

    Returns Block Kit list for ``blocks`` format, otherwise a string.
    """
    ordered = sort_rows(rows, sort_by)
    total_failures = sum(r.failure_count for r in ordered)
    total_reviewed = sum(r.reviewed_count for r in ordered)
    total_jobs = len(ordered)
    shown = ordered[:max_rows] if max_rows > 0 else ordered
    omitted = max(len(ordered) - len(shown), 0)

    mention_suffix = ""
    if message.include_mentions and mention:
        mention_suffix = f" — {mention}"

    lanes = ", ".join(tiers) if tiers else ""
    excl_display = f" (excl. {', '.join(excluded_versions)})" if excluded_versions else ""
    header = _safe_format(
        message.header_template,
        "header",
        week_label=window.label,
        mention_suffix=mention_suffix,
        mention=mention,
        lanes=lanes,
        excluded_versions=excl_display,
    )
    totals = _safe_format(
        message.totals_template,
        "totals",
        total_jobs=total_jobs,
        total_failures=total_failures,
        total_reviewed=total_reviewed,
        week_label=window.label,
    )
    omitted_text = ""
    if omitted:
        omitted_text = _safe_format(message.omitted_template, "omitted", omitted=omitted)

    if message.format is MessageFormat.BLOCKS:
        # DigestConfig still defaults to DEFAULT_COLUMNS (plain-era list). When
        # callers have not customized columns, keep the classic blocks layout.
        block_columns = list(DEFAULT_BLOCK_COLUMNS) if columns == list(DEFAULT_COLUMNS) else columns
        table_blocks = _build_table_blocks(
            shown,
            tiers,
            block_columns,
            sort_by=sort_by,
            total_jobs=total_jobs,
            total_reviewed=total_reviewed,
            total_failures=total_failures,
        )

        blocks: list[dict[str, object]] = [
            {"type": "section", "text": {"type": "mrkdwn", "text": header}},
        ]

        blocks.extend(table_blocks)

        if omitted_text:
            blocks.append(
                {
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": omitted_text}],
                }
            )
        return blocks

    mrkdwn = message.format is not MessageFormat.PLAIN
    body = format_rows_text(shown, columns, message, mrkdwn=mrkdwn, tiers=tiers, sort_by=sort_by)
    parts = [header, totals, body]
    if omitted_text:
        parts.append(omitted_text)
    return "\n\n".join(parts)


# Back-compat name used by older call sites / tests
def build_blocks(
    *,
    window: WeekWindow,
    rows: list[JobRow],
    max_rows: int,
    sort_by: SortBy,
    mention: str = "",
    columns: list[DigestColumn] | None = None,
    message: MessageConfig | None = None,
    tiers: list[str] | None = None,
    excluded_versions: list[str] | None = None,
) -> list[dict[str, object]]:
    """Build Block Kit only (forces ``message.format = blocks``)."""
    msg = message or MessageConfig()
    msg = msg.model_copy(update={"format": MessageFormat.BLOCKS})
    result = build_message(
        window=window,
        rows=rows,
        max_rows=max_rows,
        sort_by=sort_by,
        columns=columns or list(DEFAULT_COLUMNS),
        message=msg,
        mention=mention,
        tiers=tiers,
        excluded_versions=excluded_versions,
    )
    assert isinstance(result, list)
    return result


def blocks_to_fallback_text(blocks: list[dict[str, object]]) -> str:
    """Plain-text fallback for notifications / webhook top-level text."""
    parts: list[str] = []
    for block in blocks:
        text = block.get("text")
        if isinstance(text, dict) and "text" in text:
            parts.append(str(text["text"]))
        caption = block.get("caption")
        if isinstance(caption, str) and caption.strip():
            parts.append(caption)
        elements = block.get("elements")
        if isinstance(elements, list):
            for el in elements:
                if isinstance(el, dict) and "text" in el:
                    parts.append(str(el["text"]))
    return "\n".join(parts) if parts else "weekly digest"


def payload_fallback_text(payload: list[dict[str, object]] | str) -> str:
    """Fallback text for either blocks or string payloads."""
    if isinstance(payload, str):
        return payload
    return blocks_to_fallback_text(payload)


COMMENT_JENKINS_DOWN = "_⚠️ Jenkins miss-check skipped (Jenkins unreachable)._"
COMMENT_BOTH_DOWN = "_⚠️ rootcoz and Jenkins unavailable — no digest data._"


def comment_rootcoz_down(scopes: list[str] | None = None) -> str:
    """Slack note when digest rows come from Jenkins only."""
    label = ", ".join(scopes) if scopes else "gating"
    return f"_⚠️ rootcoz unavailable — showing Jenkins {label} failures only._"


def format_unmapped_teams_text(displays: list[str]) -> str:
    """Short note when Jenkins teams are not in ``team_map``."""
    if not displays:
        return ""
    uniq = sorted({d for d in displays if d})
    cleaned = [d.replace("|", "/").replace("<", "").replace(">", "") for d in uniq[:10]]
    shown = ", ".join(cleaned)
    extra = f" (+{len(uniq) - 10} more)" if len(uniq) > 10 else ""
    return f"_⚠️ Unmapped Jenkins team(s): {shown}{extra}. Update jenkins.team_map._"


def append_slack_comment(
    payload: list[dict[str, object]] | str,
    text: str,
) -> list[dict[str, object]] | str:
    """Append a mrkdwn comment/section to a Slack payload."""
    if not text:
        return payload
    if isinstance(payload, list):
        return [
            *payload,
            {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        ]
    return f"{payload}\n\n{text}" if payload else text


def both_down_payload(*, week_label: str, mention_suffix: str = "") -> list[dict[str, object]]:
    """Minimal Slack payload when neither rootcoz nor Jenkins is available."""
    header = f"*rootcoz weekly digest* — {week_label}{mention_suffix}"
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": header}},
        {"type": "section", "text": {"type": "mrkdwn", "text": COMMENT_BOTH_DOWN}},
    ]
