"""Alert rules, state tracking and persisted settings (single source of truth)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

LOG = logging.getLogger(__name__)
ALERT_NAMES = ("cpu", "memory", "disk", "services", "reboot")
PERCENT_ALERT_NAMES = ("cpu", "memory", "disk")
DEFAULT_STATE_FILE = "state/alerts.json"
MAX_LISTED_UNITS = 10


@dataclass(frozen=True)
class AlertSpec:
    """One alert rule: how to measure, when it fires, when it recovers."""

    name: str
    read: Callable[[], float]
    threshold: float  # fires when value >= threshold
    recovery: float  # resolves when value < recovery (hysteresis)
    firing_text: Callable[[float], str]
    resolved_text: Callable[[float], str]
    detail_check: str = ""  # read-only check id behind the "Подробнее" button


def percent_spec(
    name: str,
    read: Callable[[], float],
    threshold: float,
    recovery_limit: float,
    detail_check: str = "",
) -> AlertSpec:
    """Percent-based rule (CPU, RAM, disk) with a recovery margin below threshold."""
    return AlertSpec(
        name=name,
        read=read,
        threshold=threshold,
        recovery=min(recovery_limit, threshold * 0.95),
        detail_check=detail_check,
        firing_text=lambda value: (
            f"⚠️ {name.upper()} выше порога: {value:.1f}% "
            f"(порог {threshold:g}%, не менее 5 минут)."
        ),
        resolved_text=lambda value: f"✅ {name.upper()} нормализовался: {value:.1f}%.",
    )


def services_spec(read_failed_units: Callable[[], list[str]]) -> AlertSpec:
    """Failed systemd units: fires at 1 or more, resolves at 0."""
    last_units: list[str] = []

    def read() -> float:
        nonlocal last_units
        last_units = read_failed_units()
        return float(len(last_units))

    def firing(value: float) -> str:
        shown = last_units[:MAX_LISTED_UNITS]
        lines = [f"⚠️ Юнитов systemd в состоянии failed: {int(value)}"]
        lines.extend(f"• {name}" for name in shown)
        if len(last_units) > len(shown):
            lines.append(f"… и ещё {len(last_units) - len(shown)}")
        lines.append(
            "Подробности вручную: systemctl status ИМЯ, journalctl -u ИМЯ -n 50"
        )
        return "\n".join(lines)

    return AlertSpec(
        name="services",
        read=read,
        threshold=1.0,
        recovery=1.0,
        firing_text=firing,
        resolved_text=lambda _value: "✅ Failed-сервисов больше нет.",
        detail_check="failed_services",
    )


def reboot_spec(read_packages: Callable[[], list[str] | None]) -> AlertSpec:
    """Pending reboot after updates: fires while the flag exists, resolves at 0."""
    last_packages: list[str] = []

    def read() -> float:
        nonlocal last_packages
        packages = read_packages()
        last_packages = packages or []
        return 0.0 if packages is None else 1.0

    def firing(_value: float) -> str:
        shown = last_packages[:MAX_LISTED_UNITS]
        lines = ["🔄 Серверу нужна перезагрузка после обновлений."]
        if shown:
            lines.append("Пакеты: " + ", ".join(shown))
            if len(last_packages) > len(shown):
                lines.append(f"… и ещё {len(last_packages) - len(shown)}")
        lines.append("Перезагрузите в удобное время; бот ничего не перезагружает.")
        return "\n".join(lines)

    return AlertSpec(
        name="reboot",
        read=read,
        threshold=1.0,
        recovery=1.0,
        firing_text=firing,
        resolved_text=lambda _value: "✅ Перезагрузка больше не требуется.",
    )


class AlertTracker:
    """Debounce one alert: confirm a breach for a while, then fire once."""

    def __init__(self, confirmation_seconds: float) -> None:
        self._confirmation_seconds = confirmation_seconds
        self.high_since: float | None = None
        self.active = False

    def reset(self) -> None:
        self.high_since = None
        self.active = False

    def on_error(self) -> None:
        """A failed measurement cancels a pending breach but keeps an active alert."""
        self.high_since = None

    def update(self, spec: AlertSpec, value: float, now: float) -> str | None:
        """Feed one measurement; return a notification text when state changes."""
        if value >= spec.threshold:
            if self.high_since is None:
                self.high_since = now
            if not self.active and now - self.high_since >= self._confirmation_seconds:
                self.active = True
                return spec.firing_text(value)
            return None
        self.high_since = None
        if self.active and value < spec.recovery:
            self.active = False
            return spec.resolved_text(value)
        return None


def default_state_path() -> Path:
    override = os.getenv("VPS_MANAGER_STATE_FILE", "").strip()
    return Path(override or DEFAULT_STATE_FILE)


class AlertSettings:
    """Enabled alert types persisted in a tiny JSON file (mode 600)."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> set[str]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            enabled = raw["enabled"]
            if not isinstance(enabled, list):
                raise TypeError
            return {name for name in enabled if name in ALERT_NAMES}
        except FileNotFoundError:
            return set()
        except (OSError, ValueError, KeyError, TypeError):
            LOG.error("Could not read alert settings; alerts start disabled")
            return set()

    def save(self, enabled: set[str]) -> bool:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp_name = tempfile.mkstemp(
                dir=self._path.parent, prefix=".alerts-", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                    json.dump({"enabled": sorted(enabled)}, tmp_file)
                os.replace(tmp_name, self._path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
                raise
        except OSError as exc:
            LOG.error("Could not save alert settings (%s)", type(exc).__name__)
            return False
        return True


def alert_summary(
    enabled: Iterable[str],
    trackers: Mapping[str, AlertTracker],
    specs: Sequence[AlertSpec],
    events: Iterable[Mapping[str, object]],
) -> dict[str, object]:
    """Alert context for owner-requested LLM analysis: names and numbers only."""
    return {
        "enabled": sorted(enabled),
        "firing_now": sorted(
            name for name, tracker in trackers.items() if tracker.active
        ),
        "thresholds_percent": {
            spec.name: spec.threshold
            for spec in specs
            if spec.name in PERCENT_ALERT_NAMES
        },
        "events_since_bot_restart": [dict(event) for event in events],
    }
