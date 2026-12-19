"""Shared test fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_alert_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let tests read or write the real alert settings or ping a real URL."""
    monkeypatch.setenv("VPS_MANAGER_STATE_FILE", str(tmp_path / "alerts.json"))
    monkeypatch.delenv("HEARTBEAT_URL", raising=False)
    monkeypatch.delenv("HEARTBEAT_INTERVAL_SECONDS", raising=False)
