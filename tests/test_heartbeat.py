"""Tests for the optional outbound heartbeat."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock, patch

import pytest

from vps_manager import heartbeat
from vps_manager.heartbeat import HeartbeatConfig, HeartbeatError

SECRET_URL = "https://hc-ping.example/00000000-secret-uuid"


def test_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HEARTBEAT_URL", raising=False)

    assert HeartbeatConfig.from_env() is None


def test_valid_https_url_with_default_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HEARTBEAT_URL", SECRET_URL)

    config = HeartbeatConfig.from_env()

    assert config is not None
    assert config.url == SECRET_URL
    assert config.interval_seconds == heartbeat.DEFAULT_INTERVAL_SECONDS
    assert "secret-uuid" not in repr(config)


@pytest.mark.parametrize(
    "url",
    [
        "http://hc-ping.example/secret-uuid",
        "https://user:pass@hc-ping.example/secret-uuid",
        "ftp://hc-ping.example/secret-uuid",
        "not a url secret-uuid",
    ],
)
def test_invalid_url_is_rejected_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("HEARTBEAT_URL", url)

    with pytest.raises(HeartbeatError) as error:
        HeartbeatConfig.from_env()

    assert "secret-uuid" not in str(error.value)


def test_loopback_http_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEARTBEAT_URL", "http://127.0.0.1:8080/ping")

    assert HeartbeatConfig.from_env() is not None


@pytest.mark.parametrize("value", ["abc", "5", "99999"])
def test_invalid_interval_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("HEARTBEAT_URL", SECRET_URL)
    monkeypatch.setenv("HEARTBEAT_INTERVAL_SECONDS", value)

    with pytest.raises(HeartbeatError):
        HeartbeatConfig.from_env()


def _fake_session(status: int) -> MagicMock:
    response = MagicMock()
    response.status = status
    session = MagicMock()
    session.get.return_value.__aenter__.return_value = response
    return session


async def test_ping_once_uses_bounded_non_redirecting_get() -> None:
    config = HeartbeatConfig(SECRET_URL, 300.0)
    session = _fake_session(200)
    with patch("vps_manager.heartbeat.aiohttp.ClientSession") as factory:
        factory.return_value.__aenter__.return_value = session
        assert await heartbeat.ping_once(config) is True

    assert session.get.call_args.kwargs["allow_redirects"] is False
    assert factory.call_args.kwargs["timeout"].total == heartbeat.PING_TIMEOUT_SECONDS


async def test_ping_once_fails_on_server_error() -> None:
    config = HeartbeatConfig(SECRET_URL, 300.0)
    with patch("vps_manager.heartbeat.aiohttp.ClientSession") as factory:
        factory.return_value.__aenter__.return_value = _fake_session(500)
        assert await heartbeat.ping_once(config) is False


async def test_ping_once_fails_on_timeout() -> None:
    config = HeartbeatConfig(SECRET_URL, 300.0)
    with patch("vps_manager.heartbeat.aiohttp.ClientSession") as factory:
        factory.return_value.__aenter__.side_effect = TimeoutError
        assert await heartbeat.ping_once(config) is False


async def test_loop_logs_only_state_changes_and_never_the_url(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    results = iter([False, False, True, True])

    async def fake_ping(config: HeartbeatConfig) -> bool:
        return next(results)

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(heartbeat, "ping_once", fake_ping)
    caplog.set_level(logging.INFO, logger="vps_manager.heartbeat")

    with pytest.raises(asyncio.CancelledError):
        await heartbeat.heartbeat_loop(
            HeartbeatConfig(SECRET_URL, 60.0), sleep=fake_sleep
        )

    messages = [record.getMessage() for record in caplog.records]
    assert messages == ["Heartbeat ping failed", "Heartbeat ping restored"]
    assert sleeps == [60.0] * 4
    assert "secret-uuid" not in caplog.text
