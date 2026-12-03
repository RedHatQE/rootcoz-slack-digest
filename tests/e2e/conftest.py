"""End-to-end pytest fixtures backed by local stdlib fake servers."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from .fakes import (
    E2EHelpers,
    FakeJenkinsServer,
    FakeRootcozServer,
    FakeSlackServer,
    SMTPCaptureServer,
)


@pytest.fixture()
def fake_rootcoz() -> Iterator[FakeRootcozServer]:
    server = FakeRootcozServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture()
def fake_jenkins() -> Iterator[FakeJenkinsServer]:
    server = FakeJenkinsServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture()
def fake_slack() -> Iterator[FakeSlackServer]:
    server = FakeSlackServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture()
def smtp_capture() -> Iterator[SMTPCaptureServer]:
    server = SMTPCaptureServer()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture()
def e2e() -> E2EHelpers:
    """Provide E2E config/env/CLI/assertion helpers without importing conftest."""
    return E2EHelpers()
