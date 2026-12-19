"""Bounded, read-only, non-identifying data for owner-requested analysis."""

from __future__ import annotations

import os
import shutil
import stat
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from vps_manager.resource_metrics import collect_resource_details
from vps_manager.server_monitor import (
    cpu_usage_percent,
    failed_services_count,
    memory_usage_percent,
    system_uptime_seconds,
)

MAX_SCAN_ENTRIES = 5_000
SCAN_SECONDS = 2.0
OLD_TEMP_SECONDS = 7 * 24 * 60 * 60


@dataclass(frozen=True)
class CleanupSummary:
    category: str
    files: int
    allocated_bytes: int
    incomplete: bool
    available: bool


def _scan_directory(
    path: str, category: str, *, min_age: float = 0, suffix: str = ""
) -> CleanupSummary:
    """Inspect immediate regular files only; never follow links or read contents."""
    count, size, incomplete = 0, 0, False
    deadline = time.monotonic() + SCAN_SECONDS
    now = time.time()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return CleanupSummary(category, 0, 0, False, False)
    try:
        with os.scandir(fd) as entries:
            for i, entry in enumerate(entries):
                if i >= MAX_SCAN_ENTRIES or time.monotonic() >= deadline:
                    incomplete = True
                    break
                if suffix and not entry.name.endswith(suffix):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    incomplete = True
                    continue
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or now - info.st_mtime < min_age
                ):
                    continue
                count += 1
                size += info.st_blocks * 512
    except OSError:
        incomplete = True
    finally:
        os.close(fd)
    return CleanupSummary(category, count, size, incomplete, True)


def cleanup_summary() -> tuple[CleanupSummary, ...]:
    """Fixed paths; report only aggregate metadata as candidates for review."""
    return (
        _scan_directory("/var/cache/apt/archives", "APT package cache", suffix=".deb"),
        _scan_directory("/tmp", "Old temporary files", min_age=OLD_TEMP_SECONDS),
        _scan_directory("/var/tmp", "Old /var/tmp files", min_age=OLD_TEMP_SECONDS),
    )


def format_cleanup(rows: tuple[CleanupSummary, ...]) -> str:
    labels = {
        "APT package cache": "Кеш пакетов APT",
        "Old temporary files": "Старые файлы /tmp",
        "Old /var/tmp files": "Старые файлы /var/tmp",
    }
    lines = ["Кандидаты на проверку (не подтверждённый мусор):"]
    for row in rows:
        label = labels[row.category]
        if not row.available:
            lines.append(f"• {label}: каталог отсутствует или недоступен")
            continue
        partial = " (неполный результат)" if row.incomplete else ""
        lines.append(
            f"• {label}: {row.files} файлов, "
            f"{row.allocated_bytes / 1024**2:.1f} МиБ{partial}"
        )
    lines.append(
        "Указан ориентировочный размер занятых блоков. "
        "Временные файлы могут использоваться даже после 7 дней. "
        "Проверяются только обычные файлы непосредственно в этих каталогах; "
        "ничего не удалено."
    )
    return "\n".join(lines)


def _safe(reader: Callable[[], int | float]) -> int | float | None:
    try:
        return reader()
    except Exception:
        # A single missing diagnostic must not make all data unavailable.
        return None


def _swap_usage() -> float:
    values: dict[str, int] = {}
    with open("/proc/meminfo", encoding="ascii") as source:
        for line in source:
            key, _, value = line.partition(":")
            if key in {"SwapTotal", "SwapFree"}:
                values[key] = int(value.split()[0])
    total, free = values["SwapTotal"], values["SwapFree"]
    return round(100 * (total - free) / total, 1) if total else 0.0


def collect_snapshot() -> dict[str, object]:
    """No file names, usernames, process names, IP addresses, or logs."""
    disk_percent: float | None
    free_mib: float | None
    try:
        usage = shutil.disk_usage("/")
        disk_percent = round(usage.used / usage.total * 100, 1)
        free_mib = round(usage.free / 1024**2, 1)
    except (OSError, ZeroDivisionError):
        disk_percent = None
        free_mib = None
    return {
        "measured_at_utc": datetime.now(UTC).isoformat(),
        "cpu_percent": _safe(cpu_usage_percent),
        "memory_percent": _safe(memory_usage_percent),
        "resource_details": collect_resource_details(),
        "root_disk_percent": disk_percent,
        "root_disk_free_mib": free_mib,
        "load_1min": _safe(lambda: os.getloadavg()[0]),
        "logical_cpus": os.cpu_count(),
        "uptime_seconds": _safe(system_uptime_seconds),
        "failed_systemd_units": _safe(failed_services_count),
        "cleanup": [asdict(row) for row in cleanup_summary()],
    }
