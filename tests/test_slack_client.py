"""Tests for SlackClient duplicate-check and auth handling."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest

from rootcoz_slack_digest.models import SlackConfig
from rootcoz_slack_digest.slack_client import SlackClient


def _make_client(
    handler: Any,
    *,
    mode: str = "bot",
    bot_token: str = "test-bot-token",
    webhook_url: str = "",
) -> SlackClient:
    cfg = SlackConfig(
        mode=mode,  # type: ignore[arg-type]
        bot_token=bot_token,
        webhook_url=webhook_url,
        api_base_url="https://slack.example/api",
    )
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return SlackClient(cfg, client=http)


def test_already_posted_matches_block_id_on_first_page_and_paginated() -> None:
    dedup_id = "rootcoz-digest:2026-07-27:2026-08-02:network"
    captured: list[httpx.Request] = []

    def handler_paginated(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        cursor = request.url.params.get("cursor")
        if cursor is None:
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {"text": "no blocks"},
                        {"blocks": [{"type": "section", "block_id": "other-id"}]},
                    ],
                    "response_metadata": {"next_cursor": "cursor-page-2"},
                },
            )
        assert cursor == "cursor-page-2"
        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": [
                    {"blocks": [{"type": "section", "block_id": dedup_id}]},
                ],
                "response_metadata": {"next_cursor": ""},
            },
        )

    client = _make_client(handler_paginated)
    assert client.already_posted("C123", dedup_id=dedup_id, oldest=1785110400.0) is True
    assert len(captured) == 2
    assert captured[0].url.path == "/api/conversations.history"
    assert captured[0].url.params["channel"] == "C123"
    assert captured[0].url.params["oldest"] == "1785110400.000000"
    assert "cursor" not in captured[0].url.params
    assert captured[1].url.params["cursor"] == "cursor-page-2"

    # Also match on a single-page history in one call.
    page1_calls = 0

    def handler_first_page(request: httpx.Request) -> httpx.Response:
        nonlocal page1_calls
        page1_calls += 1
        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": [{"blocks": [{"type": "section", "block_id": dedup_id}]}],
                "response_metadata": {"next_cursor": ""},
            },
        )

    client_page1 = _make_client(handler_first_page)
    assert client_page1.already_posted("C123", dedup_id=dedup_id) is True
    assert page1_calls == 1


def test_already_posted_caches_channel_history_and_tracks_posted_blocks() -> None:
    history_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal history_calls
        if request.url.path.endswith("/conversations.history"):
            history_calls += 1
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "messages": [
                        {"blocks": [{"type": "section", "block_id": "rootcoz-digest:team1"}]}
                    ],
                    "response_metadata": {"next_cursor": ""},
                },
            )
        return httpx.Response(200, json={"ok": True, "ts": "1.0"})

    client = _make_client(handler)
    assert (
        client.already_posted("C123", dedup_id="rootcoz-digest:team1", oldest=1785110400.0) is True
    )
    assert (
        client.already_posted("C123", dedup_id="rootcoz-digest:team2", oldest=1785110400.0) is False
    )
    assert history_calls == 1

    client.post(
        [
            {
                "type": "section",
                "block_id": "rootcoz-digest:team2",
                "text": {"type": "mrkdwn", "text": "team2 digest"},
            }
        ],
        channel="C123",
    )
    assert (
        client.already_posted("C123", dedup_id="rootcoz-digest:team2", oldest=1785110400.0) is True
    )
    assert client.already_posted("C123", dedup_id="rootcoz-digest:team2") is True
    assert history_calls == 1


def test_already_posted_warns_when_pagination_cap_reached(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        del request
        calls += 1
        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": [{"blocks": [{"type": "section", "block_id": f"other-{calls}"}]}],
                "response_metadata": {"next_cursor": f"cursor-{calls}"},
            },
        )

    client = _make_client(handler)
    with caplog.at_level(logging.WARNING, logger="rootcoz_slack_digest.slack_client"):
        assert client.already_posted("C123", dedup_id="rootcoz-digest:missing") is False

    assert calls == 10
    assert any(
        "10 pages" in rec.getMessage()
        and "C123" in rec.getMessage()
        and "rootcoz-digest:missing" in rec.getMessage()
        for rec in caplog.records
    )


def test_already_posted_warns_on_cached_truncated_history_for_missing_team(
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        del request
        calls += 1
        block_id = "rootcoz-digest:team1" if calls == 1 else f"other-{calls}"
        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": [{"blocks": [{"type": "section", "block_id": block_id}]}],
                "response_metadata": {"next_cursor": f"cursor-{calls}"},
            },
        )

    client = _make_client(handler)
    with caplog.at_level(logging.WARNING, logger="rootcoz_slack_digest.slack_client"):
        assert (
            client.already_posted("C123", dedup_id="rootcoz-digest:team1", oldest=1785110400.0)
            is True
        )
        assert calls == 10
        assert caplog.records == []

        assert (
            client.already_posted("C123", dedup_id="rootcoz-digest:team2", oldest=1785110400.0)
            is False
        )

    assert calls == 10
    assert len(caplog.records) == 1
    assert (
        "10 pages" in caplog.records[0].getMessage()
        and "C123" in caplog.records[0].getMessage()
        and "rootcoz-digest:team2" in caplog.records[0].getMessage()
    )


@pytest.mark.parametrize(
    ("error_kind", "expected_fragment"),
    [
        ("http_status", "status 500"),
        ("request_error", "ConnectError"),
    ],
)
def test_post_webhook_redacts_secret_url_on_errors(
    error_kind: str,
    expected_fragment: str,
) -> None:
    secret_url = "https://hooks.slack.example/services/TSECRET/BSECRET/SUPERSECRET"

    def handler(request: httpx.Request) -> httpx.Response:
        if error_kind == "http_status":
            return httpx.Response(500, text="internal error", request=request)
        raise httpx.ConnectError(f"failed connecting to {secret_url}", request=request)

    client = _make_client(handler, mode="webhook", bot_token="", webhook_url=secret_url)
    with pytest.raises(RuntimeError) as exc_info:
        client.post("digest body")

    err_msg = str(exc_info.value)
    assert expected_fragment in err_msg
    assert secret_url not in err_msg
    assert "TSECRET" not in err_msg
    assert "SUPERSECRET" not in err_msg


def test_already_posted_returns_false_when_no_message_matches() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            json={
                "ok": True,
                "messages": [
                    {"text": "plain message"},
                    {"blocks": [{"type": "section", "block_id": "rootcoz-digest:other"}]},
                ],
                "response_metadata": {"next_cursor": ""},
            },
        )

    client = _make_client(handler)
    assert client.already_posted("C123", dedup_id="rootcoz-digest:missing") is False


@pytest.mark.parametrize("error_code", ["missing_scope", "not_in_channel"])
def test_already_posted_warns_and_returns_false_on_missing_access(
    error_code: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json={"ok": False, "error": error_code})

    client = _make_client(handler)
    with caplog.at_level(logging.WARNING, logger="rootcoz_slack_digest.slack_client"):
        assert client.already_posted("C123", dedup_id="rootcoz-digest:id") is False

    assert any(
        error_code in rec.getMessage() and "C123" in rec.getMessage() for rec in caplog.records
    )


@pytest.mark.parametrize("error_code", ["invalid_auth", "ratelimited", "channel_not_found"])
def test_already_posted_raises_on_other_slack_errors(error_code: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(200, json={"ok": False, "error": error_code})

    client = _make_client(handler)
    with pytest.raises(RuntimeError, match=f"Slack API error: {error_code}"):
        client.already_posted("C123", dedup_id="rootcoz-digest:id")


def test_already_posted_returns_false_in_webhook_mode() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        del request
        return httpx.Response(500)

    client = _make_client(
        handler,
        mode="webhook",
        bot_token="",
        webhook_url="https://hooks.slack.example/services/T/B/X",
    )
    assert client.already_posted("C123", dedup_id="rootcoz-digest:id") is False
    assert called is False


def test_bot_token_strips_trailing_whitespace_and_newline() -> None:
    auth_headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        auth_headers.append(request.headers["authorization"])
        if request.url.path.endswith("/conversations.history"):
            return httpx.Response(200, json={"ok": True, "messages": []})
        return httpx.Response(200, json={"ok": True, "ts": "1.0"})

    client = _make_client(handler, bot_token="  test-bot-token \n")
    assert client.already_posted("C123", dedup_id="rootcoz-digest:id") is False
    client.post([{"type": "section", "text": {"type": "mrkdwn", "text": "hi"}}], channel="C123")

    assert auth_headers == [
        "Bearer test-bot-token",
        "Bearer test-bot-token",
    ]
