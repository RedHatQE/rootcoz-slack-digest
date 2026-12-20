"""Post messages to Slack (Block Kit or plain/mrkdwn text)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from rootcoz_slack_digest.models import SlackConfig
from rootcoz_slack_digest.slack_format import payload_fallback_text

logger = logging.getLogger(__name__)


class SlackClient:
    """Send digests via bot token or incoming webhook."""

    def __init__(
        self,
        config: SlackConfig,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        self._config = config
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=float(config.timeout))
        self._history_cache: dict[tuple[str, float | None], tuple[set[str], bool]] = {}
        self._posted_ids: dict[str, set[str]] = {}

    def close(self) -> None:
        """Close the owned HTTP client."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> SlackClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def post(
        self,
        payload: list[dict[str, object]] | str,
        channel: str | None = None,
    ) -> None:
        """Post blocks or text using configured mode."""
        text = payload_fallback_text(payload)
        blocks = payload if isinstance(payload, list) else None
        if self._config.mode == "webhook":
            self._post_webhook(text, blocks)
            return
        self._post_chat(text, blocks, channel=channel)

    def post_blocks(self, blocks: list[dict[str, object]], channel: str | None = None) -> None:
        """Backward-compatible alias for ``post`` with Block Kit."""
        self.post(blocks, channel=channel)

    def _post_webhook(self, text: str, blocks: list[dict[str, object]] | None) -> None:
        if not self._config.webhook_url:
            msg = "slack.webhook_url (or SLACK_WEBHOOK_URL) is required for webhook mode"
            raise ValueError(msg)
        body: dict[str, Any] = {"text": text}
        if blocks is not None:
            body["blocks"] = blocks
        try:
            resp = self._client.post(self._config.webhook_url, json=body)
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"Slack webhook HTTP error: status {exc.response.status_code}"
            ) from None
        except httpx.RequestError as exc:
            raise RuntimeError(f"Slack webhook request error: {type(exc).__name__}") from None
        logger.info("Posted digest via Slack webhook")

    def already_posted(
        self,
        channel: str,
        *,
        dedup_id: str,
        oldest: float | None = None,
    ) -> bool:
        """Return True if a message containing ``block_id == dedup_id`` is in channel history."""
        if self._config.mode != "bot" or not dedup_id or not channel:
            return False
        token = self._config.bot_token.strip()
        if not token:
            msg = "slack.bot_token (or SLACK_BOT_TOKEN) is required for bot mode"
            raise ValueError(msg)
        if dedup_id in self._posted_ids.get(channel, set()):
            return True
        max_pages = 10
        cache_key = (channel, oldest)
        if cache_key in self._history_cache:
            seen, truncated = self._history_cache[cache_key]
            if dedup_id in seen:
                return True
            if truncated:
                logger.warning(
                    "Reached Slack history scan cap (%d pages) for channel %s; "
                    "duplicate check for %s may be incomplete",
                    max_pages,
                    channel,
                    dedup_id,
                )
            return False
        api_url = f"{self._config.api_base_url.rstrip('/')}/conversations.history"
        headers = {"Authorization": f"Bearer {token}"}
        seen = set()
        cursor: str | None = None
        truncated = False
        for page in range(max_pages):
            params: dict[str, str] = {"channel": channel, "limit": "200"}
            if oldest is not None:
                params["oldest"] = f"{oldest:.6f}"
            if cursor:
                params["cursor"] = cursor
            resp = self._client.get(api_url, headers=headers, params=params)
            resp.raise_for_status()
            data = resp.json()
            if not data.get("ok"):
                err = str(data.get("error", "conversations.history failed"))
                if err in {"missing_scope", "not_in_channel"}:
                    logger.warning(
                        "Skipping Slack duplicate check for channel %s (%s)",
                        channel,
                        err,
                    )
                    return False
                raise RuntimeError(f"Slack API error: {err}")
            for message in data.get("messages") or []:
                if not isinstance(message, dict):
                    continue
                blocks = message.get("blocks")
                if not isinstance(blocks, list):
                    continue
                for block in blocks:
                    if isinstance(block, dict):
                        block_id = block.get("block_id")
                        if isinstance(block_id, str) and block_id:
                            seen.add(block_id)
            meta = data.get("response_metadata")
            next_cursor = meta.get("next_cursor") if isinstance(meta, dict) else None
            if not isinstance(next_cursor, str) or not next_cursor:
                break
            if page == max_pages - 1:
                truncated = True
                break
            cursor = next_cursor
        self._history_cache[cache_key] = (seen, truncated)
        if truncated and dedup_id not in seen:
            logger.warning(
                "Reached Slack history scan cap (%d pages) for channel %s; "
                "duplicate check for %s may be incomplete",
                max_pages,
                channel,
                dedup_id,
            )
        return dedup_id in seen

    def _post_chat(
        self,
        text: str,
        blocks: list[dict[str, object]] | None,
        channel: str | None = None,
    ) -> None:
        token = self._config.bot_token.strip()
        if not token:
            msg = "slack.bot_token (or SLACK_BOT_TOKEN) is required for bot mode"
            raise ValueError(msg)
        ch = channel or ""
        if not ch:
            msg = "channel is required for bot mode (pass channel from TARGETS)"
            raise ValueError(msg)
        payload: dict[str, Any] = {
            "channel": ch,
            "text": text,
        }
        if blocks is not None:
            payload["blocks"] = blocks
        api_url = f"{self._config.api_base_url.rstrip('/')}/chat.postMessage"
        resp = self._client.post(
            api_url,
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            msg = data.get("error", "chat.postMessage failed")
            raise RuntimeError(f"Slack API error: {msg}")
        if blocks:
            posted_ids = {
                block_id
                for block in blocks
                if isinstance(block, dict)
                and isinstance(block_id := block.get("block_id"), str)
                and block_id
            }
            if posted_ids:
                self._posted_ids.setdefault(ch, set()).update(posted_ids)
                for (cached_ch, _), (seen, _) in self._history_cache.items():
                    if cached_ch == ch:
                        seen.update(posted_ids)
        logger.info("Posted digest to Slack channel %s", ch)
