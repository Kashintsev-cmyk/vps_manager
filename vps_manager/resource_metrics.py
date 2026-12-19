"""Extended read-only Linux resource diagnostics."""

from __future__ import annotations

import os
import time


def _read_fields(path: str, keys: set[str]) -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        with open(path, encoding="ascii") as source:
            for line in source:
                parts = line.split()
                if len(parts) >= 2:
                    key = parts[0].rstrip(":")
                    if key in keys:
                        values[key] = int(parts[1])
    except (OSError, ValueError):
        pass
    return values


def _mib(value: int | None) -> float | None:
    return round(value / 1024, 2) if value is not None else None


def memory_details() -> dict[str, object]:
    data = _read_fields(
        "/proc/meminfo",
        {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"},
    )
    total = data.get("SwapTotal")
    free = data.get("SwapFree")
    used = total - free if total is not None and free is not None else None

    percent = round(used / total * 100, 2) if total and used is not None else None

    return {
        "ram_total_mib": _mib(data.get("MemTotal")),
        "ram_available_mib": _mib(data.get("MemAvailable")),
        "swap_total_mib": _mib(total),
        "swap_used_mib": _mib(used),
        "swap_free_mib": _mib(free),
        "swap_used_percent": percent,
    }


def pressure(resource: str) -> dict[str, float] | None:
    if resource not in {"cpu", "memory", "io"}:
        return None

    values: dict[str, float] = {}
    try:
        with open(f"/proc/pressure/{resource}", encoding="ascii") as source:
            for line in source:
                parts = line.split()
                if not parts:
                    continue
                category = parts[0]
                for item in parts[1:]:
                    key, _, value = item.partition("=")
                    if key in {"avg10", "avg60", "avg300"}:
                        values[f"{category}_{key}_percent"] = float(value)
    except (OSError, ValueError):
        return None

    return values or None


def swap_activity() -> dict[str, float | None]:
    keys = {"pswpin", "pswpout"}
    first = _read_fields("/proc/vmstat", keys)
    started = time.monotonic()

    time.sleep(1)

    second = _read_fields("/proc/vmstat", keys)
    elapsed = time.monotonic() - started
    page_kib = os.sysconf("SC_PAGE_SIZE") / 1024

    def rate(key: str) -> float | None:
        if key not in first or key not in second:
            return None
        delta = second[key] - first[key]
        if delta < 0 or elapsed <= 0:
            return None
        return round(delta * page_kib / elapsed, 2)

    return {
        "sample_seconds": round(elapsed, 2),
        "swap_in_kib_per_second": rate("pswpin"),
        "swap_out_kib_per_second": rate("pswpout"),
    }


def collect_resource_details() -> dict[str, object]:
    try:
        load = list(os.getloadavg())
    except OSError:
        load = None

    return {
        "memory": memory_details(),
        "load_average_1_5_15_minutes": load,
        "tasks": _read_fields(
            "/proc/stat",
            {"procs_running", "procs_blocked"},
        ),
        "pressure": {
            resource: pressure(resource) for resource in ("cpu", "memory", "io")
        },
        "swap_activity": swap_activity(),
    }
