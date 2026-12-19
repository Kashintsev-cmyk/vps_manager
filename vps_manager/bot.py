"""Telegram interface for read-only VPS diagnostics."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv

from vps_manager.alerts import (
    ALERT_NAMES,
    AlertSettings,
    AlertSpec,
    AlertTracker,
    alert_summary,
    default_state_path,
    percent_spec,
    services_spec,
)
from vps_manager.analysis import (
    MAX_QUESTION_CHARS,
    AnalysisConfig,
    AnalysisError,
    ask,
)
from vps_manager.diagnostics import cleanup_summary, collect_snapshot, format_cleanup
from vps_manager.heartbeat import HeartbeatConfig, heartbeat_loop
from vps_manager.server_monitor import (
    DEFAULT_CPU_THRESHOLD,
    DEFAULT_DISK_THRESHOLD,
    DEFAULT_MEMORY_THRESHOLD,
    CheckResult,
    cpu_usage_percent,
    disk_usage_percent,
    failed_service_names,
    list_checks,
    memory_usage_percent,
    network_reachability,
    run_check,
    system_uptime_seconds,
)
from vps_manager.telegram_format import render_telegram_html

LOG = logging.getLogger(__name__)
TELEGRAM_MESSAGE_LIMIT = 3900
CPU_ALERT_INTERVAL_SECONDS = 60
ALERT_CONFIRMATION_SECONDS = 300
CPU_ALERT_RECOVERY_THRESHOLD = 75.0
MEMORY_ALERT_RECOVERY_THRESHOLD = 80.0
DISK_ALERT_RECOVERY_THRESHOLD = 85.0
SERVICES_ALERT_RECOVERY_SECONDS = 300


def _first_env(*names: str) -> str | None:
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return None


def _allowed_user_ids(raw: str | None) -> frozenset[int]:
    if not raw:
        raise RuntimeError(
            "Set TELEGRAM_USER_ID to comma-separated Telegram user IDs in .env"
        )
    try:
        user_ids = frozenset(
            int(item) for item in raw.replace(" ", ",").split(",") if item
        )
    except ValueError as exc:
        raise RuntimeError(
            "ALLOWED_TELEGRAM_IDS must contain numeric Telegram user IDs"
        ) from exc
    if not user_ids or any(user_id <= 0 for user_id in user_ids):
        raise RuntimeError(
            "ALLOWED_TELEGRAM_IDS must contain positive Telegram user IDs"
        )
    return user_ids


def _cpu_alert_threshold() -> float:
    return _threshold_from_env("CPU_ALERT_THRESHOLD", DEFAULT_CPU_THRESHOLD)


def _threshold_from_env(name: str, default: float) -> float:
    raw = _first_env(name)
    if raw is None:
        return default
    try:
        threshold = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number from 1 to 100") from exc
    if not 1 <= threshold <= 100:
        raise RuntimeError(f"{name} must be between 1 and 100")
    return threshold


def _keyboard() -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(text=check.label, callback_data=f"check:{check.id}")
        for check in list_checks()
    ]
    buttons.append(InlineKeyboardButton(text="Сводка", callback_data="status"))
    buttons.append(
        InlineKeyboardButton(text="Кандидаты на очистку", callback_data="cleanup")
    )
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")]]
    )


def _detail_keyboard(check_id: str) -> InlineKeyboardMarkup:
    """The "Подробнее" button under an alert: runs one read-only check."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Подробнее", callback_data=f"detail:{check_id}")]
        ]
    )


def _format_result(result: CheckResult) -> str:
    lines = [f"{result.check.label} — {result.check.description}"]
    if result.output:
        lines.append(result.output.rstrip())
    if result.error:
        lines.append(f"Ошибка: {result.error}")
    if result.truncated:
        lines.append("(вывод проверки сокращён)")
    return "\n".join(lines)


def _split_message(text: str) -> list[str]:
    if len(text) <= TELEGRAM_MESSAGE_LIMIT:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        split_at = remaining.rfind("\n", 0, TELEGRAM_MESSAGE_LIMIT + 1)
        if split_at <= 0:
            split_at = TELEGRAM_MESSAGE_LIMIT
        chunks.append(remaining[:split_at])
        remaining = remaining[split_at:].lstrip("\n")
    return chunks


def _is_private_chat_authorized(
    user_id: int | None,
    chat_id: int,
    chat_type: str,
    allowed_user_ids: frozenset[int],
) -> bool:
    return (
        chat_type == ChatType.PRIVATE
        and user_id is not None
        and user_id == chat_id
        and user_id in allowed_user_ids
    )


def _log_diagnostic_failure(check_id: str) -> str:
    LOG.error("Server diagnostic failed: %s", check_id)
    return "Не удалось выполнить проверку. Попробуйте позже."


def create_dispatcher(
    allowed_user_ids: frozenset[int],
    bot: Bot,
    state_path: Path | None = None,
) -> Dispatcher:
    """Create handlers bound to the configured Telegram user allowlist."""
    dispatcher = Dispatcher()
    bot_commands = [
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

    async def register_commands(bot: Bot) -> None:
        await bot.set_my_commands(bot_commands)

    dispatcher.startup.register(register_commands)

    async def is_allowed(user_id: int | None, chat_id: int, chat_type: str) -> bool:
        return _is_private_chat_authorized(
            user_id, chat_id, chat_type, allowed_user_ids
        )

    async def send_menu(message: Message) -> None:
        if message.chat.type != ChatType.PRIVATE:
            return
        if not await is_allowed(
            message.from_user.id if message.from_user else None,
            message.chat.id,
            message.chat.type,
        ):
            await message.answer("Доступ запрещён.")
            return
        await message.answer(
            "Read-only мониторинг VPS. Выберите проверку; бот ничего не изменяет.",
            reply_markup=_keyboard(),
        )

    active_requests: dict[tuple[int, int], int] = {}
    diagnostic_semaphore = asyncio.Semaphore(1)
    last_diagnostic_request = 0.0
    diagnostic_min_interval = 2.0
    alert_settings = AlertSettings(state_path or default_state_path())
    alerts_enabled: set[str] = alert_settings.load()
    trackers = {name: AlertTracker(ALERT_CONFIRMATION_SECONDS) for name in ALERT_NAMES}
    cpu_threshold = _cpu_alert_threshold()
    memory_threshold = _threshold_from_env(
        "MEMORY_ALERT_THRESHOLD", DEFAULT_MEMORY_THRESHOLD
    )
    disk_threshold = _threshold_from_env("DISK_ALERT_THRESHOLD", DEFAULT_DISK_THRESHOLD)
    alert_task: asyncio.Task[None] | None = None
    heartbeat_config = HeartbeatConfig.from_env()
    heartbeat_task: asyncio.Task[None] | None = None
    analysis_lock = asyncio.Lock()
    alert_events: deque[dict[str, object]] = deque(maxlen=20)
    last_analysis_request: float | None = None

    def next_request_id(message: Message) -> tuple[tuple[int, int], int]:
        key = (message.chat.id, message.message_id)
        request_id = active_requests.get(key, 0) + 1
        active_requests[key] = request_id
        return key, request_id

    async def wait_for_diagnostic_slot() -> None:
        nonlocal last_diagnostic_request
        now = asyncio.get_running_loop().time()
        delay = diagnostic_min_interval - (now - last_diagnostic_request)
        if delay > 0:
            await asyncio.sleep(delay)
        last_diagnostic_request = asyncio.get_running_loop().time()

    async def run_diagnostic(check_id: str) -> CheckResult:
        async with diagnostic_semaphore:
            await wait_for_diagnostic_slot()
            return await asyncio.to_thread(run_check, check_id)

    async def send_result(message: Message, check_id: str) -> None:
        result = await run_diagnostic(check_id)
        timestamp = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        text = f"Измерено: {timestamp}\n{_format_result(result)}"
        for chunk in _split_message(text):
            await message.answer(chunk)

    async def run_and_edit(message: Message, check_id: str) -> None:
        check = next(item for item in list_checks() if item.id == check_id)
        key, request_id = next_request_id(message)
        try:
            await message.edit_text(
                f"⏳ Выполняю проверку: {check.label}…",
                reply_markup=_back_keyboard(),
            )
            result = await run_diagnostic(check_id)
            if active_requests.get(key) != request_id:
                return
            timestamp = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
            text = f"Измерено: {timestamp}\n{_format_result(result)}"
            if len(text) > TELEGRAM_MESSAGE_LIMIT:
                text = text[: TELEGRAM_MESSAGE_LIMIT - 30] + "\n… результат сокращён"
            await message.edit_text(text, reply_markup=_back_keyboard())
        except Exception:
            text = _log_diagnostic_failure(check_id)
            if active_requests.get(key) == request_id:
                try:
                    await message.edit_text(
                        text,
                        reply_markup=_back_keyboard(),
                    )
                except Exception:
                    LOG.error("Could not update diagnostic message")

    @dispatcher.message(Command("alerts"))
    async def alerts_handler(message: Message, command: CommandObject) -> None:
        nonlocal alert_task
        if message.chat.type != ChatType.PRIVATE:
            return
        if not await is_allowed(
            message.from_user.id if message.from_user else None,
            message.chat.id,
            message.chat.type,
        ):
            await message.answer("Доступ запрещён.")
            return

        action = (command.args or "").strip().lower() or "status"
        parts = action.split()
        if parts[0] in {"on", "off"}:
            should_enable = parts[0] == "on"
            selected = (
                set(ALERT_NAMES)
                if len(parts) == 1 or parts[1] == "all"
                else set(parts[1:])
            )
            unknown = selected - set(ALERT_NAMES)
            if unknown:
                await message.answer(
                    "Неизвестный тип. Доступны: cpu, memory, disk, services или all."
                )
                return
            if should_enable:
                alerts_enabled.update(selected)
                alert_settings.save(alerts_enabled)
                if alert_task is None or alert_task.done():
                    alert_task = asyncio.create_task(alert_loop())
                labels = ", ".join(sorted(selected))
                await message.answer(f"✅ Оповещения включены: {labels}.")
            else:
                alerts_enabled.difference_update(selected)
                alert_settings.save(alerts_enabled)
                for name in selected:
                    trackers[name].reset()
                if not alerts_enabled and alert_task is not None:
                    alert_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await alert_task
                    alert_task = None
                await message.answer(
                    f"🔕 Оповещения выключены: {', '.join(sorted(selected))}."
                )
        elif parts[0] == "status":
            enabled = ", ".join(sorted(alerts_enabled)) or "нет"
            await message.answer(
                f"Включены: {enabled}. Порог CPU {cpu_threshold:g}%, "
                f"RAM {memory_threshold:g}%, диск / {disk_threshold:g}%; "
                "проверка раз в минуту, подтверждение 5 минут."
            )
        else:
            await message.answer(
                "Используйте /alerts on|off [cpu|memory|disk|services|all] "
                "или /alerts status."
            )

    def alert_specs() -> list[AlertSpec]:
        return [
            percent_spec(
                "cpu",
                cpu_usage_percent,
                cpu_threshold,
                CPU_ALERT_RECOVERY_THRESHOLD,
                detail_check="top_cpu",
            ),
            percent_spec(
                "memory",
                memory_usage_percent,
                memory_threshold,
                MEMORY_ALERT_RECOVERY_THRESHOLD,
                detail_check="top_memory",
            ),
            percent_spec(
                "disk",
                disk_usage_percent,
                disk_threshold,
                DISK_ALERT_RECOVERY_THRESHOLD,
                detail_check="disk",
            ),
            services_spec(failed_service_names),
        ]

    async def alert_loop() -> None:
        specs = alert_specs()
        while True:
            await asyncio.sleep(CPU_ALERT_INTERVAL_SECONDS)
            now = asyncio.get_running_loop().time()
            for spec in specs:
                if spec.name not in alerts_enabled:
                    continue
                tracker = trackers[spec.name]
                try:
                    value = await asyncio.to_thread(spec.read)
                except Exception as exc:
                    tracker.on_error()
                    LOG.error(
                        "Could not sample %s for alert (%s)",
                        spec.name,
                        type(exc).__name__,
                    )
                    continue
                notification = tracker.update(spec, value, now)
                if notification:
                    alert_events.append(
                        {
                            "at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
                            "alert": spec.name,
                            "state": "firing" if tracker.active else "resolved",
                            "value": round(value, 1),
                        }
                    )
                    markup = (
                        _detail_keyboard(spec.detail_check)
                        if tracker.active and spec.detail_check
                        else None
                    )
                    await notify_users(notification, markup)

    async def notify_users(
        text: str, reply_markup: InlineKeyboardMarkup | None = None
    ) -> None:
        for user_id in allowed_user_ids:
            try:
                await bot.send_message(user_id, text, reply_markup=reply_markup)
            except Exception as exc:
                LOG.error("Could not send monitoring alert (%s)", type(exc).__name__)

    async def restore_alerts(*_: object) -> None:
        nonlocal alert_task
        if alerts_enabled and alert_task is None:
            alert_task = asyncio.create_task(alert_loop())

    async def start_heartbeat(*_: object) -> None:
        nonlocal heartbeat_task
        if heartbeat_config is not None and heartbeat_task is None:
            heartbeat_task = asyncio.create_task(heartbeat_loop(heartbeat_config))

    async def announce_start(*_: object) -> None:
        enabled = ", ".join(sorted(alerts_enabled)) or "нет"
        await notify_users(f"🟢 Бот запущен. Оповещения: {enabled}.")

    dispatcher.startup.register(restore_alerts)
    dispatcher.startup.register(start_heartbeat)
    dispatcher.startup.register(announce_start)

    @dispatcher.message(Command("start"))
    async def start_handler(message: Message) -> None:
        await send_menu(message)

    @dispatcher.message(Command("monitor"))
    async def monitor_handler(message: Message) -> None:
        await send_menu(message)

    async def handle_direct_check(message: Message, check_id: str) -> None:
        if message.chat.type != ChatType.PRIVATE or not await is_allowed(
            message.from_user.id if message.from_user else None,
            message.chat.id,
            message.chat.type,
        ):
            await message.answer("Доступ запрещён.")
            return
        if check_id not in {check.id for check in list_checks()}:
            await message.answer("Проверка недоступна.")
            return
        try:
            await send_result(message, check_id)
        except Exception:
            await message.answer(_log_diagnostic_failure(check_id))

    @dispatcher.message(Command("disk"))
    async def disk_handler(message: Message) -> None:
        await handle_direct_check(message, "disk")

    @dispatcher.message(Command("services"))
    async def services_handler(message: Message) -> None:
        await handle_direct_check(message, "failed_services")

    async def handle_status(message: Message, *, actor_id: int | None = None) -> None:
        nonlocal last_diagnostic_request
        if message.chat.type != ChatType.PRIVATE or not await is_allowed(
            actor_id
            if actor_id is not None
            else (message.from_user.id if message.from_user else None),
            message.chat.id,
            message.chat.type,
        ):
            await message.answer("Доступ запрещён.")
            return
        measured_at = datetime.now(UTC).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
        metrics = (
            ("CPU", cpu_usage_percent, "%"),
            ("RAM", memory_usage_percent, "%"),
            ("Диск /", disk_usage_percent, "%"),
            ("Uptime", system_uptime_seconds, "с"),
        )
        lines = [f"Состояние локального VPS · измерено {measured_at}"]
        async with diagnostic_semaphore:
            await wait_for_diagnostic_slot()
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
                last_diagnostic_request = asyncio.get_running_loop().time()
        text = "\n".join(lines)
        if len(text) > TELEGRAM_MESSAGE_LIMIT:
            text = text[: TELEGRAM_MESSAGE_LIMIT - 30] + "\n… результат сокращён"
        await message.answer(text)

    @dispatcher.message(Command("status"))
    async def status_handler(message: Message) -> None:
        await handle_status(message)

    @dispatcher.message(Command("check"))
    async def check_handler(message: Message, command: CommandObject) -> None:
        if not await is_allowed(
            message.from_user.id if message.from_user else None,
            message.chat.id,
            message.chat.type,
        ):
            await message.answer("Доступ запрещён.")
            return
        check_id = (command.args or "").strip()
        if check_id not in {check.id for check in list_checks()}:
            await message.answer("Неизвестная проверка. Используйте /monitor.")
            return
        try:
            await send_result(message, check_id)
        except Exception:
            await message.answer(_log_diagnostic_failure(check_id))

    @dispatcher.callback_query(F.data.startswith("check:"))
    async def check_callback(query: CallbackQuery) -> None:
        if not query.message or not isinstance(query.message, Message):
            await query.answer(
                "Сообщение недоступно. Отправьте /monitor.", show_alert=True
            )
            return
        if not await is_allowed(
            query.from_user.id, query.message.chat.id, query.message.chat.type
        ):
            await query.answer("Доступ запрещён.", show_alert=True)
            return
        check_id = (query.data or "").removeprefix("check:")
        if check_id not in {check.id for check in list_checks()}:
            await query.answer("Неизвестная проверка.", show_alert=True)
            return
        if query.message and isinstance(query.message, Message):
            key = (query.message.chat.id, query.message.message_id)
            active_requests[key] = active_requests.get(key, 0) + 1
            await query.answer()
            await run_and_edit(query.message, check_id)
        else:
            await query.answer(
                "Сообщение недоступно. Отправьте /monitor.", show_alert=True
            )

    @dispatcher.callback_query(F.data.startswith("detail:"))
    async def detail_callback(query: CallbackQuery) -> None:
        if not isinstance(query.message, Message) or not await is_allowed(
            query.from_user.id, query.message.chat.id, query.message.chat.type
        ):
            await query.answer("Доступ запрещён.", show_alert=True)
            return
        check_id = (query.data or "").removeprefix("detail:")
        if check_id not in {check.id for check in list_checks()}:
            await query.answer("Неизвестная проверка.", show_alert=True)
            return
        await query.answer()
        try:
            await send_result(query.message, check_id)
        except Exception:
            await query.message.answer(_log_diagnostic_failure(check_id))

    @dispatcher.callback_query(F.data == "status")
    async def status_callback(query: CallbackQuery) -> None:
        if not query.message or not isinstance(query.message, Message):
            await query.answer("Сообщение недоступно.", show_alert=True)
            return
        if not await is_allowed(
            query.from_user.id, query.message.chat.id, query.message.chat.type
        ):
            await query.answer("Доступ запрещён.", show_alert=True)
            return
        await query.answer()
        await handle_status(query.message, actor_id=query.from_user.id)

    @dispatcher.callback_query(F.data == "menu")
    async def menu_callback(query: CallbackQuery) -> None:
        if not query.message or not isinstance(query.message, Message):
            await query.answer(
                "Сообщение недоступно. Отправьте /monitor.", show_alert=True
            )
            return
        if not await is_allowed(
            query.from_user.id, query.message.chat.id, query.message.chat.type
        ):
            await query.answer("Доступ запрещён.", show_alert=True)
            return
        if query.message and isinstance(query.message, Message):
            key = (query.message.chat.id, query.message.message_id)
            active_requests[key] = active_requests.get(key, 0) + 1
            await query.answer()
            await query.message.edit_text(
                "Read-only мониторинг VPS. Выберите проверку; бот ничего не изменяет.",
                reply_markup=_keyboard(),
            )
        else:
            await query.answer(
                "Сообщение недоступно. Отправьте /monitor.", show_alert=True
            )

    async def send_cleanup(message: Message, actor_id: int | None) -> None:
        if not await is_allowed(actor_id, message.chat.id, message.chat.type):
            await message.answer("Доступ запрещён.")
            return
        try:
            async with diagnostic_semaphore:
                await wait_for_diagnostic_slot()
                rows = await asyncio.to_thread(cleanup_summary)
            await message.answer(format_cleanup(rows))
        except Exception:
            await message.answer(_log_diagnostic_failure("cleanup"))

    @dispatcher.message(Command("cleanup"))
    async def cleanup_handler(message: Message) -> None:
        await send_cleanup(message, message.from_user.id if message.from_user else None)

    @dispatcher.callback_query(F.data == "cleanup")
    async def cleanup_callback(query: CallbackQuery) -> None:
        if not isinstance(query.message, Message) or not await is_allowed(
            query.from_user.id, query.message.chat.id, query.message.chat.type
        ):
            await query.answer("Доступ запрещён.", show_alert=True)
            return
        await query.answer()
        await send_cleanup(query.message, query.from_user.id)

    @dispatcher.message(Command("analyze"))
    async def analyze_handler(message: Message, command: CommandObject) -> None:
        nonlocal last_analysis_request
        if not await is_allowed(
            message.from_user.id if message.from_user else None,
            message.chat.id,
            message.chat.type,
        ):
            await message.answer("Доступ запрещён.")
            return
        question = (command.args or "").strip()
        if not question:
            await message.answer(
                "Пример: /analyze Почему VPS тормозит?\n"
                "Вопрос и обезличенная сводка метрик передаются настроенной LLM. "
                "Не указывайте токены, пароли или другую личную информацию."
            )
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
            last_analysis_request is not None and now - last_analysis_request < 60
        ):
            await message.answer("Анализ уже выполняется или ещё действует лимит 60 с.")
            return
        async with analysis_lock:
            last_analysis_request = now
            await message.answer(
                "⏳ Собираю обезличенную сводку и отправляю её вместе с вопросом "
                "настроенной модели…"
            )
            try:
                async with diagnostic_semaphore:
                    await wait_for_diagnostic_slot()
                    snapshot = await asyncio.to_thread(collect_snapshot)
                    snapshot["alerts"] = alert_summary(
                        alerts_enabled, trackers, alert_specs(), alert_events
                    )
                answer = await ask(config, question, snapshot)
            except AnalysisError as exc:
                await message.answer(str(exc))
                return
            except Exception:
                await message.answer(_log_diagnostic_failure("analyze"))
                return
            for chunk in _split_message(
                "ИИ-рекомендация; проверьте перед применением. "
                "Бот ничего не изменял.\n\n" + answer
            ):
                await message.answer(render_telegram_html(chunk), parse_mode="HTML")

    @dispatcher.message()
    async def fallback_handler(message: Message) -> None:
        if await is_allowed(
            message.from_user.id if message.from_user else None,
            message.chat.id,
            message.chat.type,
        ):
            await message.answer(
                "Используйте /monitor для проверки, /cleanup для кандидатов на очистку "
                "или /analyze <вопрос> для ИИ-анализа."
            )
        else:
            await message.answer("Доступ запрещён.")

    async def shutdown_alert_task(*_: object) -> None:
        nonlocal alert_task, heartbeat_task
        for task in (alert_task, heartbeat_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        heartbeat_task = None

    dispatcher.shutdown.register(shutdown_alert_task)
    return dispatcher


async def run_bot() -> None:
    """Load local configuration and start long polling."""
    load_dotenv()
    token = _first_env("TELEGRAM_TOKEN", "TELEGRAM_BOT_TOKEN", "BOT_TOKEN")
    if not token:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in .env")
    allowed_user_ids = _allowed_user_ids(
        _first_env("TELEGRAM_USER_ID", "ALLOWED_TELEGRAM_IDS", "ALLOWED_USER_IDS")
    )

    bot = Bot(token=token)
    dispatcher = create_dispatcher(allowed_user_ids, bot)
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
