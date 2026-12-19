"""Configuration validation tests for the Telegram bot."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from vps_manager import bot, config


def test_allowed_user_ids_requires_positive_numeric_ids() -> None:
    assert config.allowed_user_ids("123") == frozenset({123})
    assert config.allowed_user_ids("123, 456") == frozenset({123, 456})

    for value in (None, "", "secret-token", "0", "-123"):
        with pytest.raises(RuntimeError) as error:
            config.allowed_user_ids(value)
        assert "secret-token" not in str(error.value)


def test_threshold_rejects_invalid_values_without_echoing_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_THRESHOLD", "secret-value")
    with pytest.raises(RuntimeError) as error:
        config.threshold_from_env("TEST_THRESHOLD", 85.0)
    assert "secret-value" not in str(error.value)

    monkeypatch.setenv("TEST_THRESHOLD", "101")
    with pytest.raises(RuntimeError, match="between 1 and 100"):
        config.threshold_from_env("TEST_THRESHOLD", 85.0)


def test_startup_without_token_fails_without_exposing_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bot, "load_dotenv", lambda: None)
    monkeypatch.setattr(bot, "first_env", lambda *_: None)
    with pytest.raises(RuntimeError, match="Set TELEGRAM_BOT_TOKEN"):
        asyncio.run(bot.run_bot())


def test_startup_with_invalid_user_id_fails_before_bot_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bot, "load_dotenv", lambda: None)
    monkeypatch.setattr(
        bot,
        "first_env",
        lambda *names: "secret-token" if names[0] == "TELEGRAM_TOKEN" else "invalid-id",
    )
    with (
        patch.object(bot, "Bot") as bot_factory,
        pytest.raises(RuntimeError, match="numeric Telegram user IDs") as error,
    ):
        asyncio.run(bot.run_bot())

    bot_factory.assert_not_called()
    assert "secret-token" not in str(error.value)
