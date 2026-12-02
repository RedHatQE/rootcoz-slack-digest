"""HTTP client for rootcoz reports APIs."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from rootcoz_slack_digest.field_resolver import extract_tier, resolve_path, resolve_template
from rootcoz_slack_digest.models import JobRow, RootcozConfig, WeekWindow

logger = logging.getLogger(__name__)


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value) if value is not None else default
    except TypeError, ValueError:
        return default


class RootcozClient:
    """Authenticate and fetch job data from rootcoz."""

    def __init__(
        self,
        config: RootcozConfig,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        if not config.url:
            msg = "rootcoz.url is required (or ROOTCOZ_URL)"
            raise ValueError(msg)
        if not config.api_key:
            msg = "rootcoz.api_key is required (or ROOTCOZ_API_KEY)"
            raise ValueError(msg)
        self._config = config
        if "test_result" in self._config.params:
            logger.warning(
                "Ignoring configured rootcoz.params.test_result=%r; "
                "test_result is managed automatically by RootcozClient",
                self._config.params["test_result"],
            )
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=config.url.rstrip("/"),
            headers={"Authorization": f"Bearer {config.api_key}"},
            verify=config.verify_ssl,
            timeout=float(config.timeout),
        )

    def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> RootcozClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _query_params(
        self,
        window: WeekWindow,
        *,
        team: str = "",
        labels: list[str] | None = None,
        exclude_labels: list[str] | None = None,
        include_review_status: bool = True,
        only_with_failures: bool = False,
    ) -> list[tuple[str, str]]:
        """Build API query params for a week window."""
        params: list[tuple[str, str]] = []
        for k, v in self._config.params.items():
            if not include_review_status and k == "review_status":
                continue
            # Always client-managed via only_with_failures (has_failures or omit, no duplicates).
            if k == "test_result":
                continue
            params.append((k, str(v)))
        if only_with_failures:
            params.append(("test_result", "has_failures"))
        params.append(("date_from", window.date_from.isoformat()))
        params.append(("date_to", window.date_to.isoformat()))
        if team:
            params.append(("team", team))
        if labels:
            for label in labels:
                params.append(("label", label))
        if exclude_labels:
            for el in exclude_labels:
                params.append(("exclude_label", el))
        return params

    def _parse_job_rows(
        self,
        payload: Any,
        *,
        exclude_versions: list[str] | None = None,
        include_tags: list[str] | None = None,
        only_with_failures: bool = False,
    ) -> list[JobRow]:
        """Parse API JSON into JobRow list."""
        if not isinstance(payload, (list, dict)):
            logger.warning("Unexpected API response type: %s", type(payload).__name__)
            return []
        if not isinstance(payload, list):
            payload = payload.get("jobs") or payload.get("results") or []

        fm = self._config.field_map
        config_vars = {"url": self._config.url.rstrip("/")}
        excluded_versions = (
            {v.strip() for v in exclude_versions if v.strip()} if exclude_versions else set()
        )
        rows: list[JobRow] = []
        skipped_zero_failures = 0
        for job in payload:
            if not isinstance(job, dict):
                continue
            job_id = str(resolve_path(job, fm.job_id) or "")
            job_name = str(resolve_path(job, fm.job_name) or job_id)
            team_val = str(resolve_path(job, fm.team) or "")
            version = str(resolve_path(job, fm.version) or "")

            # Check version exclusions
            if excluded_versions and version.strip() in excluded_versions:
                continue

            tier_raw = resolve_path(job, fm.tier)
            tier = extract_tier(
                tier_raw,
                self._config.tier_labels.labels,
                self._config.tier_labels.default_tier,
            )

            build_raw = resolve_path(job, fm.build)
            try:
                build_int = int(build_raw) if build_raw is not None else None
            except TypeError, ValueError:
                build_int = None

            failures = _safe_int(resolve_path(job, fm.failures))
            if only_with_failures and failures <= 0:
                skipped_zero_failures += 1
                continue
            reviewed = _safe_int(resolve_path(job, fm.reviewed))
            created_at = str(resolve_path(job, fm.created_at) or "")

            resolved_fields = {
                "job_id": job_id,
                "job_name": job_name,
                "build": str(build_int or ""),
            }

            if "{" in fm.jenkins:
                jenkins_url = resolve_template(fm.jenkins, resolved_fields, config_vars)
            else:
                jenkins_url = str(resolve_path(job, fm.jenkins) or "")

            if "{" in fm.rootcoz:
                rootcoz_url = resolve_template(fm.rootcoz, resolved_fields, config_vars)
            else:
                rootcoz_url = str(resolve_path(job, fm.rootcoz) or "")

            # Extract bundle version from tags (e.g., "v4.22.6.rhel9-9")
            raw_tags = resolve_path(job, fm.tags)
            # Include only jobs with at least one matching tag
            if include_tags:
                job_tags = [str(t) for t in (raw_tags or [])]
                if not any(it in tag for it in include_tags for tag in job_tags):
                    continue
            bundle = ""
            if isinstance(raw_tags, list):
                for tag in raw_tags:
                    tag_str = str(tag)
                    if re.match(fm.bundle_pattern, tag_str):
                        bundle = tag_str
                        break

            rows.append(
                JobRow(
                    job_id=job_id,
                    job_name=job_name,
                    tier=tier,
                    team=team_val,
                    failure_count=failures,
                    reviewed_count=reviewed,
                    build_number=build_int,
                    jenkins_url=jenkins_url,
                    rootcoz_url=rootcoz_url,
                    created_at=created_at,
                    version=version,
                    bundle=bundle,
                )
            )
        if skipped_zero_failures > 0:
            logger.debug("Skipped %d zero-failure rootcoz job(s)", skipped_zero_failures)
        return rows

    def _fetch_filtered_rows(
        self,
        window: WeekWindow,
        *,
        team: str = "",
        labels: list[str] | None = None,
        exclude_labels: list[str] | None = None,
        exclude_versions: list[str] | None = None,
        include_tags: list[str] | None = None,
        include_review_status: bool,
        only_with_failures: bool,
    ) -> list[JobRow]:
        """One API request; ``labels`` sent as repeated ``label`` params (AND on server)."""
        params = self._query_params(
            window,
            team=team,
            labels=labels,
            exclude_labels=exclude_labels,
            include_review_status=include_review_status,
            only_with_failures=only_with_failures,
        )
        resp = self._client.get(self._config.endpoint, params=tuple(params))
        resp.raise_for_status()
        return self._parse_job_rows(
            resp.json(),
            exclude_versions=exclude_versions,
            include_tags=include_tags,
            only_with_failures=only_with_failures,
        )

    def _fetch_rows_for_labels(
        self,
        window: WeekWindow,
        *,
        team: str = "",
        labels: list[str] | None = None,
        exclude_labels: list[str] | None = None,
        exclude_versions: list[str] | None = None,
        include_tags: list[str] | None = None,
        include_review_status: bool,
        only_with_failures: bool,
    ) -> list[JobRow]:
        """Fetch jobs for labels with OR semantics.

        Rootcoz treats multiple ``label`` query params as AND (job must have every
        label). Digest tiers are meant as a union, so we query each label separately
        and merge by ``(job_id, build_number)``.
        """
        if not labels or len(labels) == 1:
            rows = self._fetch_filtered_rows(
                window,
                team=team,
                labels=labels or None,
                exclude_labels=exclude_labels,
                exclude_versions=exclude_versions,
                include_tags=include_tags,
                include_review_status=include_review_status,
                only_with_failures=only_with_failures,
            )
        else:
            merged: dict[tuple[str, int | None], JobRow] = {}
            for label in labels:
                for row in self._fetch_filtered_rows(
                    window,
                    team=team,
                    labels=[label],
                    exclude_labels=exclude_labels,
                    exclude_versions=exclude_versions,
                    include_tags=include_tags,
                    include_review_status=include_review_status,
                    only_with_failures=only_with_failures,
                ):
                    merged[(row.job_id, row.build_number)] = row
            rows = list(merged.values())
        logger.info(
            "Fetched %d jobs from rootcoz (%s) team=%r labels=%s "
            "review_status=%s only_with_failures=%s",
            len(rows),
            self._config.endpoint,
            team,
            labels,
            include_review_status,
            only_with_failures,
        )
        return rows

    def fetch_job_rows(
        self,
        window: WeekWindow,
        *,
        team: str = "",
        labels: list[str] | None = None,
        exclude_labels: list[str] | None = None,
        exclude_versions: list[str] | None = None,
        include_tags: list[str] | None = None,
    ) -> list[JobRow]:
        """Fetch digest jobs with ``failure_count > 0``.

        Server-side API query params filter by date, team, labels,
        ``review_status``, and ``test_result=has_failures``; ``failure_count > 0``
        is also enforced client-side as defense-in-depth for pre-upgrade servers
        (alongside ``exclude_versions`` and ``include_tags``).
        Multiple ``labels`` are OR'd (one request per label, then merged).
        """
        return self._fetch_rows_for_labels(
            window,
            team=team,
            labels=labels,
            exclude_labels=exclude_labels,
            exclude_versions=exclude_versions,
            include_tags=include_tags,
            include_review_status=True,
            only_with_failures=True,
        )

    def fetch_all_jobs(
        self,
        window: WeekWindow,
        *,
        team: str = "",
        labels: list[str] | None = None,
        exclude_labels: list[str] | None = None,
        exclude_versions: list[str] | None = None,
        include_tags: list[str] | None = None,
        only_with_failures: bool = False,
    ) -> list[JobRow]:
        """Fetch all jobs (reviewed + unreviewed) for celebration / inventory.

        Defaults to ``only_with_failures=False`` so Jenkins miss-check presence
        inventory omits ``test_result`` and retains zero-failure
        (``failure_count <= 0``) builds. Pass ``only_with_failures=True`` (e.g.
        for celebration lookups) to send server-side ``test_result=has_failures``
        with client-side ``failure_count > 0`` defense-in-depth.
        Multiple ``labels`` are OR'd (one request per label, then merged).
        """
        return self._fetch_rows_for_labels(
            window,
            team=team,
            labels=labels,
            exclude_labels=exclude_labels,
            exclude_versions=exclude_versions,
            include_tags=include_tags,
            include_review_status=False,
            only_with_failures=only_with_failures,
        )
