"""Telegram presentation helpers: keyboards and message formatting."""

from __future__ import annotations

import logging

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from vps_manager.server_monitor import CheckResult, list_checks

LOG = logging.getLogger(__name__)
TELEGRAM_MESSAGE_LIMIT = 3900
MENU_TEXT = "Read-only мониторинг VPS. Выберите проверку; бот ничего не изменяет."


def menu_keyboard() -> InlineKeyboardMarkup:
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


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="menu")]]
    )


def detail_keyboard(check_id: str) -> InlineKeyboardMarkup:
    """The "Подробнее" button under an alert: runs one read-only check."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Подробнее", callback_data=f"detail:{check_id}")]
        ]
    )


def format_result(result: CheckResult) -> str:
    lines = [f"{result.check.label} — {result.check.description}"]
    if result.output:
        lines.append(result.output.rstrip())
    if result.error:
        lines.append(f"Ошибка: {result.error}")
    if result.truncated:
        lines.append("(вывод проверки сокращён)")
    return "\n".join(lines)


def split_message(text: str) -> list[str]:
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


def truncate(text: str) -> str:
    """Cut a single-message reply to Telegram's limit."""
    if len(text) > TELEGRAM_MESSAGE_LIMIT:
        return text[: TELEGRAM_MESSAGE_LIMIT - 30] + "\n… результат сокращён"
    return text


def log_diagnostic_failure(check_id: str) -> str:
    """Log only the check id (never the exception) and return the user text."""
    LOG.error("Server diagnostic failed: %s", check_id)
    return "Не удалось выполнить проверку. Попробуйте позже."
