"""Tests for the "Подробнее" button wiring and startup notification."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from aiogram.enums import ChatType
from aiogram.filters import CommandObject
from aiogram.types import CallbackQuery, Chat, Message, User

from vps_manager import alert_service
from vps_manager.alerts import percent_spec, services_spec
from vps_manager.bot import create_dispatcher
from vps_manager.server_monitor import CheckResult, list_checks
from vps_manager.ui import detail_keyboard

DETAIL_CHECKS = {"top_cpu", "top_memory", "disk", "failed_services"}


def test_detail_checks_exist_in_the_check_allowlist() -> None:
    assert {check.id for check in list_checks()} >= DETAIL_CHECKS


def test_specs_carry_their_detail_check() -> None:
    assert percent_spec("cpu", lambda: 0.0, 85.0, 75.0).detail_check == ""
    assert (
        percent_spec("cpu", lambda: 0.0, 85.0, 75.0, "top_cpu").detail_check
        == "top_cpu"
    )
    assert services_spec(lambda: []).detail_check == "failed_services"


def test_detail_keyboard_callback_fits_telegram_limit() -> None:
    for check_id in DETAIL_CHECKS:
        button = detail_keyboard(check_id).inline_keyboard[0][0]

        assert button.callback_data == f"detail:{check_id}"
        assert len(button.callback_data.encode()) <= 64


def _handler(dispatcher: object, name: str) -> object:
    observers = (
        dispatcher.callback_query.handlers,  # type: ignore[attr-defined]
        dispatcher.message.handlers,  # type: ignore[attr-defined]
        dispatcher.startup.handlers,  # type: ignore[attr-defined]
        dispatcher.shutdown.handlers,  # type: ignore[attr-defined]
    )
    return next(
        item.callback
        for handlers in observers
        for item in handlers
        if item.callback.__name__ == name
    )


def _query(user_id: int, chat_id: int, data: str) -> tuple[AsyncMock, AsyncMock]:
    message = AsyncMock(spec=Message)
    message.chat = Chat(id=chat_id, type=ChatType.PRIVATE)
    message.answer = AsyncMock()
    query = AsyncMock(spec=CallbackQuery)
    query.answer = AsyncMock()
    query.message = message
    query.data = data
    query.from_user = User(id=user_id, is_bot=False, first_name="test")
    return query, message


async def test_detail_callback_rejects_unauthorized_user() -> None:
    dispatcher = create_dispatcher(frozenset({123}), AsyncMock())
    handler = _handler(dispatcher, "detail_callback")
    query, message = _query(user_id=456, chat_id=456, data="detail:top_cpu")

    await handler(query)  # type: ignore[operator]

    query.answer.assert_awaited_once_with("Доступ запрещён.", show_alert=True)
    message.answer.assert_not_awaited()


async def test_detail_callback_rejects_unknown_check() -> None:
    dispatcher = create_dispatcher(frozenset({123}), AsyncMock())
    handler = _handler(dispatcher, "detail_callback")
    query, message = _query(user_id=123, chat_id=123, data="detail:rm_rf")

    await handler(query)  # type: ignore[operator]

    query.answer.assert_awaited_once_with("Неизвестная проверка.", show_alert=True)
    message.answer.assert_not_awaited()


async def test_detail_callback_sends_check_result_as_new_message() -> None:
    dispatcher = create_dispatcher(frozenset({123}), AsyncMock())
    handler = _handler(dispatcher, "detail_callback")
    query, message = _query(user_id=123, chat_id=123, data="detail:top_cpu")
    check = next(item for item in list_checks() if item.id == "top_cpu")
    result = CheckResult(
        check=check, output="PID COMM %CPU\n1 python 99.0", returncode=0
    )

    with patch("vps_manager.context.run_check", return_value=result):
        await handler(query)  # type: ignore[operator]

    query.answer.assert_awaited_once_with()
    message.answer.assert_awaited_once()
    assert "python" in message.answer.await_args.args[0]
    message.edit_text.assert_not_called()


async def test_startup_announces_enabled_alerts_to_the_owner() -> None:
    bot = AsyncMock()
    dispatcher = create_dispatcher(frozenset({123}), bot)
    announce = _handler(dispatcher, "announce_start")

    await announce()  # type: ignore[operator]

    bot.send_message.assert_awaited_once()
    assert bot.send_message.await_args.args[0] == 123
    assert "🟢" in bot.send_message.await_args.args[1]


async def _wait_for_sends(bot: AsyncMock, count: int) -> None:
    for _ in range(300):
        if bot.send_message.await_count >= count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"expected {count} messages, got {bot.send_message.await_count}"
    )


async def test_firing_alert_has_detail_button_and_resolution_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reading = {"cpu": 99.0}
    monkeypatch.setattr(alert_service, "ALERT_CONFIRMATION_SECONDS", 0)
    monkeypatch.setattr(alert_service, "CPU_ALERT_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(alert_service, "cpu_usage_percent", lambda: reading["cpu"])
    bot = AsyncMock()
    dispatcher = create_dispatcher(frozenset({123}), bot)
    message = AsyncMock(spec=Message)
    message.chat = Chat(id=123, type=ChatType.PRIVATE)
    message.from_user = User(id=123, is_bot=False, first_name="owner")
    message.answer = AsyncMock()

    await _handler(dispatcher, "alerts_handler")(  # type: ignore[operator]
        message, CommandObject(prefix="/", command="alerts", args="on cpu")
    )
    try:
        await _wait_for_sends(bot, 1)
        firing = bot.send_message.await_args_list[0]
        assert firing.args[0] == 123
        assert "CPU" in firing.args[1]
        button = firing.kwargs["reply_markup"].inline_keyboard[0][0]
        assert button.callback_data == "detail:top_cpu"

        reading["cpu"] = 10.0
        await _wait_for_sends(bot, 2)
        resolved = bot.send_message.await_args_list[1]
        assert "нормализовался" in resolved.args[1]
        assert resolved.kwargs["reply_markup"] is None
    finally:
        await _handler(dispatcher, "shutdown_background_tasks")()  # type: ignore[operator]
