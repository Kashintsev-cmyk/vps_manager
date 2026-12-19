"""Tests for what is sent to the LLM and how it is configured."""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest

from vps_manager import diagnostics
from vps_manager.alerts import AlertTracker, alert_summary, percent_spec
from vps_manager.analysis import AnalysisConfig, AnalysisError, build_payload
from vps_manager.diagnostics import CleanupSummary

BASE_ENV = {
    "LLM_ENABLED": "1",
    "LLM_MODEL": "example",
    "LLM_URL": "http://127.0.0.1:11434/v1/chat/completions",
}
SNAPSHOT_KEYS = {
    "measured_at_utc",
    "cpu_percent",
    "memory_percent",
    "resource_details",
    "root_disk_percent",
    "root_disk_free_mib",
    "load_1min",
    "logical_cpus",
    "uptime_seconds",
    "failed_systemd_units",
    "cleanup",
}


def _config(**env: str) -> AnalysisConfig:
    with patch.dict(os.environ, {**BASE_ENV, **env}, clear=True):
        config = AnalysisConfig.from_env()
    assert config is not None
    return config


def test_reasoning_effort_is_omitted_by_default() -> None:
    payload = build_payload(_config(), "CPU?", {})

    assert "reasoning_effort" not in payload


def test_reasoning_effort_comes_from_env_for_any_model() -> None:
    payload = build_payload(_config(LLM_REASONING_EFFORT=" Low "), "CPU?", {})

    assert payload["reasoning_effort"] == "low"


@pytest.mark.parametrize("value", ["low; drop", "x" * 17, "12"])
def test_invalid_reasoning_effort_is_rejected(value: str) -> None:
    with pytest.raises(AnalysisError):
        _config(LLM_REASONING_EFFORT=value)


def test_user_message_contains_only_question_and_snapshot() -> None:
    payload = build_payload(_config(), "Почему тормозит?", {"cpu_percent": 5})
    messages = payload["messages"]
    assert isinstance(messages, list)
    content = json.loads(messages[1]["content"])

    assert set(content) == {"question", "snapshot"}


def test_snapshot_keys_are_allowlisted_and_contain_no_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(diagnostics, "collect_resource_details", lambda: {"memory": {}})
    monkeypatch.setattr(diagnostics, "failed_services_count", lambda: 0)
    monkeypatch.setattr(
        diagnostics,
        "cleanup_summary",
        lambda: (CleanupSummary("APT package cache", 3, 4096, False, True),),
    )

    snapshot = diagnostics.collect_snapshot()

    assert set(snapshot) == SNAPSHOT_KEYS
    assert "/" not in json.dumps(snapshot)


def test_snapshot_disk_matches_alert_disk_calculation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(diagnostics, "collect_resource_details", lambda: {})
    monkeypatch.setattr(diagnostics, "cleanup_summary", lambda: ())
    monkeypatch.setattr(diagnostics, "disk_usage_percent", lambda path: 77.77)

    assert diagnostics.collect_snapshot()["root_disk_percent"] == 77.8


def test_alert_summary_has_names_and_numbers_only() -> None:
    specs = [
        percent_spec("cpu", lambda: 0.0, 85.0, 75.0),
        percent_spec("disk", lambda: 0.0, 90.0, 85.0),
    ]
    trackers = {"cpu": AlertTracker(0.0), "disk": AlertTracker(0.0)}
    trackers["cpu"].update(specs[0], 90.0, now=0.0)
    events = [
        {"at_utc": "2026-12-19T09:00:00+00:00", "alert": "cpu", "state": "firing"}
    ]

    summary = alert_summary({"cpu"}, trackers, specs, events)

    assert summary == {
        "enabled": ["cpu"],
        "firing_now": ["cpu"],
        "thresholds_percent": {"cpu": 85.0, "disk": 90.0},
        "events_since_bot_restart": events,
    }
