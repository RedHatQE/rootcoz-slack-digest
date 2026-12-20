"""Atomic JSON delivery state store for idempotent digest runs."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path


class DeliveryState:
    """Persist delivered digest keys to a JSON file on disk (fail-closed on corruption)."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._sent: dict[str, str] = self._load()
        self._verify_writable()

    def _load(self) -> dict[str, str]:
        if self._path.is_symlink() and not self._path.exists():
            msg = f"Broken symlink for delivery state file {self._path}"
            raise RuntimeError(msg)
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            msg = f"Invalid delivery state file {self._path}: {exc}"
            raise RuntimeError(msg) from exc
        if (
            not isinstance(data, dict)
            or isinstance(data.get("version"), bool)
            or data.get("version") != 1
        ):
            msg = f"Invalid delivery state file {self._path}: expected object with version=1"
            raise RuntimeError(msg)
        sent = data.get("sent")
        if not isinstance(sent, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in sent.items()
        ):
            msg = f"Invalid delivery state file {self._path}: expected 'sent' mapping of strings"
            raise RuntimeError(msg)
        return dict(sent)

    def _verify_writable(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=self._path.parent,
                prefix=f".{self._path.name}.",
                suffix=".probe",
                delete=True,
            ):
                pass
        except OSError as exc:
            msg = f"Delivery state directory {self._path.parent} is not writable: {exc}"
            raise RuntimeError(msg) from exc

    def is_sent(self, key: str) -> bool:
        """Return True if ``key`` has already been recorded as delivered."""
        return key in self._sent

    def mark_sent(self, key: str) -> None:
        """Record ``key`` as delivered and atomically persist the state file."""
        timestamp = datetime.now(UTC).isoformat()
        updated = {**self._sent, key: timestamp}
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=self._path.parent,
                prefix=f".{self._path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_name = tmp.name
                json.dump({"version": 1, "sent": updated}, tmp, indent=2, sort_keys=True)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.chmod(tmp_name, 0o660)
            os.replace(tmp_name, self._path)
        except BaseException:
            if tmp_name is not None:
                Path(tmp_name).unlink(missing_ok=True)
            raise
        self._sent[key] = timestamp
