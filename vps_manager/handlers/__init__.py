"""Telegram handlers, grouped by feature and registered on one dispatcher."""

from __future__ import annotations

from aiogram import Dispatcher
from aiogram.types import Message

from vps_manager.alert_service import AlertService
from vps_manager.context import BotContext
from vps_manager.handlers import alerts as alerts_handlers
from vps_manager.handlers import analyze as analyze_handlers
from vps_manager.handlers import monitor as monitor_handlers

HELP_TEXT = (
    "Используйте /monitor для проверки, /cleanup для кандидатов на очистку "
    "или /analyze <вопрос> для ИИ-анализа."
)


def register_all(dispatcher: Dispatcher, ctx: BotContext, alerts: AlertService) -> None:
    alerts_handlers.register(dispatcher, ctx, alerts)
    monitor_handlers.register(dispatcher, ctx)
    analyze_handlers.register(dispatcher, ctx, alerts)

    # The catch-all handler must be registered last.
    @dispatcher.message()
    async def fallback_handler(message: Message) -> None:
        if await ctx.guard(message):
            await message.answer(HELP_TEXT)
