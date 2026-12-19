"""Tests for the extracted background services and shared context."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from vps_manager import context as context_module
from vps_manager import heartbeat
from vps_manager.alert_service import AlertService
from vps_manager.context import BotContext
from vps_manager.heartbeat import HeartbeatConfig, HeartbeatRunner


def _enabled(path: Path) -> list[str]:
    return json.loads(path.read_text(encoding="utf-8"))["enabled"]


async def test_alert_service_persists_changes_and_stops_when_all_disabled(
    tmp_path: Path,
) -> None:
    state = tmp_path / "alerts.json"
    service = AlertService(BotContext(AsyncMock(), frozenset({1})), state)

    service.enable({"cpu", "disk"})
    assert _enabled(state) == ["cpu", "disk"]
    assert service._task is not None
    assert not service._task.done()

    await service.disable({"cpu"})
    assert _enabled(state) == ["disk"]
    assert service._task is not None  # still monitoring disk

    await service.disable({"disk"})
    assert _enabled(state) == []
    assert service._task is None


async def test_alert_service_restores_only_when_something_is_enabled(
    tmp_path: Path,
) -> None:
    state = tmp_path / "alerts.json"
    state.write_text('{"enabled": ["memory"]}', encoding="utf-8")
    restored = AlertService(BotContext(AsyncMock(), frozenset({1})), state)
    empty = AlertService(
        BotContext(AsyncMock(), frozenset({1})), tmp_path / "other.json"
    )

    await restored.restore()
    await empty.restore()

    assert restored._task is not None
    assert empty._task is None
    await restored.stop()


async def test_alert_service_status_and_summary_describe_current_state(
    tmp_path: Path,
) -> None:
    service = AlertService(
        BotContext(AsyncMock(), frozenset({1})), tmp_path / "alerts.json"
    )
    service.enable({"cpu"})

    assert "Включены: cpu." in service.status_text()
    assert service.summary()["enabled"] == ["cpu"]
    await service.stop()


async def test_heartbeat_runner_is_inert_without_config() -> None:
    runner = HeartbeatRunner(None)

    await runner.start()
    await runner.stop()

    assert runner._task is None


async def test_heartbeat_runner_starts_once_and_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = 0

    async def fake_loop(config: HeartbeatConfig) -> None:
        nonlocal started
        started += 1
        await asyncio.Event().wait()

    monkeypatch.setattr(heartbeat, "heartbeat_loop", fake_loop)
    monkeypatch.setenv("HEARTBEAT_URL", "https://hc.example/ping/secret")
    runner = HeartbeatRunner(HeartbeatConfig.from_env())

    await runner.start()
    await runner.start()
    await asyncio.sleep(0)
    assert started == 1

    await runner.stop()
    assert runner._task is None


async def test_diagnostics_never_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(context_module, "DIAGNOSTIC_MIN_INTERVAL_SECONDS", 0)
    ctx = BotContext(AsyncMock(), frozenset({1}))
    running = 0
    peak = 0

    async def job() -> None:
        nonlocal running, peak
        async with ctx.diagnostic_slot():
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1

    await asyncio.gather(*(job() for _ in range(5)))

    assert peak == 1
