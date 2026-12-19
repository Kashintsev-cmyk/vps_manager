"""Tests for CPU usage sampling."""

from __future__ import annotations

import io
import subprocess
from unittest.mock import Mock

import pytest

from vps_manager import server_monitor
from vps_manager.server_monitor import _cpu_percent_from_times


def test_cpu_usage_percent_calculation() -> None:
    first = (100, 0, 0, 900, 0, 0, 0, 0)
    second = (150, 0, 0, 950, 0, 0, 0, 0)

    assert _cpu_percent_from_times(first, second) == 50.0


def test_cpu_usage_percent_is_clamped() -> None:
    first = (10, 0, 0, 10, 0)
    second = (110, 0, 0, 10, 0)

    assert _cpu_percent_from_times(first, second) == 100.0


def test_cpu_usage_returns_zero_for_non_advancing_counters() -> None:
    counters = (100, 0, 0, 900, 0)

    assert _cpu_percent_from_times(counters, counters) == 0.0


def test_memory_usage_percent_uses_mem_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meminfo = io.StringIO("MemTotal: 1000 kB\nMemAvailable: 250 kB\n")
    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: meminfo)

    assert server_monitor.memory_usage_percent() == 75.0


def test_disk_usage_percent_reads_mount_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        server_monitor.shutil,
        "disk_usage",
        lambda path: Mock(total=1000, used=920, free=80),
    )

    assert server_monitor.disk_usage_percent("/") == 92.0


def test_failed_services_count_uses_fixed_systemctl_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    completed = subprocess.CompletedProcess(
        args=[], returncode=0, stdout="a.service loaded failed failed\n", stderr=""
    )
    monkeypatch.setattr(
        server_monitor.subprocess, "run", lambda *args, **kwargs: completed
    )

    assert server_monitor.failed_services_count() == 1


def test_cpu_usage_does_not_double_count_guest_time() -> None:
    first = (100, 0, 0, 900, 0, 0, 0, 0, 20, 0)
    second = (150, 0, 0, 950, 0, 0, 0, 0, 70, 0)
    assert _cpu_percent_from_times(first, second) == 50.0
