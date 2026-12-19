"""Shared runtime state for Telegram handlers: access control and rate limiting."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from aiogram import Bot
from aiogram.enums import ChatType
from aiogram.types import InlineKeyboardMarkup, Message

from vps_manager.server_monitor import CheckResult, list_checks, run_check
from vps_manager.ui import (
    back_keyboard,
    format_result,
    log_diagnostic_failure,
    split_message,
    truncate,
)

LOG = logging.getLogger(__name__)
DENIED_TEXT = "Доступ запрещён."
DIAGNOSTIC_MIN_INTERVAL_SECONDS = 2.0


def is_private_chat_authorized(
    user_id: int | None,
    chat_id: int,
    chat_type: str,
    allowed_user_ids: frozenset[int],
) -> bool:
    """Only an allowlisted user talking to the bot in their own private chat."""
    return (
        chat_type == ChatType.PRIVATE
        and user_id is not None
        and user_id == chat_id
        and user_id in allowed_user_ids
    )


def measured_at() -> str:
    return datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


class BotContext:
    """Everything handlers share: the bot, the owner allowlist, diagnostic gating."""

    def __init__(self, bot: Bot, allowed_user_ids: frozenset[int]) -> None:
        self.bot = bot
        self.allowed_user_ids = allowed_user_ids
        self._active_requests: dict[tuple[int, int], int] = {}
        self._diagnostic_semaphore = asyncio.Semaphore(1)
        self._last_diagnostic_request = 0.0

    # -- access control -------------------------------------------------

    async def is_allowed(
        self, user_id: int | None, chat_id: int, chat_type: str
    ) -> bool:
        return is_private_chat_authorized(
            user_id, chat_id, chat_type, self.allowed_user_ids
        )

    async def guard(self, message: Message, actor_id: int | None = None) -> bool:
        """Answer "access denied" and return False unless the actor is the owner."""
        if actor_id is None and message.from_user:
            actor_id = message.from_user.id
        if await self.is_allowed(actor_id, message.chat.id, message.chat.type):
            return True
        await message.answer(DENIED_TEXT)
        return False

    # -- diagnostics gating (one at a time, at least 2 s apart) ----------

    @contextlib.asynccontextmanager
    async def diagnostic_slot(self) -> AsyncIterator[None]:
        async with self._diagnostic_semaphore:
            loop = asyncio.get_running_loop()
            delay = DIAGNOSTIC_MIN_INTERVAL_SECONDS - (
                loop.time() - self._last_diagnostic_request
            )
            if delay > 0:
                await asyncio.sleep(delay)
            self._last_diagnostic_request = loop.time()
            yield

    def mark_diagnostic_finished(self) -> None:
        self._last_diagnostic_request = asyncio.get_running_loop().time()

    async def run_diagnostic(self, check_id: str) -> CheckResult:
        async with self.diagnostic_slot():
            return await asyncio.to_thread(run_check, check_id)

    # -- sending results --------------------------------------------------

    async def send_result(self, message: Message, check_id: str) -> None:
        result = await self.run_diagnostic(check_id)
        text = f"Измерено: {measured_at()}\n{format_result(result)}"
        for chunk in split_message(text):
            await message.answer(chunk)

    def invalidate_requests(self, message: Message) -> None:
        """Make an in-flight edit of this message stale (the user moved on)."""
        key = (message.chat.id, message.message_id)
        self._active_requests[key] = self._active_requests.get(key, 0) + 1

    async def run_and_edit(self, message: Message, check_id: str) -> None:
        check = next(item for item in list_checks() if item.id == check_id)
        key = (message.chat.id, message.message_id)
        request_id = self._active_requests.get(key, 0) + 1
        self._active_requests[key] = request_id
        try:
            await message.edit_text(
                f"⏳ Выполняю проверку: {check.label}…",
                reply_markup=back_keyboard(),
            )
            result = await self.run_diagnostic(check_id)
            if self._active_requests.get(key) != request_id:
                return
            text = truncate(f"Измерено: {measured_at()}\n{format_result(result)}")
            await message.edit_text(text, reply_markup=back_keyboard())
        except Exception:
            text = log_diagnostic_failure(check_id)
            if self._active_requests.get(key) == request_id:
                try:
                    await message.edit_text(text, reply_markup=back_keyboard())
                except Exception:
                    LOG.error("Could not update diagnostic message")

    # -- notifications ------------------------------------------------------

    async def notify_users(
        self, text: str, reply_markup: InlineKeyboardMarkup | None = None
    ) -> None:
        for user_id in self.allowed_user_ids:
            try:
                await self.bot.send_message(user_id, text, reply_markup=reply_markup)
            except Exception as exc:
                LOG.error("Could not send monitoring alert (%s)", type(exc).__name__)
