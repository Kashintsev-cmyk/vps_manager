"""Background alert monitoring: owns alert state, the sampling loop and its task."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from vps_manager.alerts import (
    ALERT_NAMES,
    AlertSettings,
    AlertSpec,
    AlertTracker,
    alert_summary,
    default_state_path,
    percent_spec,
    reboot_spec,
    services_spec,
)
from vps_manager.config import cpu_alert_threshold, threshold_from_env
from vps_manager.context import BotContext
from vps_manager.server_monitor import (
    DEFAULT_DISK_THRESHOLD,
    DEFAULT_MEMORY_THRESHOLD,
    cpu_usage_percent,
    disk_usage_percent,
    failed_service_names,
    memory_usage_percent,
    monitored_disk_path,
    reboot_required_packages,
)
from vps_manager.ui import detail_keyboard

LOG = logging.getLogger(__name__)
CPU_ALERT_INTERVAL_SECONDS = 60
ALERT_CONFIRMATION_SECONDS = 300
CPU_ALERT_RECOVERY_THRESHOLD = 75.0
MEMORY_ALERT_RECOVERY_THRESHOLD = 80.0
DISK_ALERT_RECOVERY_THRESHOLD = 85.0
MAX_EVENTS = 20


class AlertService:
    """Single owner of alert settings, trackers, recent events and the loop task."""

    def __init__(self, ctx: BotContext, state_path: Path | None = None) -> None:
        self._ctx = ctx
        self._settings = AlertSettings(state_path or default_state_path())
        self.enabled: set[str] = self._settings.load()
        self.trackers = {
            name: AlertTracker(ALERT_CONFIRMATION_SECONDS) for name in ALERT_NAMES
        }
        self.cpu_threshold = cpu_alert_threshold()
        self.memory_threshold = threshold_from_env(
            "MEMORY_ALERT_THRESHOLD", DEFAULT_MEMORY_THRESHOLD
        )
        self.disk_threshold = threshold_from_env(
            "DISK_ALERT_THRESHOLD", DEFAULT_DISK_THRESHOLD
        )
        self.disk_path = monitored_disk_path()
        self.events: deque[dict[str, object]] = deque(maxlen=MAX_EVENTS)
        self._task: asyncio.Task[None] | None = None

    # -- rules -------------------------------------------------------------

    def specs(self) -> list[AlertSpec]:
        return [
            percent_spec(
                "cpu",
                cpu_usage_percent,
                self.cpu_threshold,
                CPU_ALERT_RECOVERY_THRESHOLD,
                detail_check="top_cpu",
            ),
            percent_spec(
                "memory",
                memory_usage_percent,
                self.memory_threshold,
                MEMORY_ALERT_RECOVERY_THRESHOLD,
                detail_check="top_memory",
            ),
            percent_spec(
                "disk",
                disk_usage_percent,
                self.disk_threshold,
                DISK_ALERT_RECOVERY_THRESHOLD,
                detail_check="disk",
            ),
            services_spec(failed_service_names),
            reboot_spec(reboot_required_packages),
        ]

    def summary(self) -> dict[str, object]:
        """Alert context for the owner-requested LLM analysis."""
        return alert_summary(self.enabled, self.trackers, self.specs(), self.events)

    def status_text(self) -> str:
        enabled = ", ".join(sorted(self.enabled)) or "нет"
        return (
            f"Включены: {enabled}. Порог CPU {self.cpu_threshold:g}%, "
            f"RAM {self.memory_threshold:g}%, диск {self.disk_path} {self.disk_threshold:g}%; "
            "проверка раз в минуту, подтверждение 5 минут."
        )

    # -- commands from the owner --------------------------------------------

    def enable(self, names: set[str]) -> None:
        self.enabled.update(names)
        self._settings.save(self.enabled)
        self._ensure_running()

    async def disable(self, names: set[str]) -> None:
        self.enabled.difference_update(names)
        self._settings.save(self.enabled)
        for name in names:
            self.trackers[name].reset()
        if not self.enabled:
            await self.stop()

    # -- lifecycle -----------------------------------------------------------

    def _ensure_running(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def restore(self) -> None:
        """Resume monitoring after a restart if any alert was enabled."""
        if self.enabled and self._task is None:
            self._ensure_running()

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    # -- the loop --------------------------------------------------------------

    async def _loop(self) -> None:
        specs = self.specs()
        while True:
            await asyncio.sleep(CPU_ALERT_INTERVAL_SECONDS)
            now = asyncio.get_running_loop().time()
            for spec in specs:
                if spec.name in self.enabled:
                    await self._check(spec, now)

    async def _check(self, spec: AlertSpec, now: float) -> None:
        tracker = self.trackers[spec.name]
        try:
            value = await asyncio.to_thread(spec.read)
        except Exception as exc:
            tracker.on_error()
            LOG.error(
                "Could not sample %s for alert (%s)", spec.name, type(exc).__name__
            )
            return
        notification = tracker.update(spec, value, now)
        if not notification:
            return
        self.events.append(
            {
                "at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
                "alert": spec.name,
                "state": "firing" if tracker.active else "resolved",
                "value": round(value, 1),
            }
        )
        markup = (
            detail_keyboard(spec.detail_check)
            if tracker.active and spec.detail_check
            else None
        )
        await self._ctx.notify_users(notification, markup)
