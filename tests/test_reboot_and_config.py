"""Tests for the reboot alert and the configurable disk path / network target."""

from __future__ import annotations

import os
from io import StringIO
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from vps_manager import server_monitor
from vps_manager.alerts import (
    MAX_LISTED_UNITS,
    AlertTracker,
    alert_summary,
    percent_spec,
    reboot_spec,
)
from vps_manager.server_monitor import (
    monitored_disk_path,
    network_check_target,
    network_reachability,
    reboot_required_packages,
)

# -- reboot flag ---------------------------------------------------------------


@pytest.fixture
def reboot_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "reboot-required"
    monkeypatch.setattr(server_monitor, "REBOOT_REQUIRED_FILE", str(path))
    return path


def test_no_flag_means_no_reboot_needed(reboot_file: Path) -> None:
    assert reboot_required_packages() is None


def test_flag_without_package_list_is_still_a_reboot(reboot_file: Path) -> None:
    reboot_file.write_text("*** System restart required ***\n")

    assert reboot_required_packages() == []


def test_package_names_are_validated_and_deduplicated(reboot_file: Path) -> None:
    reboot_file.write_text("*** System restart required ***\n")
    pkgs = reboot_file.with_name(reboot_file.name + ".pkgs")
    pkgs.write_text("linux-image-6.8.0-1\nlibc6\nlibc6\n\nBad Name; rm -rf /\n")

    assert reboot_required_packages() == [
        "linux-image-6.8.0-1",
        "libc6",
        "(unrecognized package)",
    ]


def test_reboot_spec_reports_packages_and_never_reboots() -> None:
    packages: list[str] | None = [f"pkg{i}" for i in range(MAX_LISTED_UNITS + 3)]
    spec = reboot_spec(lambda: packages)
    tracker = AlertTracker(0)

    assert spec.read() == 1.0
    text = tracker.update(spec, 1.0, now=0.0)

    assert text is not None
    assert "pkg0" in text
    assert f"pkg{MAX_LISTED_UNITS}" not in text
    assert "и ещё 3" in text
    assert "ничего не перезагружает" in text

    packages = None
    assert spec.read() == 0.0
    assert tracker.update(spec, 0.0, now=1.0) == "✅ Перезагрузка больше не требуется."


def test_summary_lists_thresholds_only_for_percent_alerts() -> None:
    specs = [
        percent_spec("cpu", lambda: 0.0, 85.0, 75.0),
        reboot_spec(lambda: None),
    ]
    summary = alert_summary(["reboot"], {}, specs, [])

    assert summary["thresholds_percent"] == {"cpu": 85.0}


# -- DISK_MONITOR_PATH -----------------------------------------------------------


def test_disk_path_defaults_to_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DISK_MONITOR_PATH", raising=False)

    assert monitored_disk_path() == "/"


def test_disk_path_accepts_existing_absolute_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISK_MONITOR_PATH", f"{tmp_path}/")

    assert monitored_disk_path() == str(tmp_path)


@pytest.mark.parametrize("value", ["relative/dir", "/no/such/dir-xyz", "/etc/passwd"])
def test_disk_path_rejects_bad_values_without_echo(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DISK_MONITOR_PATH", value)

    with pytest.raises(RuntimeError) as error:
        monitored_disk_path()

    assert value not in str(error.value)


def test_disk_usage_uses_the_configured_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def fake_statvfs(path: str) -> os.statvfs_result:
        seen.append(path)
        return os.statvfs_result((4096, 4096, 100, 50, 50, 0, 0, 0, 0, 255))

    monkeypatch.setenv("DISK_MONITOR_PATH", str(tmp_path))
    monkeypatch.setattr(server_monitor.os, "statvfs", fake_statvfs)

    assert server_monitor.disk_usage_percent() == pytest.approx(50.0)
    assert seen == [str(tmp_path)]


# -- NETWORK_CHECK_TARGET --------------------------------------------------------


def test_network_target_default_and_custom(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NETWORK_CHECK_TARGET", raising=False)
    assert network_check_target() == ("1.1.1.1", 53)

    monkeypatch.setenv("NETWORK_CHECK_TARGET", "example.com:443")
    assert network_check_target() == ("example.com", 443)


@pytest.mark.parametrize(
    "value",
    ["nohost", "host:0", "host:70000", "host:abc", "ho st:22", ":22", "u@h:22", "h:²"],
)
def test_network_target_rejects_bad_values_without_echo(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NETWORK_CHECK_TARGET", value)

    with pytest.raises(RuntimeError) as error:
        network_check_target()

    assert value not in str(error.value)


def test_reachability_connects_to_the_configured_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NETWORK_CHECK_TARGET", "example.com:443")
    monkeypatch.setattr(
        "builtins.open",
        lambda *args, **kwargs: StringIO(
            "Iface Destination Gateway Flags RefCnt Use Metric Mask\n"
            "eth0 00000000 0101A8C0 0003 0 0 100 00000000\n"
        ),
    )
    with patch("vps_manager.server_monitor.socket.create_connection") as connect:
        connect.return_value.__enter__.return_value = object()
        assert network_reachability() is True
        connect.assert_called_once_with(("example.com", 443), timeout=2.0)


# -- wiring ------------------------------------------------------------------------


def test_bad_network_target_fails_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    from vps_manager.bot import create_dispatcher

    monkeypatch.setenv("NETWORK_CHECK_TARGET", "nonsense")

    with pytest.raises(RuntimeError, match="host:port"):
        create_dispatcher(frozenset({1}), AsyncMock())
