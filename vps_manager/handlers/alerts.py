"""The /alerts command: switch alert types on and off, show status."""

from __future__ import annotations

from aiogram import Dispatcher
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from vps_manager.alert_service import AlertService
from vps_manager.alerts import ALERT_NAMES
from vps_manager.context import BotContext

USAGE_TEXT = (
    "Используйте /alerts on|off [cpu|memory|disk|services|reboot|all] "
    "или /alerts status."
)
UNKNOWN_TYPE_TEXT = (
    "Неизвестный тип. Доступны: cpu, memory, disk, services, reboot или all."
)


def register(dispatcher: Dispatcher, ctx: BotContext, alerts: AlertService) -> None:
    @dispatcher.message(Command("alerts"))
    async def alerts_handler(message: Message, command: CommandObject) -> None:
        if message.chat.type != ChatType.PRIVATE:
            return
        if not await ctx.guard(message):
            return

        parts = ((command.args or "").strip().lower() or "status").split()
        if parts[0] in {"on", "off"}:
            should_enable = parts[0] == "on"
            selected = (
                set(ALERT_NAMES)
                if len(parts) == 1 or parts[1] == "all"
                else set(parts[1:])
            )
            if selected - set(ALERT_NAMES):
                await message.answer(UNKNOWN_TYPE_TEXT)
                return
            labels = ", ".join(sorted(selected))
            if should_enable:
                alerts.enable(selected)
                await message.answer(f"✅ Оповещения включены: {labels}.")
            else:
                await alerts.disable(selected)
                await message.answer(f"🔕 Оповещения выключены: {labels}.")
        elif parts[0] == "status":
            await message.answer(alerts.status_text())
        else:
            await message.answer(USAGE_TEXT)
