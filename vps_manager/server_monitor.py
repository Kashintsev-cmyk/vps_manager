"""Read-only server diagnostics using a fixed command allowlist."""

from __future__ import annotations

import os
import re
import socket
import subprocess  # nosec B404 # used only for fixed, shell-free diagnostics
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    """A predefined diagnostic check; arguments are never user-controlled."""

    id: str
    label: str
    description: str
    argv: tuple[str, ...]


@dataclass(frozen=True)
class CheckResult:
    """Bounded result of running one diagnostic check."""

    check: Check
    output: str
    returncode: int | None
    error: str | None = None
    timed_out: bool = False
    truncated: bool = False


CHECKS: tuple[Check, ...] = (
    Check("disk", "Диск", "Использование файловых систем", ("df", "-h")),
    Check("memory", "Память", "ОЗУ и swap", ("free", "-h")),
    Check("load", "Нагрузка", "Load average и время работы", ("uptime",)),
    Check(
        "top_cpu",
        "Процессы CPU",
        "Процессы с наибольшей нагрузкой CPU",
        ("ps", "-eo", "pid,comm,%cpu", "--sort=-%cpu"),
    ),
    Check(
        "top_memory",
        "Процессы памяти",
        "Процессы с наибольшим потреблением памяти",
        ("ps", "-eo", "pid,comm,%mem", "--sort=-%mem"),
    ),
    Check("kernel", "Ядро", "Версия ядра и архитектура", ("uname", "-srmo")),
    Check("ports", "Порты", "Слушающие TCP/UDP сокеты", ("ss", "-tuln")),
    Check(
        "services",
        "Сервисы",
        "Активные системные службы",
        (
            "systemctl",
            "list-units",
            "--type=service",
            "--state=running",
            "--no-pager",
            "--no-legend",
        ),
    ),
    Check(
        "failed_services",
        "Ошибки служб",
        "Службы в состоянии failed",
        ("systemctl", "--failed", "--no-pager", "--no-legend"),
    ),
)

_CHECK_BY_ID = {check.id: check for check in CHECKS}
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 15.0
MAX_OUTPUT_CHARS = 12_000
DEFAULT_CPU_THRESHOLD = 85.0
DEFAULT_MEMORY_THRESHOLD = 90.0
DEFAULT_DISK_THRESHOLD = 90.0
DEFAULT_NETWORK_TARGET = ("1.1.1.1", 53)
REBOOT_REQUIRED_FILE = "/run/reboot-required"
MAX_LISTED_PACKAGES_READ = 8192
_HOSTNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
_PORT = re.compile(r"[0-9]{1,5}")
_PACKAGE_NAME = re.compile(r"[a-z0-9][a-z0-9+.:~-]{0,100}")


def monitored_disk_path() -> str:
    """Directory whose filesystem is watched (DISK_MONITOR_PATH, default "/")."""
    raw = os.getenv("DISK_MONITOR_PATH", "").strip() or "/"
    if len(raw) > 4096 or not raw.startswith("/") or not os.path.isdir(raw):
        raise RuntimeError("DISK_MONITOR_PATH must be an existing absolute directory")
    return os.path.normpath(raw)


def network_check_target() -> tuple[str, int]:
    """TCP endpoint for the reachability check (NETWORK_CHECK_TARGET=host:port)."""
    raw = os.getenv("NETWORK_CHECK_TARGET", "").strip()
    if not raw:
        return DEFAULT_NETWORK_TARGET
    host, separator, port_text = raw.rpartition(":")
    if (
        not separator
        or not _HOSTNAME.fullmatch(host)
        or not _PORT.fullmatch(port_text)
        or not 1 <= int(port_text) <= 65535
    ):
        raise RuntimeError("NETWORK_CHECK_TARGET must look like host:port")
    return host, int(port_text)


def cpu_usage_percent() -> float:
    """Measure total CPU utilization over a short sampling window."""
    with open("/proc/stat", encoding="ascii") as stat_file:
        first = _cpu_times(stat_file.readline())
    time.sleep(0.2)
    with open("/proc/stat", encoding="ascii") as stat_file:
        second = _cpu_times(stat_file.readline())

    return _cpu_percent_from_times(first, second)


def _cpu_times(line: str) -> tuple[int, ...]:
    fields = line.split()
    if not fields or fields[0] != "cpu" or len(fields) < 5:
        raise RuntimeError("Could not read aggregate CPU counters from /proc/stat")
    return tuple(int(value) for value in fields[1:])


def _cpu_percent_from_times(first: tuple[int, ...], second: tuple[int, ...]) -> float:
    # guest and guest_nice are already included in user and nice.
    total_delta = sum(second[:8]) - sum(first[:8])
    idle_delta = (second[3] + second[4]) - (first[3] + first[4])
    if total_delta <= 0:
        return 0.0
    return max(0.0, min(100.0, 100.0 * (total_delta - idle_delta) / total_delta))


def memory_usage_percent() -> float:
    """Return used memory percentage from /proc/meminfo."""
    values: dict[str, int] = {}
    with open("/proc/meminfo", encoding="ascii") as meminfo:
        for line in meminfo:
            key, separator, value = line.partition(":")
            if separator and key in {"MemTotal", "MemAvailable"}:
                values[key] = int(value.strip().split()[0])
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", 0)
    if total <= 0 or "MemAvailable" not in values:
        raise RuntimeError("Could not read memory totals from /proc/meminfo")
    return max(0.0, min(100.0, 100.0 * (total - available) / total))


def disk_usage_percent(path: str | None = None) -> float:
    """Return utilization like `df`: used / (used + space available to users)."""
    stats = os.statvfs(path or monitored_disk_path())
    used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
    available = stats.f_bavail * stats.f_frsize
    if used + available <= 0:
        raise RuntimeError("Could not read disk usage")
    return used / (used + available) * 100


def system_uptime_seconds() -> float:
    """Return uptime from the kernel monotonic clock."""
    try:
        with open("/proc/uptime", encoding="ascii") as uptime_file:
            value = uptime_file.readline().split()[0]
        return float(value)
    except (OSError, ValueError, IndexError):
        raise RuntimeError("Could not read system uptime") from None


def network_reachability() -> bool:
    """Check the configured network route using a bounded TCP attempt."""
    try:
        with open("/proc/net/route", encoding="ascii") as route_file:
            routes = [line.split() for line in route_file.readlines()[1:]]
        has_default_route = any(
            len(fields) > 7 and fields[1] == "00000000" and int(fields[3], 16) & 1
            for fields in routes
        )
    except (OSError, ValueError):
        raise RuntimeError("Could not read local network routes") from None
    if not has_default_route:
        return False

    try:
        with socket.create_connection(network_check_target(), timeout=2.0):
            return True
    except OSError:
        return False


_UNIT_NAME = re.compile(r"[A-Za-z0-9:_.@\\-]{1,200}")


def failed_service_names() -> list[str]:
    """Return failed systemd unit names without invoking a shell."""
    completed = subprocess.run(  # nosec B603 # fixed diagnostic argv
        ("systemctl", "--failed", "--no-legend", "--no-pager", "--plain"),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        shell=False,
        timeout=DEFAULT_TIMEOUT_SECONDS,
        cwd="/",
        text=True,
        errors="replace",
    )
    if completed.returncode != 0:
        raise RuntimeError("Could not query failed systemd units")
    names: list[str] = []
    for line in completed.stdout.splitlines():
        fields = line.split()
        if fields:
            name = fields[0]
            names.append(name if _UNIT_NAME.fullmatch(name) else "(unrecognized unit)")
    return names


def reboot_required_packages() -> list[str] | None:
    """Return None when no reboot is pending, else the packages that asked for it.

    Debian and Ubuntu create /run/reboot-required (and a .pkgs list) after
    updates such as a new kernel. Only the flag and package names are read.
    """
    try:
        os.stat(REBOOT_REQUIRED_FILE)
    except FileNotFoundError:
        return None
    except OSError:
        raise RuntimeError("Could not check the reboot-required flag") from None
    names: list[str] = []
    try:
        with open(
            REBOOT_REQUIRED_FILE + ".pkgs", encoding="utf-8", errors="replace"
        ) as pkgs_file:
            lines = pkgs_file.read(MAX_LISTED_PACKAGES_READ).splitlines()
    except OSError:
        return names
    for line in lines:
        name = line.strip()
        if name:
            name = name if _PACKAGE_NAME.fullmatch(name) else "(unrecognized package)"
            if name not in names:
                names.append(name)
    return names


def failed_services_count() -> int:
    """Return the number of failed systemd units."""
    return len(failed_service_names())


def list_checks() -> tuple[Check, ...]:
    """Return available checks in display order."""
    return CHECKS


def run_check(
    check_id: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> CheckResult:
    """Run one allowlisted read-only check; arbitrary commands are not accepted."""
    check = _CHECK_BY_ID.get(check_id)
    if check is None:
        raise ValueError(f"Unknown diagnostic check: {check_id}")
    if not 0 < timeout <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"timeout must be between 0 and {MAX_TIMEOUT_SECONDS} seconds")

    try:
        completed = subprocess.run(  # nosec B603 # fixed diagnostic argv
            check.argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            shell=False,
            timeout=timeout,
            cwd="/",
            text=True,
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        output = _as_text(exc.stdout)
        return CheckResult(
            check=check,
            output=_limit_output(output)[0],
            returncode=None,
            error=f"Проверка превысила таймаут {timeout:g} с.",
            timed_out=True,
            truncated=len(output) > MAX_OUTPUT_CHARS,
        )
    except OSError as exc:
        return CheckResult(
            check=check,
            output="",
            returncode=None,
            error=f"Не удалось запустить проверку: {exc.strerror or exc.__class__.__name__}",
        )

    output, truncated = _limit_output(completed.stdout)
    error = None
    if completed.returncode:
        stderr = _as_text(completed.stderr).strip()
        error = (
            stderr[:1000]
            if stderr
            else f"Команда завершилась с кодом {completed.returncode}."
        )
    return CheckResult(
        check=check,
        output=output,
        returncode=completed.returncode,
        error=error,
        truncated=truncated,
    )


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def _limit_output(output: str) -> tuple[str, bool]:
    if len(output) <= MAX_OUTPUT_CHARS:
        return output, False
    return output[:MAX_OUTPUT_CHARS] + "\n… вывод сокращён", True
