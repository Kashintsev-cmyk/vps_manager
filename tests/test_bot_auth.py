"""Authorization tests for the Telegram bot."""

from __future__ import annotations

from aiogram.enums import ChatType

from vps_manager.bot import _is_private_chat_authorized


def test_authorized_user_must_use_their_private_chat() -> None:
    allowed = frozenset({123})

    assert _is_private_chat_authorized(123, 123, ChatType.PRIVATE, allowed)
    assert not _is_private_chat_authorized(123, -100, ChatType.SUPERGROUP, allowed)
    assert not _is_private_chat_authorized(123, 456, ChatType.PRIVATE, allowed)
    assert not _is_private_chat_authorized(456, 456, ChatType.PRIVATE, allowed)
    assert not _is_private_chat_authorized(None, 123, ChatType.PRIVATE, allowed)
