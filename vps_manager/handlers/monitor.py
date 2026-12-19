"""Menu, direct checks, status summary and cleanup candidates."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Dispatcher, F
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from vps_manager.context import DENIED_TEXT, BotContext, measured_at
from vps_manager.diagnostics import cleanup_summary, format_cleanup
from vps_manager.server_monitor import (
    cpu_usage_percent,
    disk_usage_percent,
    list_checks,
    memory_usage_percent,
    monitored_disk_path,
    network_reachability,
    system_uptime_seconds,
)
from vps_manager.ui import MENU_TEXT, log_diagnostic_failure, menu_keyboard, truncate

LOG = logging.getLogger(__name__)
UNAVAILABLE_TEXT = "Сообщение недоступно. Отправьте /monitor."


def _is_known_check(check_id: str) -> bool:
    return check_id in {check.id for check in list_checks()}


async def _owner_message(
    ctx: BotContext, query: CallbackQuery, unavailable: str
) -> Message | None:
    """Return the callback's message only for the owner in a private chat."""
    message = query.message
    if not isinstance(message, Message):
        await query.answer(unavailable, show_alert=True)
        return None
    if not await ctx.is_allowed(query.from_user.id, message.chat.id, message.chat.type):
        await query.answer(DENIED_TEXT, show_alert=True)
        return None
    return message


def register(dispatcher: Dispatcher, ctx: BotContext) -> None:
    async def send_menu(message: Message) -> None:
        if message.chat.type != ChatType.PRIVATE:
            return
        if await ctx.guard(message):
            await message.answer(MENU_TEXT, reply_markup=menu_keyboard())

    @dispatcher.message(Command("start"))
    async def start_handler(message: Message) -> None:
        await send_menu(message)

    @dispatcher.message(Command("monitor"))
    async def monitor_handler(message: Message) -> None:
        await send_menu(message)

    async def handle_direct_check(message: Message, check_id: str) -> None:
        if not await ctx.guard(message):
            return
        if not _is_known_check(check_id):
            await message.answer("Проверка недоступна.")
            return
        try:
            await ctx.send_result(message, check_id)
        except Exception:
            await message.answer(log_diagnostic_failure(check_id))

    @dispatcher.message(Command("disk"))
    async def disk_handler(message: Message) -> None:
        await handle_direct_check(message, "disk")

    @dispatcher.message(Command("services"))
    async def services_handler(message: Message) -> None:
        await handle_direct_check(message, "failed_services")

    async def handle_status(message: Message, *, actor_id: int | None = None) -> None:
        if not await ctx.guard(message, actor_id):
            return
        metrics = (
            ("CPU", cpu_usage_percent, "%"),
            ("RAM", memory_usage_percent, "%"),
            (f"Диск {monitored_disk_path()}", disk_usage_percent, "%"),
            ("Uptime", system_uptime_seconds, "с"),
        )
        lines = [f"Состояние локального VPS · измерено {measured_at()}"]
        async with ctx.diagnostic_slot():
            try:
                for label, reader, unit in metrics:
                    try:
                        value = await asyncio.to_thread(reader)
                    except Exception as exc:
                        LOG.error(
                            "Could not sample %s for status (%s)",
                            label,
                            type(exc).__name__,
                        )
                        lines.append(f"{label}: ошибка измерения")
                    else:
                        lines.append(f"{label}: {value:.1f}{unit}")
                try:
                    reachable = await asyncio.to_thread(network_reachability)
                except Exception as exc:
                    LOG.error(
                        "Could not sample network status (%s)", type(exc).__name__
                    )
                    lines.append("Сеть: ошибка проверки")
                else:
                    lines.append(f"Сеть: {'доступна' if reachable else 'недоступна'}")
            finally:
                ctx.mark_diagnostic_finished()
        await message.answer(truncate("\n".join(lines)))

    @dispatcher.message(Command("status"))
    async def status_handler(message: Message) -> None:
        await handle_status(message)

    @dispatcher.message(Command("check"))
    async def check_handler(message: Message, command: CommandObject) -> None:
        if not await ctx.guard(message):
            return
        check_id = (command.args or "").strip()
        if not _is_known_check(check_id):
            await message.answer("Неизвестная проверка. Используйте /monitor.")
            return
        try:
            await ctx.send_result(message, check_id)
        except Exception:
            await message.answer(log_diagnostic_failure(check_id))

    @dispatcher.callback_query(F.data.startswith("check:"))
    async def check_callback(query: CallbackQuery) -> None:
        message = await _owner_message(ctx, query, UNAVAILABLE_TEXT)
        if message is None:
            return
        check_id = (query.data or "").removeprefix("check:")
        if not _is_known_check(check_id):
            await query.answer("Неизвестная проверка.", show_alert=True)
            return
        ctx.invalidate_requests(message)
        await query.answer()
        await ctx.run_and_edit(message, check_id)

    @dispatcher.callback_query(F.data.startswith("detail:"))
    async def detail_callback(query: CallbackQuery) -> None:
        message = await _owner_message(ctx, query, DENIED_TEXT)
        if message is None:
            return
        check_id = (query.data or "").removeprefix("detail:")
        if not _is_known_check(check_id):
            await query.answer("Неизвестная проверка.", show_alert=True)
            return
        await query.answer()
        try:
            await ctx.send_result(message, check_id)
        except Exception:
            await message.answer(log_diagnostic_failure(check_id))

    @dispatcher.callback_query(F.data == "status")
    async def status_callback(query: CallbackQuery) -> None:
        message = await _owner_message(ctx, query, "Сообщение недоступно.")
        if message is None:
            return
        await query.answer()
        await handle_status(message, actor_id=query.from_user.id)

    @dispatcher.callback_query(F.data == "menu")
    async def menu_callback(query: CallbackQuery) -> None:
        message = await _owner_message(ctx, query, UNAVAILABLE_TEXT)
        if message is None:
            return
        ctx.invalidate_requests(message)
        await query.answer()
        await message.edit_text(MENU_TEXT, reply_markup=menu_keyboard())

    async def send_cleanup(message: Message, actor_id: int | None) -> None:
        if not await ctx.guard(message, actor_id):
            return
        try:
            async with ctx.diagnostic_slot():
                rows = await asyncio.to_thread(cleanup_summary)
            await message.answer(format_cleanup(rows))
        except Exception:
            await message.answer(log_diagnostic_failure("cleanup"))

    @dispatcher.message(Command("cleanup"))
    async def cleanup_handler(message: Message) -> None:
        await send_cleanup(message, message.from_user.id if message.from_user else None)

    @dispatcher.callback_query(F.data == "cleanup")
    async def cleanup_callback(query: CallbackQuery) -> None:
        message = await _owner_message(ctx, query, DENIED_TEXT)
        if message is None:
            return
        await query.answer()
        await send_cleanup(message, query.from_user.id)
