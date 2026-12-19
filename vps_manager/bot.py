"""Telegram interface for read-only VPS diagnostics: wiring and entry point."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand
from dotenv import load_dotenv

from vps_manager.alert_service import AlertService
from vps_manager.config import allowed_user_ids, first_env
from vps_manager.context import BotContext
from vps_manager.handlers import register_all
from vps_manager.heartbeat import HeartbeatConfig, HeartbeatRunner
from vps_manager.server_monitor import network_check_target

LOG = logging.getLogger(__name__)
BOT_COMMANDS = [
    BotCommand(command="start", description="Открыть меню проверок VPS"),
    BotCommand(command="monitor", description="Показать проверки VPS"),
    BotCommand(command="status", description="Сводка состояния VPS"),
    BotCommand(command="disk", description="Проверить диски VPS"),
    BotCommand(command="services", description="Проверить systemd-службы"),
    BotCommand(command="check", description="Запустить проверку по ID"),
    BotCommand(command="alerts", description="Настроить уведомления"),
    BotCommand(command="cleanup", description="Найти кандидатов для очистки"),
    BotCommand(command="analyze", description="ИИ-анализ VPS по запросу"),
]


def create_dispatcher(
    allowed_ids: frozenset[int],
    bot: Bot,
    state_path: Path | None = None,
) -> Dispatcher:
    """Create handlers bound to the configured Telegram user allowlist."""
    network_check_target()  # fail fast on a malformed NETWORK_CHECK_TARGET
    dispatcher = Dispatcher()
    ctx = BotContext(bot, allowed_ids)
    alerts = AlertService(ctx, state_path)
    heartbeat = HeartbeatRunner(HeartbeatConfig.from_env())

    register_all(dispatcher, ctx, alerts)

    async def register_commands(bot: Bot) -> None:
        await bot.set_my_commands(BOT_COMMANDS)

    async def restore_alerts(*_: object) -> None:
        await alerts.restore()

    async def start_heartbeat(*_: object) -> None:
        await heartbeat.start()

    async def announce_start(*_: object) -> None:
        enabled = ", ".join(sorted(alerts.enabled)) or "нет"
        await ctx.notify_users(f"🟢 Бот запущен. Оповещения: {enabled}.")

    async def shutdown_background_tasks(*_: object) -> None:
        await alerts.stop()
        await heartbeat.stop()

    dispatcher.startup.register(register_commands)
    dispatcher.startup.register(restore_alerts)
    dispatcher.startup.register(start_heartbeat)
    dispatcher.startup.register(announce_start)
    dispatcher.shutdown.register(shutdown_background_tasks)
    return dispatcher


async def run_bot() -> None:
    """Load local configuration and start long polling."""
    load_dotenv()
    token = first_env("TELEGRAM_TOKEN", "TELEGRAM_BOT_TOKEN", "BOT_TOKEN")
    if not token:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in .env")
    allowed_ids = allowed_user_ids(
        first_env("TELEGRAM_USER_ID", "ALLOWED_TELEGRAM_IDS", "ALLOWED_USER_IDS")
    )

    bot = Bot(token=token)
    dispatcher = create_dispatcher(allowed_ids, bot)
    try:
        LOG.info("Starting read-only VPS monitoring bot")
        await dispatcher.start_polling(
            bot, allowed_updates=dispatcher.resolve_used_update_types()
        )
    finally:
        await dispatcher.emit_shutdown()
        await bot.session.close()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    asyncio.run(run_bot())


if __name__ == "__main__":
    main()
