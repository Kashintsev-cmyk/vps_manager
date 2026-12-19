"""Tests for the read-only server diagnostics core."""

from __future__ import annotations

import subprocess
from unittest.mock import patch

import pytest

from vps_manager.server_monitor import (
    CHECKS,
    MAX_OUTPUT_CHARS,
    network_reachability,
    run_check,
    system_uptime_seconds,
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


def test_uptime_reads_kernel_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    from io import StringIO

    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: StringIO("123.5 20.0"))

    assert system_uptime_seconds() == 123.5


def test_uptime_read_error_is_not_reported_as_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_open(*args: object, **kwargs: object) -> None:
        raise OSError("secret path")

    monkeypatch.setattr("builtins.open", fail_open)
    with pytest.raises(RuntimeError, match="Could not read system uptime") as error:
        system_uptime_seconds()
    assert "secret path" not in str(error.value)


def test_network_reachability_uses_bounded_fixed_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from io import StringIO

    monkeypatch.setattr(
        "builtins.open",
        lambda *args, **kwargs: StringIO(
            "Iface Destination Gateway Flags RefCnt Use Metric Mask\n"
            "eth0 00000000 0101A8C0 0003 0 0 100 00000000\n"
        ),
    )
    connect = patch("vps_manager.server_monitor.socket.create_connection")
    with connect as create_connection:
        create_connection.return_value.__enter__.return_value = object()
        assert network_reachability() is True
        create_connection.assert_called_once_with(("1.1.1.1", 53), timeout=2.0)


def test_network_probe_failure_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from io import StringIO

    monkeypatch.setattr(
        "builtins.open",
        lambda *args, **kwargs: StringIO(
            "Iface Destination Gateway Flags RefCnt Use Metric Mask\n"
            "eth0 00000000 0101A8C0 0003 0 0 100 00000000\n"
        ),
    )

    def fail_connect(*args: object, **kwargs: object) -> None:
        raise OSError("sensitive endpoint details")

    monkeypatch.setattr(
        "vps_manager.server_monitor.socket.create_connection", fail_connect
    )
    assert network_reachability() is False


def test_network_reachability_without_default_route_does_not_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from io import StringIO

    monkeypatch.setattr(
        "builtins.open",
        lambda *args, **kwargs: StringIO("Iface Destination Gateway Flags\n"),
    )
    with patch("vps_manager.server_monitor.socket.create_connection") as connect:
        assert network_reachability() is False
        connect.assert_not_called()


def test_timeout_returns_safe_result(monkeypatch: pytest.MonkeyPatch) -> None:
    from vps_manager import server_monitor

    def timeout(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("df", 5, output=b"partial")

    monkeypatch.setattr(server_monitor.subprocess, "run", timeout)
    result = run_check("disk")

    assert result.timed_out is True
    assert result.output == "partial"
    assert result.error is not None
