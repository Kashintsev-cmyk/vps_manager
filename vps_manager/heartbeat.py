"""Optional outbound heartbeat (dead-man's switch), e.g. healthchecks.io.

Off by default. The bot sends an empty GET to the configured URL every few
minutes; the external service alerts the owner when the pings stop. No server
data is sent. The URL is a secret (the service identifies you by it), so it is
never logged or echoed in errors.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp

LOG = logging.getLogger(__name__)
DEFAULT_INTERVAL_SECONDS = 300.0
MIN_INTERVAL_SECONDS = 30.0
MAX_INTERVAL_SECONDS = 3600.0
PING_TIMEOUT_SECONDS = 10


class HeartbeatError(RuntimeError):
    """Invalid heartbeat settings; the message never contains the URL."""


@dataclass(frozen=True)
class HeartbeatConfig:
    url: str = field(repr=False)
    interval_seconds: float

    @classmethod
    def from_env(cls) -> HeartbeatConfig | None:
        url = os.getenv("HEARTBEAT_URL", "").strip()
        if not url:
            return None
        try:
            parsed = urlsplit(url)
            local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            valid = (
                bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and not parsed.fragment
                and (parsed.scheme == "https" or (local and parsed.scheme == "http"))
            )
        except ValueError:
            valid = False
        if not valid:
            raise HeartbeatError(
                "Проверьте HEARTBEAT_URL в .env: нужен HTTPS "
                "(HTTP разрешён только для loopback)."
            )
        raw = os.getenv("HEARTBEAT_INTERVAL_SECONDS", "").strip()
        try:
            interval = float(raw) if raw else DEFAULT_INTERVAL_SECONDS
        except ValueError:
            raise HeartbeatError(
                "HEARTBEAT_INTERVAL_SECONDS must be a number"
            ) from None
        if not MIN_INTERVAL_SECONDS <= interval <= MAX_INTERVAL_SECONDS:
            raise HeartbeatError(
                f"HEARTBEAT_INTERVAL_SECONDS must be between "
                f"{MIN_INTERVAL_SECONDS:g} and {MAX_INTERVAL_SECONDS:g}"
            )
        return cls(url, interval)


async def ping_once(config: HeartbeatConfig) -> bool:
    """One bounded GET without redirects; True only for a 2xx answer."""
    try:
        async with (
            aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=PING_TIMEOUT_SECONDS),
                trust_env=False,
            ) as session,
            session.get(config.url, allow_redirects=False) as response,
        ):
            return bool(200 <= response.status < 300)
    except (aiohttp.ClientError, TimeoutError, OSError):
        return False


async def heartbeat_loop(
    config: HeartbeatConfig,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Ping forever; log only when the state changes, never the URL."""
    failing = False
    while True:
        ok = await ping_once(config)
        if not ok and not failing:
            LOG.error("Heartbeat ping failed")
        elif ok and failing:
            LOG.info("Heartbeat ping restored")
        failing = not ok
        await sleep(config.interval_seconds)


class HeartbeatRunner:
    """Owns the optional heartbeat task: start once, stop on shutdown."""

    def __init__(self, config: HeartbeatConfig | None) -> None:
        self._config = config
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._config is not None and self._task is None:
            self._task = asyncio.create_task(heartbeat_loop(self._config))

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
