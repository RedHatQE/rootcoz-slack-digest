"""Tests for DeliveryState atomic JSON persistence and fail-closed validation."""

from __future__ import annotations

import json
import stat
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

from rootcoz_slack_digest.delivery_state import DeliveryState


def test_missing_file_starts_empty_without_creating_file(tmp_path: Path) -> None:
    state_file = tmp_path / "sent.json"
    state = DeliveryState(state_file)

    assert state.is_sent("slack:rootcoz-digest:2026-07-27:2026-08-02:network:C1") is False
    assert not state_file.exists()
    assert list(tmp_path.iterdir()) == []


def test_mark_sent_persists_atomically_creates_parents_and_reloads(tmp_path: Path) -> None:
    state_file = tmp_path / "nested" / "pvc" / "sent.json"
    state = DeliveryState(state_file)

    key1 = "slack:rootcoz-digest:2026-07-27:2026-08-02:network:C1"
    key2 = "email:2026-07-27:2026-08-02:network:net@example.com"
    state.mark_sent(key1)

    assert state.is_sent(key1) is True
    assert state.is_sent(key2) is False
    assert state_file.exists()
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o660
    assert list(state_file.parent.glob("*.tmp")) == []

    raw = json.loads(state_file.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert set(raw["sent"]) == {key1}
    assert datetime.fromisoformat(raw["sent"][key1]).tzinfo is not None

    reloaded = DeliveryState(state_file)
    assert reloaded.is_sent(key1) is True
    assert reloaded.is_sent(key2) is False

    reloaded.mark_sent(key2)
    reloaded_again = DeliveryState(state_file)
    assert reloaded_again.is_sent(key1) is True
    assert reloaded_again.is_sent(key2) is True


@pytest.mark.parametrize(
    "raw_content",
    [
        "{not valid json",
        '["not", "an", "object"]',
        '{"version": 2, "sent": {}}',
        '{"version": true, "sent": {}}',
        '{"sent": {}}',
        '{"version": 1, "sent": ["not-a-dict"]}',
        '{"version": 1, "sent": {"k": 123}}',
    ],
)
def test_corrupt_or_invalid_state_file_raises_and_preserves_file(
    tmp_path: Path,
    raw_content: str,
) -> None:
    state_file = tmp_path / "sent.json"
    state_file.write_text(raw_content, encoding="utf-8")

    with pytest.raises(RuntimeError, match="Invalid delivery state file"):
        DeliveryState(state_file)

    assert state_file.read_text(encoding="utf-8") == raw_content


def test_broken_symlink_raises_runtime_error(tmp_path: Path) -> None:
    state_file = tmp_path / "sent.json"
    state_file.symlink_to(tmp_path / "missing-target.json")

    with pytest.raises(RuntimeError, match="Broken symlink"):
        DeliveryState(state_file)


def test_unwritable_state_dir_raises_during_init(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _deny(*_args: object, **_kwargs: object) -> object:
        raise PermissionError("Read-only file system")

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", _deny)

    with pytest.raises(RuntimeError, match="not writable"):
        DeliveryState(tmp_path / "sent.json")
