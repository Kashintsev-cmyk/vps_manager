"""The /analyze command: owner-requested LLM analysis of an anonymized snapshot."""

from __future__ import annotations

import asyncio

from aiogram import Dispatcher
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from vps_manager.alert_service import AlertService
from vps_manager.analysis import MAX_QUESTION_CHARS, AnalysisConfig, AnalysisError, ask
from vps_manager.context import BotContext
from vps_manager.diagnostics import collect_snapshot
from vps_manager.telegram_format import render_telegram_html
from vps_manager.ui import log_diagnostic_failure, split_message

ANALYSIS_COOLDOWN_SECONDS = 60
USAGE_TEXT = (
    "Пример: /analyze Почему VPS тормозит?\n"
    "Вопрос и обезличенная сводка метрик передаются настроенной LLM. "
    "Не указывайте токены, пароли или другую личную информацию."
)


def register(dispatcher: Dispatcher, ctx: BotContext, alerts: AlertService) -> None:
    analysis_lock = asyncio.Lock()
    last_request: float | None = None

    @dispatcher.message(Command("analyze"))
    async def analyze_handler(message: Message, command: CommandObject) -> None:
        nonlocal last_request
        if not await ctx.guard(message):
            return
        question = (command.args or "").strip()
        if not question:
            await message.answer(USAGE_TEXT)
            return
        if len(question) > MAX_QUESTION_CHARS:
            await message.answer("Слишком длинный вопрос (максимум 1000 символов).")
            return
        try:
            config = AnalysisConfig.from_env()
        except AnalysisError as exc:
            await message.answer(str(exc))
            return
        if config is None:
            await message.answer("LLM не включена. Настройте её в .env.")
            return
        now = asyncio.get_running_loop().time()
        if analysis_lock.locked() or (
            last_request is not None and now - last_request < ANALYSIS_COOLDOWN_SECONDS
        ):
            await message.answer("Анализ уже выполняется или ещё действует лимит 60 с.")
            return
        async with analysis_lock:
            last_request = now
            await message.answer(
                "⏳ Собираю обезличенную сводку и отправляю её вместе с вопросом "
                "настроенной модели…"
            )
            try:
                async with ctx.diagnostic_slot():
                    snapshot = await asyncio.to_thread(collect_snapshot)
                    snapshot["alerts"] = alerts.summary()
                answer = await ask(config, question, snapshot)
            except AnalysisError as exc:
                await message.answer(str(exc))
                return
            except Exception:
                await message.answer(log_diagnostic_failure("analyze"))
                return
            for chunk in split_message(
                "ИИ-рекомендация; проверьте перед применением. "
                "Бот ничего не изменял.\n\n" + answer
            ):
                await message.answer(render_telegram_html(chunk), parse_mode="HTML")
