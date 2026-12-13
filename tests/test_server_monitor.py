"""Tests for the read-only server diagnostics core."""

from __future__ import annotations

import subprocess
from unittest.mock import patch

import pytest

from vps_manager.server_monitor import (
    CHECKS,
    MAX_OUTPUT_CHARS,
    run_check,
)


def test_unknown_check_is_rejected_without_running_a_process() -> None:
    with (
        patch("vps_manager.server_monitor.subprocess.run") as run,
        pytest.raises(ValueError, match="Unknown diagnostic check"),
    ):
        run_check("arbitrary-command")
    run.assert_not_called()


def test_timeout_is_bounded() -> None:
    with pytest.raises(ValueError, match="timeout"):
        run_check("disk", timeout=16)


def test_check_uses_fixed_argv_without_shell() -> None:
    completed = subprocess.CompletedProcess(
        args=[], returncode=0, stdout="ok\n", stderr=""
    )
    with patch(
        "vps_manager.server_monitor.subprocess.run", return_value=completed
    ) as run:
        result = run_check("disk")

    assert result.output == "ok\n"
    assert result.error is None
    kwargs = run.call_args.kwargs
    assert kwargs["shell"] is False
    assert run.call_args.args[0] == next(
        check.argv for check in CHECKS if check.id == "disk"
    )


def test_output_is_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    from vps_manager import server_monitor

    completed = subprocess.CompletedProcess(
        args=[], returncode=0, stdout="x" * (MAX_OUTPUT_CHARS + 10), stderr=""
    )
    monkeypatch.setattr(
        server_monitor.subprocess, "run", lambda *args, **kwargs: completed
    )

    result = run_check("disk")

    assert result.truncated is True
    assert len(result.output) <= MAX_OUTPUT_CHARS + len("\n… вывод сокращён")


def test_timeout_returns_safe_result(monkeypatch: pytest.MonkeyPatch) -> None:
    from vps_manager import server_monitor

    def timeout(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("df", 5, output=b"partial")

    monkeypatch.setattr(server_monitor.subprocess, "run", timeout)
    result = run_check("disk")

    assert result.timed_out is True
    assert result.output == "partial"
    assert result.error is not None
