"""Authorization tests for the Telegram bot."""

from __future__ import annotations

from unittest.mock import AsyncMock

from aiogram.enums import ChatType
from aiogram.types import Chat, Message, User

from vps_manager.bot import create_dispatcher
from vps_manager.context import is_private_chat_authorized


def test_authorized_user_must_use_their_private_chat() -> None:
    allowed = frozenset({123})

    assert is_private_chat_authorized(123, 123, ChatType.PRIVATE, allowed)
    assert not is_private_chat_authorized(123, -100, ChatType.SUPERGROUP, allowed)
    assert not is_private_chat_authorized(123, 456, ChatType.PRIVATE, allowed)
    assert not is_private_chat_authorized(456, 456, ChatType.PRIVATE, allowed)
    assert not is_private_chat_authorized(None, 123, ChatType.PRIVATE, allowed)


async def test_direct_diagnostic_commands_reject_unauthorized_user() -> None:
    bot = AsyncMock()
    dispatcher = create_dispatcher(frozenset({123}), bot)
    handler = next(
        handler.callback
        for handler in dispatcher.message.handlers
        if getattr(handler.callback, "__name__", "") == "status_handler"
    )
    message = AsyncMock(spec=Message)
    message.answer = AsyncMock()
    message.chat = Chat(id=456, type=ChatType.PRIVATE)
    message.from_user = User(id=456, is_bot=False, first_name="test")

    await handler(message)

    message.answer.assert_awaited_once_with("Доступ запрещён.")


async def test_new_diagnostics_reject_unauthorized_user() -> None:
    from aiogram.filters import CommandObject

    bot = AsyncMock()
    dispatcher = create_dispatcher(frozenset({123}), bot)
    handlers = {
        handler.callback.__name__: handler.callback
        for handler in dispatcher.message.handlers
    }
    message = AsyncMock(spec=Message)
    message.answer = AsyncMock()
    message.chat = Chat(id=456, type=ChatType.PRIVATE)
    message.from_user = User(id=456, is_bot=False, first_name="test")

    await handlers["cleanup_handler"](message)
    await handlers["analyze_handler"](
        message, CommandObject(prefix="/", command="analyze", args="CPU?")
    )

    assert message.answer.await_count == 2
    assert all(
        call.args == ("Доступ запрещён.",) for call in message.answer.await_args_list
    )


async def test_status_callback_uses_owner_not_bot_as_actor() -> None:
    from unittest.mock import patch

    from aiogram.types import CallbackQuery

    fake_bot = AsyncMock()
    dispatcher = create_dispatcher(frozenset({123}), fake_bot)
    handler = next(
        item.callback
        for item in dispatcher.callback_query.handlers
        if item.callback.__name__ == "status_callback"
    )
    message = AsyncMock(spec=Message)
    message.chat = Chat(id=123, type=ChatType.PRIVATE)
    message.from_user = User(id=999, is_bot=True, first_name="bot")
    message.answer = AsyncMock()
    query = AsyncMock(spec=CallbackQuery)
    query.answer = AsyncMock()
    query.message = message
    query.from_user = User(id=123, is_bot=False, first_name="owner")
    with (
        patch("vps_manager.handlers.monitor.cpu_usage_percent", return_value=1.0),
        patch("vps_manager.handlers.monitor.memory_usage_percent", return_value=2.0),
        patch("vps_manager.handlers.monitor.disk_usage_percent", return_value=3.0),
        patch("vps_manager.handlers.monitor.system_uptime_seconds", return_value=4.0),
        patch("vps_manager.handlers.monitor.network_reachability", return_value=True),
    ):
        await handler(query)
    query.answer.assert_awaited_once()
    message.answer.assert_awaited_once()
    assert "CPU: 1.0%" in message.answer.await_args.args[0]
