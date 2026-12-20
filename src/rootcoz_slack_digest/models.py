"""Immutable domain models and configuration."""

from __future__ import annotations

import tomllib
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class SortBy(StrEnum):
    """How to order job rows in the digest."""

    NOT_REVIEWED = "not_reviewed"
    FAILURES = "failures"
    JOB_NAME = "job_name"


class DigestColumn(StrEnum):
    """Allowed Slack message columns (order comes from config list)."""

    JOB_NAME = "job_name"
    TIER = "tier"
    TEAM = "team"
    FAILURES = "failures"
    REVIEWED = "reviewed"
    NOT_REVIEWED = "not_reviewed"
    JENKINS = "jenkins"
    ROOTCOZ = "rootcoz"
    BUILD = "build"
    BUNDLE = "bundle"
    VERSION = "version"


class MessageFormat(StrEnum):
    """How the digest is rendered for Slack."""

    BLOCKS = "blocks"
    MRKDWN = "mrkdwn"
    PLAIN = "plain"


DEFAULT_COLUMNS: list[DigestColumn] = [
    DigestColumn.JOB_NAME,
    DigestColumn.TIER,
    DigestColumn.FAILURES,
    DigestColumn.REVIEWED,
    DigestColumn.JENKINS,
    DigestColumn.ROOTCOZ,
]

# Default Block Kit table layout (Job / Bundle / Reviewed / rootcoz).
DEFAULT_BLOCK_COLUMNS: list[DigestColumn] = [
    DigestColumn.JOB_NAME,
    DigestColumn.BUNDLE,
    DigestColumn.REVIEWED,
    DigestColumn.ROOTCOZ,
]


class WeekWindow(BaseModel):
    """Inclusive Sun–Sat UTC week window."""

    model_config = ConfigDict(frozen=True)

    date_from: date
    date_to: date

    @property
    def label(self) -> str:
        """Human-readable week range."""
        return f"{self.date_from.strftime('%b %d')} – {self.date_to.strftime('%b %d, %Y')}"


class JobRow(BaseModel):
    """One job line in the Slack digest table."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    job_name: str
    tier: str = "other"
    team: str = ""
    failure_count: int = 0
    reviewed_count: int = 0
    build_number: int | None = None
    jenkins_url: str = ""
    rootcoz_url: str = ""
    created_at: str = ""
    version: str = ""
    bundle: str = ""
    # Jenkins miss-check: show rootcoz column as ``missing`` (same digest table).
    rootcoz_missing: bool = False
    rootcoz_missing_reason: str = ""

    @property
    def not_reviewed(self) -> int:
        """Failures still waiting on review."""
        return max(self.failure_count - self.reviewed_count, 0)


class ScheduleConfig(BaseModel):
    """When the digest should run (CronJob must match ``cron``)."""

    model_config = ConfigDict(frozen=True)

    cron: str = "0 13 * * 0"
    timezone: str = "UTC"
    # sunday → last complete Sun–Sat; monday → last complete Mon–Sun.
    week_start: str = "sunday"


class DigestConfig(BaseModel):
    """Digest behaviour from config.toml ``[digest]``."""

    model_config = ConfigDict(frozen=True)

    max_rows: int = Field(default=0, ge=0)  # 0 = no limit
    sort_by: SortBy = SortBy.NOT_REVIEWED
    # Passed as API ``label`` query params (OR'd — one request per label).
    # Rootcoz ANDs multiple labels in a single request, which would return 0 rows
    # for typical multi-tier lists. Default Slack digest is gating only.
    tiers: list[str] = Field(default_factory=lambda: ["gating"])
    columns: list[DigestColumn] = Field(default_factory=lambda: list(DEFAULT_COLUMNS))
    # Passed as API ``exclude_label`` query params (metadata labels).
    exclude_labels: list[str] = Field(default_factory=list)
    # Client-side filter: drop jobs whose name contains any of these substrings.
    exclude_job_patterns: list[str] = Field(default_factory=list)
    # Client-side filter: drop jobs whose metadata.version is in this list.
    exclude_versions: list[str] = Field(default_factory=list)
    # Client-side filter: only include jobs whose tags contain at least one value.
    # Empty = no filter (all jobs).
    include_tags: list[str] = Field(default_factory=list)
    # Optional JSON file (or DIGEST_STATE_FILE env) to track sent digests per (week, team).
    state_file: str = ""

    @field_validator("columns", mode="before")
    @classmethod
    def _normalize_columns(cls, value: Any) -> Any:
        if value is None or value == []:
            return list(DEFAULT_COLUMNS)
        return value

    @field_validator("exclude_versions", mode="after")
    @classmethod
    def _normalize_exclude_versions(cls, value: list[str]) -> list[str]:
        return [cleaned for v in value if (cleaned := v.strip())]


class MessageConfig(BaseModel):
    """Slack message layout templates (API data only — no external HTML reports)."""

    model_config = ConfigDict(frozen=True)

    format: MessageFormat = MessageFormat.BLOCKS
    include_mentions: bool = True
    header_template: str = (
        "*rootcoz {lanes} weekly digest* — {week_label}{excluded_versions}{mention_suffix}"
    )
    totals_template: str = "Jobs: *{total_jobs}* · Reviewed: *{total_reviewed}/{total_failures}*"
    row_template: str = (
        "• *{job_name}* ({tier}) — fail {failures} / rev {reviewed}{jenkins_part}{rootcoz_part}"
    )
    omitted_template: str = "_+{omitted} more jobs not shown (raise digest.max_rows)._"
    table_code_fence: bool = True
    celebration_reviewed_template: str = (
        "🎉 *rootcoz {lanes} weekly digest* — {week_label}{excluded_versions}{mention_suffix}\n\n"
        "✅ All *{total_jobs}* {lanes} jobs (*{total_failures}* failures) "
        "for *{team}* have been reviewed! 👏"
    )
    celebration_no_failures_template: str = (
        "🎉 *rootcoz {lanes} weekly digest* — {week_label}{excluded_versions}{mention_suffix}\n\n"
        "✅ Zero {lanes} failures for *{team}* this week! 🚀"
    )
    empty_template: str = "_No completed jobs with failures in this window._"
    empty_template_plain: str = "No completed jobs with failures in this window."
    email_subject_template: str = "rootcoz {lanes} weekly digest — {week_label} — {team}"
    email_body_title: str = "rootcoz weekly digest"
    email_celebration_reviewed_template: str = (
        "All <strong>{total_jobs}</strong> {lanes} jobs "
        "(<strong>{total_failures}</strong> failures) for "
        "<strong>{team}</strong> have been reviewed! 👏"
    )
    email_celebration_no_failures_template: str = (
        "Zero {lanes} failures for <strong>{team}</strong> this week! 🚀"
    )


class FieldMapConfig(BaseModel):
    """Map logical field names → JSON dot-paths in the API response."""

    model_config = ConfigDict(frozen=True)

    job_id: str = "job_id"
    job_name: str = "job_name"
    team: str = "metadata.team"
    version: str = "metadata.version"
    tier: str = "metadata.labels"
    failures: str = "failure_count"
    reviewed: str = "reviewed_count"
    build: str = "build_number"
    jenkins: str = "jenkins_url"
    rootcoz: str = "{url}/results/{job_id}"
    created_at: str = "created_at"
    tags: str = "tags"  # raw tags array path
    bundle_pattern: str = r"v\d+\.\d+\."


class TierLabelsConfig(BaseModel):
    """Map API label values → display tier names. Unmatched → ``default_tier``."""

    model_config = ConfigDict(frozen=True)

    labels: dict[str, str] = Field(
        default_factory=lambda: {
            "gating": "gating",
            "release-checklist": "release-checklist",
        }
    )
    default_tier: str = "other"

    @model_validator(mode="before")
    @classmethod
    def _wrap_flat_labels(cls, value: Any) -> Any:
        """Accept flat TOML ``[rootcoz.tier_labels] key = value`` as ``labels``."""
        if isinstance(value, dict) and "labels" not in value:
            known = {"default_tier"}
            labels = {k: v for k, v in value.items() if k not in known}
            wrapped: dict[str, Any] = {"labels": labels}
            if "default_tier" in value:
                wrapped["default_tier"] = value["default_tier"]
            return wrapped
        return value

    @field_validator("labels", mode="before")
    @classmethod
    def _normalize(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return {"gating": "gating", "release-checklist": "release-checklist"}
        return value


class RootcozConfig(BaseModel):
    """Rootcoz connection + API mapping settings."""

    model_config = ConfigDict(frozen=True)

    url: str = ""
    api_key: str = ""
    verify_ssl: bool = True
    timeout: int = 60
    endpoint: str = "/api/dashboard/filtered"
    params: dict[str, str] = Field(
        default_factory=lambda: {
            "review_status": "not_reviewed",
            "limit": "0",
        }
    )
    field_map: FieldMapConfig = Field(default_factory=FieldMapConfig)
    tier_labels: TierLabelsConfig = Field(default_factory=TierLabelsConfig)


class SlackConfig(BaseModel):
    """Slack posting settings."""

    model_config = ConfigDict(frozen=True)

    mode: Literal["webhook", "bot"] = "bot"
    webhook_url: str = ""
    bot_token: str = ""
    api_base_url: str = "https://slack.com/api"
    timeout: int = 30


class SlackTargetConfig(BaseModel):
    """Slack delivery config for a target."""

    model_config = ConfigDict(frozen=True)

    channel: str
    usergroup: str = ""


class EmailTargetConfig(BaseModel):
    """Email delivery config for a target."""

    model_config = ConfigDict(frozen=True)

    recipients: list[str]
    cc: list[str] = Field(default_factory=list)


class Target(BaseModel):
    """One team routing entry with optional Slack and email delivery."""

    model_config = ConfigDict(frozen=True)

    team: str
    slack: SlackTargetConfig | None = None
    email: EmailTargetConfig | None = None

    @model_validator(mode="after")
    def _require_delivery(self) -> Target:
        if self.slack is None and self.email is None:
            msg = f"Target for team {self.team!r} must have slack and/or email"
            raise ValueError(msg)
        return self


class EmailConfig(BaseModel):
    """SMTP email settings."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    smtp_host: str = "smtp.example.com"
    smtp_port: int = 25
    from_address: str = "digest@example.com"
    use_tls: bool = True
    smtp_username: str = ""
    smtp_password: str = ""
    timeout: int = 30


class JenkinsMissCheckConfig(BaseModel):
    """Pre-send Jenkins reconciliation / rootcoz-down fallback for Slack."""

    model_config = ConfigDict(frozen=True)

    enabled: bool = False
    # Digest tiers / lanes to reconcile (v1 default: gating only).
    scopes: list[str] = Field(default_factory=lambda: ["gating"])
    # Path under Jenkins base URL (use REPLACE_ in committed examples).
    view_path: str = "/view/REPLACE_VIEW/"
    # Only these Jenkins build results (non-success). Empty = any non-SUCCESS.
    build_results: list[str] = Field(default_factory=lambda: ["FAILURE", "UNSTABLE"])
    # JOB_METADATA.labels must include all of these (e.g. gate).
    require_labels: list[str] = Field(default_factory=lambda: ["gate"])
    # Job name must contain this substring (case-insensitive), e.g. "gating".
    require_name_substring: str = "gating"
    attach_to_slack: bool = True
    fallback_when_rootcoz_down: bool = True
    max_miss_rows: int = Field(default=30, ge=1)
    # Jenkins string parameter holding JSON job metadata (includes ``team``).
    job_metadata_param: str = "JOB_METADATA"
    # Build parameter for CNV bundle version string.
    bundle_param: str = "DATA_BUNDLE_VERSION"
    # Regex for rootcoz result URLs in descriptions / build text.
    rootcoz_link_regex: str = r"https?://[^\s\"'<>]+/results/[^\s\"'<>]+"
    # When non-empty, only these netlocs are accepted for extracted rootcoz links.
    # apply_env_overrides fills this from ROOTCOZ_URL when empty.
    allowed_rootcoz_hosts: list[str] = Field(default_factory=list)


class JenkinsConfig(BaseModel):
    """Jenkins connection + miss-check settings (credentials via env)."""

    model_config = ConfigDict(frozen=True)

    url: str = ""
    user: str = ""
    token: str = ""
    verify_ssl: bool = True
    timeout: int = 60
    miss_check: JenkinsMissCheckConfig = Field(default_factory=JenkinsMissCheckConfig)
    # Jenkins JOB_METADATA.team display name → rootcoz / TARGETS team slug.
    team_map: dict[str, str] = Field(default_factory=dict)


class AppConfig(BaseModel):
    """Full application config loaded from TOML + env overlays."""

    model_config = ConfigDict(frozen=True)

    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    digest: DigestConfig = Field(default_factory=DigestConfig)
    message: MessageConfig = Field(default_factory=MessageConfig)
    rootcoz: RootcozConfig = Field(default_factory=RootcozConfig)
    slack: SlackConfig = Field(default_factory=SlackConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    jenkins: JenkinsConfig = Field(default_factory=JenkinsConfig)


def load_config(path: Path | None) -> AppConfig:
    """Load config from TOML. Missing file yields defaults."""
    if path is None or not path.is_file():
        return AppConfig()
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    return AppConfig.model_validate(raw)
