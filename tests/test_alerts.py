"""Tests for alert state tracking and persisted settings."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from vps_manager.alerts import (
    ALERT_NAMES,
    AlertSettings,
    AlertTracker,
    percent_spec,
    services_spec,
)

CONFIRM = 300.0


def test_fires_only_after_confirmation_window() -> None:
    spec = percent_spec("cpu", lambda: 0.0, 85.0, 75.0)
    tracker = AlertTracker(CONFIRM)

    assert tracker.update(spec, 90.0, now=0.0) is None
    assert tracker.update(spec, 91.0, now=299.0) is None
    text = tracker.update(spec, 92.0, now=300.0)

    assert text is not None
    assert "CPU" in text
    assert "92.0%" in text
    assert tracker.active


def test_fires_once_per_incident() -> None:
    spec = percent_spec("cpu", lambda: 0.0, 85.0, 75.0)
    tracker = AlertTracker(CONFIRM)
    tracker.update(spec, 90.0, now=0.0)
    assert tracker.update(spec, 90.0, now=300.0) is not None

    assert tracker.update(spec, 95.0, now=360.0) is None
    assert tracker.update(spec, 95.0, now=3600.0) is None


def test_hysteresis_keeps_alert_until_recovery_threshold() -> None:
    spec = percent_spec("cpu", lambda: 0.0, 85.0, 75.0)
    tracker = AlertTracker(CONFIRM)
    tracker.update(spec, 90.0, now=0.0)
    tracker.update(spec, 90.0, now=300.0)

    # Between recovery (75) and threshold (85): stays active, no message.
    assert tracker.update(spec, 80.0, now=360.0) is None
    assert tracker.active
    text = tracker.update(spec, 70.0, now=420.0)

    assert text is not None
    assert "нормализовался" in text
    assert not tracker.active


def test_dip_below_threshold_restarts_confirmation() -> None:
    spec = percent_spec("cpu", lambda: 0.0, 85.0, 75.0)
    tracker = AlertTracker(CONFIRM)
    tracker.update(spec, 90.0, now=0.0)
    tracker.update(spec, 80.0, now=200.0)

    assert tracker.update(spec, 90.0, now=300.0) is None
    assert tracker.update(spec, 90.0, now=599.0) is None
    assert tracker.update(spec, 90.0, now=600.0) is not None


def test_measurement_error_cancels_pending_but_keeps_active() -> None:
    spec = percent_spec("cpu", lambda: 0.0, 85.0, 75.0)
    tracker = AlertTracker(CONFIRM)
    tracker.update(spec, 90.0, now=0.0)
    tracker.on_error()
    assert tracker.high_since is None

    tracker.update(spec, 90.0, now=10.0)
    tracker.update(spec, 90.0, now=310.0)
    assert tracker.active
    tracker.on_error()
    assert tracker.active


def test_recovery_threshold_is_capped_below_threshold() -> None:
    spec = percent_spec("disk", lambda: 0.0, threshold=70.0, recovery_limit=85.0)

    assert spec.recovery == 70.0 * 0.95


def test_services_fire_on_failed_units_and_resolve_at_zero() -> None:
    spec = services_spec(lambda: [])
    tracker = AlertTracker(CONFIRM)

    assert tracker.update(spec, 2.0, now=0.0) is None
    firing = tracker.update(spec, 2.0, now=300.0)
    assert firing is not None
    assert "2" in firing
    resolved = tracker.update(spec, 0.0, now=360.0)
    assert resolved == "✅ Failed-сервисов больше нет."


def test_settings_round_trip_and_file_mode(tmp_path: Path) -> None:
    path = tmp_path / "state" / "alerts.json"
    settings = AlertSettings(path)

    assert settings.load() == set()
    assert settings.save({"cpu", "disk"})

    assert AlertSettings(path).load() == {"cpu", "disk"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8")) == {"enabled": ["cpu", "disk"]}
    assert not list(path.parent.glob(".alerts-*.tmp"))


def test_settings_ignore_unknown_names(tmp_path: Path) -> None:
    path = tmp_path / "alerts.json"
    path.write_text('{"enabled": ["cpu", "rm -rf", 5]}', encoding="utf-8")

    assert AlertSettings(path).load() == {"cpu"}


def test_corrupt_settings_start_disabled_without_leaking_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "alerts.json"
    path.write_text("not json SECRET-VALUE", encoding="utf-8")

    assert AlertSettings(path).load() == set()
    assert "SECRET-VALUE" not in caplog.text


def test_save_failure_is_reported_not_raised(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("file, not a directory", encoding="utf-8")

    assert AlertSettings(blocker / "alerts.json").save({"cpu"}) is False


def test_alert_names_are_unique() -> None:
    assert len(set(ALERT_NAMES)) == len(ALERT_NAMES)
