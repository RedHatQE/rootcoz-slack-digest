"""Local stdlib fake HTTP/SMTP servers and CLI helpers for E2E tests."""

from __future__ import annotations

import base64
import email
import email.policy
import json
import logging
import os
import re
import socketserver
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlparse

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"

WEEK_FROM = "2026-03-01"
WEEK_TO = "2026-03-07"
IN_WINDOW_TS_MS = int(datetime(2026, 3, 4, 12, 0, tzinfo=UTC).timestamp() * 1000)

DEFAULT_ROOTCOZ_API_KEY = "test-rootcoz-key"
DEFAULT_JENKINS_USER = "test-jenkins-user"
DEFAULT_JENKINS_TOKEN = "test-jenkins-token"
DEFAULT_SLACK_BOT_TOKEN = "test-bot-token"

_ADDR_RE = re.compile(r"<([^>]*)>")


@dataclass(frozen=True)
class RecordedRequest:
    """One HTTP request captured by a local fake server."""

    method: str
    path: str
    query_raw: list[tuple[str, str]]
    query: dict[str, list[str]]
    headers: dict[str, str]
    json_body: Any = None


@dataclass(frozen=True)
class CapturedEmail:
    """One SMTP transaction captured by the local SMTP server."""

    mail_from: str
    rcpt_tos: list[str]
    raw_bytes: bytes

    @property
    def message(self) -> EmailMessage:
        """Parse raw RFC 5322 bytes with default policy."""
        return email.message_from_bytes(self.raw_bytes, policy=email.policy.default)

    @property
    def subject(self) -> str:
        """Decoded Subject header."""
        return str(self.message["Subject"] or "")

    @property
    def html_body(self) -> str:
        """Decoded HTML body from multipart or single-part email."""
        msg = self.message
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_type() == "text/html":
                    return str(part.get_content())
            return ""
        return str(msg.get_content())


class _BaseFakeHTTPHandler(BaseHTTPRequestHandler):
    """Shared HTTP request handler with socket timeout, silent logs, and recording."""

    timeout = 10.0

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _record_request(self, method: str, *, json_body: Any = None) -> RecordedRequest:
        state: _BaseFakeHTTPServer = self.server.fake_state  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        req = RecordedRequest(
            method=method,
            path=parsed.path,
            query_raw=parse_qsl(parsed.query, keep_blank_values=True),
            query=parse_qs(parsed.query, keep_blank_values=True),
            headers={k.lower(): v for k, v in self.headers.items()},
            json_body=json_body,
        )
        state.record(req)
        return req


class _BaseFakeHTTPServer:
    """Lifecycle wrapper around ``ThreadingHTTPServer`` bound to ``127.0.0.1:0``."""

    def __init__(self, handler_cls: type[BaseHTTPRequestHandler]) -> None:
        self._lock = threading.Lock()
        self._requests: list[RecordedRequest] = []
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self._httpd.daemon_threads = True
        self._httpd.fake_state = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self._thread.start()

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def requests(self) -> list[RecordedRequest]:
        with self._lock:
            return list(self._requests)

    def record(self, req: RecordedRequest) -> None:
        with self._lock:
            self._requests.append(req)

    def close(self) -> None:
        try:
            self._httpd.shutdown()
        finally:
            self._httpd.server_close()
        self._thread.join(timeout=5)
        if self._thread.is_alive():
            logger.warning("%s background thread did not stop within timeout", type(self).__name__)


def _send_json(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _send_text(
    handler: BaseHTTPRequestHandler,
    status: int,
    text: str,
    *,
    extra_headers: dict[str, str] | None = None,
    head_only: bool = False,
) -> None:
    body = text.encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "text/plain; charset=utf-8")
    if extra_headers:
        for k, v in extra_headers.items():
            handler.send_header(k, v)
    handler.send_header("Content-Length", "0" if head_only else str(len(body)))
    handler.end_headers()
    if not head_only:
        handler.wfile.write(body)


# ---------------------------------------------------------------------------
# Fake Rootcoz HTTP server
# ---------------------------------------------------------------------------


class _RootcozHandler(_BaseFakeHTTPHandler):
    def do_GET(self) -> None:
        state: FakeRootcozServer = self.server.fake_state  # type: ignore[attr-defined]
        req = self._record_request("GET")
        if not state.is_authorized(req.headers):
            _send_json(self, 401, {"error": "unauthorized"})
            return
        if state.status_code != 200:
            _send_json(self, state.status_code, {"error": "rootcoz unavailable"})
            return
        if req.path != "/api/dashboard/filtered":
            _send_json(self, 404, {"error": "not found"})
            return

        teams = req.query.get("team", [])
        labels = req.query.get("label", [])
        exclude_labels = set(req.query.get("exclude_label", []))
        review_status = req.query.get("review_status", [])
        test_results = req.query.get("test_result", [])

        matched: list[dict[str, Any]] = []
        for job in state.jobs:
            meta = job.get("metadata") or {}
            job_team = str(meta.get("team") or "")
            job_labels = {str(x) for x in (meta.get("labels") or [])}
            failures = int(job.get("failure_count") or 0)
            reviewed = int(job.get("reviewed_count") or 0)

            if teams and job_team not in teams:
                continue
            if labels and not all(lbl in job_labels for lbl in labels):
                continue
            if exclude_labels and (job_labels & exclude_labels):
                continue
            if "not_reviewed" in review_status and failures > 0 and reviewed >= failures:
                continue
            if state.honor_test_result and "has_failures" in test_results and failures <= 0:
                continue
            matched.append(job)

        _send_json(self, 200, {"jobs": matched})


class FakeRootcozServer(_BaseFakeHTTPServer):
    """Configurable local fake for Rootcoz ``GET /api/dashboard/filtered``."""

    def __init__(self, *, expected_api_key: str = DEFAULT_ROOTCOZ_API_KEY) -> None:
        self.jobs: list[dict[str, Any]] = []
        self.honor_test_result: bool = True
        self.status_code: int = 200
        self.expected_api_key: str = expected_api_key
        super().__init__(_RootcozHandler)

    def is_authorized(self, headers: dict[str, str]) -> bool:
        return headers.get("authorization") == f"Bearer {self.expected_api_key}"


# ---------------------------------------------------------------------------
# Fake Jenkins HTTP server
# ---------------------------------------------------------------------------


@dataclass
class FakeJenkinsBuild:
    """One build served by ``FakeJenkinsServer``."""

    number: int
    result: str = "FAILURE"
    timestamp_ms: int = IN_WINDOW_TS_MS
    team_display: str = ""
    version: str = "4.22"
    labels: list[str] = field(default_factory=lambda: ["gate"])
    bundle: str = "v4.22.6.rhel9-9"
    description: str = ""
    console_text: str = "Finished: FAILURE\n"


@dataclass
class FakeJenkinsJob:
    """One job in a Jenkins view served by ``FakeJenkinsServer``."""

    name: str
    builds: list[FakeJenkinsBuild] = field(default_factory=list)
    default_team_display: str = ""
    default_version: str = ""
    default_labels: list[str] = field(default_factory=list)
    default_bundle: str = ""
    description: str = ""


class _JenkinsHandler(_BaseFakeHTTPHandler):
    def do_HEAD(self) -> None:
        state: FakeJenkinsServer = self.server.fake_state  # type: ignore[attr-defined]
        req = self._record_request("HEAD")
        if not state.is_authorized(req.headers):
            _send_text(self, 401, "", head_only=True)
            return
        if state.status_code != 200:
            _send_text(self, state.status_code, "", head_only=True)
            return
        match = re.fullmatch(r"/job/([^/]+)/(\d+)/logText/progressiveText", req.path)
        if not match:
            _send_text(self, 404, "", head_only=True)
            return
        build = state.find_build(unquote(match.group(1)), int(match.group(2)))
        if build is None:
            _send_text(self, 404, "", head_only=True)
            return
        size = len(build.console_text.encode("utf-8"))
        _send_text(
            self,
            200,
            "",
            extra_headers={"X-Text-Size": str(size)},
            head_only=True,
        )

    def do_GET(self) -> None:
        state: FakeJenkinsServer = self.server.fake_state  # type: ignore[attr-defined]
        req = self._record_request("GET")
        if not state.is_authorized(req.headers):
            _send_json(self, 401, {"error": "unauthorized"})
            return
        if state.status_code != 200:
            _send_json(self, state.status_code, {"error": "jenkins unavailable"})
            return

        # 1. View API: /view/<view>/api/json
        view_api = f"/{state.view_path.strip('/')}/api/json"
        if req.path == view_api:
            payload = {
                "jobs": [
                    {
                        "name": j.name,
                        "url": f"{state.base_url}/job/{quote(j.name, safe='')}/",
                    }
                    for j in state.jobs
                ]
            }
            _send_json(self, 200, payload)
            return

        # 2. Job API: /job/<name>/api/json
        job_match = re.fullmatch(r"/job/([^/]+)/api/json", req.path)
        if job_match:
            job = state.find_job(unquote(job_match.group(1)))
            if job is None:
                _send_json(self, 404, {"error": "job not found"})
                return
            tree = "".join(req.query.get("tree", []))
            if "builds[" in tree:
                quoted_name = quote(job.name, safe="")
                builds_json = [
                    {
                        "number": b.number,
                        "url": f"{state.base_url}/job/{quoted_name}/{b.number}/",
                        "timestamp": b.timestamp_ms,
                        "result": b.result,
                    }
                    for b in sorted(job.builds, key=lambda x: x.timestamp_ms, reverse=True)
                ]
                _send_json(self, 200, {"builds": builds_json})
                return
            param_defs: list[dict[str, Any]] = []
            meta: dict[str, Any] = {}
            if job.default_team_display:
                meta["team"] = job.default_team_display
            if job.default_version:
                meta["version"] = job.default_version
            if job.default_labels:
                meta["labels"] = job.default_labels
            if meta:
                param_defs.append(
                    {
                        "name": "JOB_METADATA",
                        "defaultParameterValue": {"value": json.dumps(meta)},
                    }
                )
            if job.default_bundle:
                param_defs.append(
                    {
                        "name": "DATA_BUNDLE_VERSION",
                        "defaultParameterValue": {"value": job.default_bundle},
                    }
                )
            _send_json(
                self,
                200,
                {
                    "description": job.description,
                    "property": [{"parameterDefinitions": param_defs}],
                },
            )
            return

        # 3. Build API: /job/<name>/<num>/api/json
        build_match = re.fullmatch(r"/job/([^/]+)/(\d+)/api/json", req.path)
        if build_match:
            build = state.find_build(unquote(build_match.group(1)), int(build_match.group(2)))
            if build is None:
                _send_json(self, 404, {"error": "build not found"})
                return
            meta = {
                "team": build.team_display,
                "version": build.version,
                "labels": build.labels,
            }
            params: list[dict[str, Any]] = [{"name": "JOB_METADATA", "value": json.dumps(meta)}]
            if build.bundle:
                params.append({"name": "DATA_BUNDLE_VERSION", "value": build.bundle})
            _send_json(
                self,
                200,
                {
                    "description": build.description,
                    "actions": [{"parameters": params}],
                },
            )
            return

        # 4. Progressive console text: /job/<name>/<num>/logText/progressiveText
        prog_match = re.fullmatch(r"/job/([^/]+)/(\d+)/logText/progressiveText", req.path)
        if prog_match:
            build = state.find_build(unquote(prog_match.group(1)), int(prog_match.group(2)))
            if build is None:
                _send_text(self, 404, "not found")
                return
            raw_start = (req.query.get("start") or ["0"])[0]
            try:
                start = max(0, int(raw_start))
            except ValueError:
                _send_text(self, 400, "invalid start parameter")
                return
            raw = build.console_text.encode("utf-8")
            chunk = raw[start:].decode("utf-8", errors="replace")
            _send_text(self, 200, chunk, extra_headers={"X-Text-Size": str(len(raw))})
            return

        # 5. Full console text: /job/<name>/<num>/consoleText
        console_match = re.fullmatch(r"/job/([^/]+)/(\d+)/consoleText", req.path)
        if console_match:
            build = state.find_build(unquote(console_match.group(1)), int(console_match.group(2)))
            if build is None:
                _send_text(self, 404, "not found")
                return
            _send_text(self, 200, build.console_text)
            return

        _send_json(self, 404, {"error": f"unhandled path {req.path}"})


class FakeJenkinsServer(_BaseFakeHTTPServer):
    """Configurable local fake for Jenkins view, job, build, and console APIs."""

    def __init__(
        self,
        *,
        expected_user: str = DEFAULT_JENKINS_USER,
        expected_token: str = DEFAULT_JENKINS_TOKEN,
    ) -> None:
        self.view_path: str = "/view/gating/"
        self.jobs: list[FakeJenkinsJob] = []
        self.status_code: int = 200
        self.expected_user: str = expected_user
        self.expected_token: str = expected_token
        super().__init__(_JenkinsHandler)

    def is_authorized(self, headers: dict[str, str]) -> bool:
        encoded = base64.b64encode(f"{self.expected_user}:{self.expected_token}".encode()).decode(
            "ascii"
        )
        return headers.get("authorization") == f"Basic {encoded}"

    def find_job(self, name: str) -> FakeJenkinsJob | None:
        for job in self.jobs:
            if job.name == name:
                return job
        return None

    def find_build(self, job_name: str, number: int) -> FakeJenkinsBuild | None:
        job = self.find_job(job_name)
        if job is None:
            return None
        for build in job.builds:
            if build.number == number:
                return build
        return None


# ---------------------------------------------------------------------------
# Fake Slack HTTP server
# ---------------------------------------------------------------------------


class _SlackHandler(_BaseFakeHTTPHandler):
    def do_GET(self) -> None:
        state: FakeSlackServer = self.server.fake_state  # type: ignore[attr-defined]
        req = self._record_request("GET")
        if req.path.startswith("/api/") and not state.is_authorized(req.headers):
            _send_json(self, 401, {"ok": False, "error": "invalid_auth"})
            return
        if req.path == "/api/usergroups.list":
            usergroups = [{"id": gid, "handle": handle} for handle, gid in state.usergroups.items()]
            _send_json(self, 200, {"ok": True, "usergroups": usergroups})
            return
        if req.path == "/api/conversations.history":
            channel = (req.query.get("channel") or [""])[0]
            messages = [
                {"blocks": post["blocks"], "text": post.get("text", "")}
                for post in state.chat_posts
                if post.get("channel") == channel and isinstance(post.get("blocks"), list)
            ]
            _send_json(self, 200, {"ok": True, "messages": messages})
            return
        _send_json(self, 404, {"ok": False, "error": "unknown_method"})

    def do_POST(self) -> None:
        state: FakeSlackServer = self.server.fake_state  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b""
        body = json.loads(raw.decode("utf-8")) if raw else None
        req = self._record_request("POST", json_body=body)
        if req.path.startswith("/api/") and not state.is_authorized(req.headers):
            _send_json(self, 401, {"ok": False, "error": "invalid_auth"})
            return
        if req.path == "/api/chat.postMessage":
            channel = body.get("channel") if isinstance(body, dict) else None
            if isinstance(channel, str) and channel in state.fail_post_channels:
                _send_json(self, 200, {"ok": False, "error": state.fail_post_channels[channel]})
                return
            if isinstance(body, dict):
                state.record_chat_post(body)
            _send_json(self, 200, {"ok": True, "ts": "1700000000.000100"})
            return
        if req.path == "/webhook":
            _send_text(self, 200, "ok")
            return
        _send_json(self, 404, {"ok": False, "error": "unknown_method"})


class FakeSlackServer(_BaseFakeHTTPServer):
    """Configurable local fake for Slack Web API (chat.postMessage + usergroups.list)."""

    def __init__(self, *, expected_bot_token: str = DEFAULT_SLACK_BOT_TOKEN) -> None:
        self.usergroups: dict[str, str] = {
            "alpha-qe": "S_ALPHA",
            "beta-qe": "S_BETA",
        }
        self.expected_bot_token: str = expected_bot_token
        self.fail_post_channels: dict[str, str] = {}
        self._chat_posts: list[dict[str, Any]] = []
        super().__init__(_SlackHandler)

    def is_authorized(self, headers: dict[str, str]) -> bool:
        return headers.get("authorization") == f"Bearer {self.expected_bot_token}"

    @property
    def api_base_url(self) -> str:
        return f"{self.base_url}/api"

    def record_chat_post(self, body: dict[str, Any]) -> None:
        with self._lock:
            self._chat_posts.append(body)

    @property
    def chat_posts(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._chat_posts)

    def clear_chat_posts(self) -> None:
        with self._lock:
            self._chat_posts.clear()


# ---------------------------------------------------------------------------
# Minimal stdlib SMTP capture server (Python 3.12+ safe — no smtpd)
# ---------------------------------------------------------------------------


def _extract_smtp_addr(arg: str) -> str:
    match = _ADDR_RE.search(arg)
    if match:
        return match.group(1).strip()
    parts = arg.split(None, 1)
    return parts[0].strip() if parts else ""


class _SMTPCaptureHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        state: SMTPCaptureServer = self.server.capture_state  # type: ignore[attr-defined]
        self.connection.settimeout(10.0)
        try:
            self.wfile.write(b"220 127.0.0.1 ESMTP capture\r\n")
            self.wfile.flush()

            mail_from = ""
            rcpt_tos: list[str] = []

            while True:
                raw_line = self.rfile.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                cmd, _, rest = line.partition(" ")
                upper = cmd.upper()

                if upper == "EHLO":
                    self.wfile.write(b"250-127.0.0.1\r\n250 SIZE 10485760\r\n")
                elif upper == "HELO":
                    self.wfile.write(b"250 127.0.0.1\r\n")
                elif upper == "MAIL":
                    _, _, after_colon = rest.partition(":")
                    mail_from = _extract_smtp_addr(after_colon.strip())
                    rcpt_tos = []
                    self.wfile.write(b"250 OK\r\n")
                elif upper == "RCPT":
                    _, _, after_colon = rest.partition(":")
                    rcpt_tos.append(_extract_smtp_addr(after_colon.strip()))
                    self.wfile.write(b"250 OK\r\n")
                elif upper == "DATA":
                    self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                    self.wfile.flush()
                    chunks: list[bytes] = []
                    while True:
                        data_line = self.rfile.readline()
                        if not data_line:
                            return
                        if data_line in (b".\r\n", b".\n"):
                            break
                        # RFC 5321 dot-unstuffing
                        if data_line.startswith(b".."):
                            data_line = data_line[1:]
                        chunks.append(data_line)
                    state.record(
                        CapturedEmail(
                            mail_from=mail_from,
                            rcpt_tos=list(rcpt_tos),
                            raw_bytes=b"".join(chunks),
                        )
                    )
                    mail_from = ""
                    rcpt_tos = []
                    self.wfile.write(b"250 OK\r\n")
                elif upper == "RSET":
                    mail_from = ""
                    rcpt_tos = []
                    self.wfile.write(b"250 OK\r\n")
                elif upper == "NOOP":
                    self.wfile.write(b"250 OK\r\n")
                elif upper == "QUIT":
                    self.wfile.write(b"221 Bye\r\n")
                    self.wfile.flush()
                    break
                else:
                    self.wfile.write(b"502 Command not implemented\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError) as exc:
            logger.debug("SMTP capture connection closed: %s", exc)
            return


class _ReusableThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class SMTPCaptureServer:
    """Minimal stdlib SMTP server recording envelope and raw message bytes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._messages: list[CapturedEmail] = []
        self._tcp = _ReusableThreadingTCPServer(("127.0.0.1", 0), _SMTPCaptureHandler)
        self._tcp.capture_state = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(
            target=self._tcp.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self._thread.start()

    @property
    def host(self) -> str:
        return "127.0.0.1"

    @property
    def port(self) -> int:
        return int(self._tcp.server_address[1])

    @property
    def messages(self) -> list[CapturedEmail]:
        with self._lock:
            return list(self._messages)

    def record(self, msg: CapturedEmail) -> None:
        with self._lock:
            self._messages.append(msg)

    def close(self) -> None:
        try:
            self._tcp.shutdown()
        finally:
            self._tcp.server_close()
        self._thread.join(timeout=5)
        if self._thread.is_alive():
            logger.warning("%s background thread did not stop within timeout", type(self).__name__)


# ---------------------------------------------------------------------------
# Helpers for config, env, payloads, and subprocess CLI execution
# ---------------------------------------------------------------------------


def make_rootcoz_job(
    *,
    job_id: str,
    job_name: str,
    team: str,
    failure_count: int = 2,
    reviewed_count: int = 0,
    build_number: int = 10,
    version: str = "4.22",
    labels: list[str] | None = None,
    tags: list[str] | None = None,
    jenkins_url: str = "",
) -> dict[str, Any]:
    """Build a Rootcoz ``/api/dashboard/filtered`` job JSON object."""
    return {
        "job_id": job_id,
        "job_name": job_name,
        "failure_count": failure_count,
        "reviewed_count": reviewed_count,
        "build_number": build_number,
        "jenkins_url": jenkins_url or f"http://127.0.0.1/job/{job_name}/{build_number}/",
        "created_at": "2026-03-04T12:00:00Z",
        "tags": tags if tags is not None else ["v4.22.6.rhel9-9"],
        "metadata": {
            "team": team,
            "version": version,
            "labels": labels if labels is not None else ["gating"],
        },
    }


def default_two_team_targets(*, include_email: bool = True) -> list[dict[str, Any]]:
    """Build a standard 2-team ``TARGETS`` payload (alpha and beta)."""
    alpha: dict[str, Any] = {
        "team": "alpha",
        "slack": {"channel": "C_ALPHA", "usergroup": "alpha-qe"},
    }
    beta: dict[str, Any] = {
        "team": "beta",
        "slack": {"channel": "C_BETA", "usergroup": "beta-qe"},
    }
    if include_email:
        alpha["email"] = {"recipients": ["alpha@example.test"], "cc": ["alpha-cc@example.test"]}
        beta["email"] = {"recipients": ["beta@example.test"], "cc": []}
    return [alpha, beta]


def _toml_val(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_val(v) for v in value) + "]"
    msg = f"Unsupported TOML value: {value!r}"
    raise TypeError(msg)


def write_config(
    tmp_path: Path,
    *,
    slack_api_base_url: str,
    slack_mode: str = "bot",
    slack_webhook_url: str = "",
    smtp: SMTPCaptureServer | None = None,
    email_enabled: bool = False,
    exclude_versions: list[str] | None = None,
    rootcoz_params: dict[str, str] | None = None,
    jenkins_enabled: bool = False,
    jenkins_view_path: str = "/view/gating/",
    jenkins_team_map: dict[str, str] | None = None,
    fallback_when_rootcoz_down: bool = True,
) -> Path:
    """Write a deterministic ``config.toml`` inside ``tmp_path``."""
    if email_enabled and smtp is None:
        msg = "smtp is required when email_enabled=True"
        raise ValueError(msg)

    lines: list[str] = [
        "[digest]",
        'tiers = ["gating"]',
    ]
    if exclude_versions:
        lines.append(f"exclude_versions = {_toml_val(exclude_versions)}")

    lines.extend(
        [
            "",
            "[slack]",
            f"mode = {_toml_val(slack_mode)}",
            f"api_base_url = {_toml_val(slack_api_base_url)}",
            "timeout = 10",
        ]
    )
    if slack_webhook_url:
        lines.append(f"webhook_url = {_toml_val(slack_webhook_url)}")

    if rootcoz_params is not None:
        lines.extend(["", "[rootcoz.params]"])
        for k, v in rootcoz_params.items():
            lines.append(f"{_toml_val(k)} = {_toml_val(v)}")

    lines.extend(["", "[email]", f"enabled = {_toml_val(email_enabled)}", "use_tls = false"])
    if smtp is not None:
        lines.extend(
            [
                f"smtp_host = {_toml_val(smtp.host)}",
                f"smtp_port = {smtp.port}",
                'from_address = "digest@example.test"',
                "timeout = 10",
            ]
        )

    if jenkins_enabled:
        lines.extend(
            [
                "",
                "[jenkins.miss_check]",
                "enabled = true",
                'scopes = ["gating"]',
                f"view_path = {_toml_val(jenkins_view_path)}",
                'build_results = ["FAILURE", "UNSTABLE"]',
                'require_labels = ["gate"]',
                'require_name_substring = "gating"',
                "attach_to_slack = true",
                f"fallback_when_rootcoz_down = {_toml_val(fallback_when_rootcoz_down)}",
            ]
        )
        if jenkins_team_map:
            lines.extend(["", "[jenkins.team_map]"])
            for display, slug in jenkins_team_map.items():
                lines.append(f"{_toml_val(display)} = {_toml_val(slug)}")

    config_path = tmp_path / "config.toml"
    config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config_path


def build_env(
    *,
    rootcoz: FakeRootcozServer | None = None,
    jenkins: FakeJenkinsServer | None = None,
    targets: list[dict[str, Any]] | str | None = None,
    bot_token: str = DEFAULT_SLACK_BOT_TOKEN,
) -> dict[str, str]:
    """Build an isolated subprocess environment pointing only at local fakes."""
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(SRC_DIR),
        "NO_PROXY": "127.0.0.1,localhost",
        "PYTHONUTF8": "1",
    }
    if "HOME" in os.environ:
        env["HOME"] = os.environ["HOME"]
    if rootcoz is not None:
        env["ROOTCOZ_URL"] = rootcoz.base_url
        env["ROOTCOZ_API_KEY"] = rootcoz.expected_api_key
        env["ROOTCOZ_VERIFY_SSL"] = "false"
    if jenkins is not None:
        env["JENKINS_URL"] = jenkins.base_url
        env["JENKINS_USER"] = jenkins.expected_user
        env["JENKINS_TOKEN"] = jenkins.expected_token
        env["JENKINS_VERIFY_SSL"] = "false"
    if bot_token:
        env["SLACK_BOT_TOKEN"] = bot_token
    if isinstance(targets, str):
        env["TARGETS"] = targets
    elif targets is not None:
        env["TARGETS"] = json.dumps(targets)
    return env


def run_cli(
    args: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Invoke the real CLI module in a subprocess with bounded timeout."""
    return subprocess.run(
        [sys.executable, "-m", "rootcoz_slack_digest", *args],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def extract_table_rows(blocks: list[dict[str, Any]]) -> list[list[str]]:
    """Extract plain text cell values for every data row in Slack Block Kit table blocks."""
    extracted: list[list[str]] = []
    for block in blocks:
        if block.get("type") != "table":
            continue
        rows = block.get("rows") or []
        for row in rows[1:]:  # skip header row
            cells: list[str] = []
            for cell in row:
                if cell.get("type") == "raw_text":
                    cells.append(str(cell.get("text") or ""))
                elif cell.get("type") == "rich_text":
                    texts: list[str] = []
                    for section in cell.get("elements") or []:
                        for el in section.get("elements") or []:
                            if "text" in el:
                                texts.append(str(el["text"]))
                    cells.append("".join(texts))
                else:
                    cells.append(str(cell))
            extracted.append(cells)
    return extracted


def blocks_text_blob(blocks: list[dict[str, Any]]) -> str:
    """Serialize Slack blocks to a searchable string for assertions."""
    return json.dumps(blocks, ensure_ascii=False)


class E2EHelpers:
    """Bundled helper methods injected via the ``e2e`` fixture."""

    WEEK_FROM = WEEK_FROM
    WEEK_TO = WEEK_TO
    IN_WINDOW_TS_MS = IN_WINDOW_TS_MS

    make_rootcoz_job = staticmethod(make_rootcoz_job)
    default_two_team_targets = staticmethod(default_two_team_targets)
    write_config = staticmethod(write_config)
    build_env = staticmethod(build_env)
    run_cli = staticmethod(run_cli)
    extract_table_rows = staticmethod(extract_table_rows)
    blocks_text_blob = staticmethod(blocks_text_blob)
    JenkinsJob = FakeJenkinsJob
    JenkinsBuild = FakeJenkinsBuild
