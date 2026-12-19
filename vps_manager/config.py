"""Environment configuration helpers (no secrets are ever echoed in errors)."""

from __future__ import annotations

import os

from vps_manager.server_monitor import DEFAULT_CPU_THRESHOLD


def first_env(*names: str) -> str | None:
    """Return the first non-empty environment variable among ``names``."""
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return None


def allowed_user_ids(raw: str | None) -> frozenset[int]:
    """Parse the owner allowlist; error messages never contain the raw value."""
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


def threshold_from_env(name: str, default: float) -> float:
    """Read a percent threshold in the 1..100 range from the environment."""
    raw = first_env(name)
    if raw is None:
        return default
    try:
        threshold = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a number from 1 to 100") from exc
    if not 1 <= threshold <= 100:
        raise RuntimeError(f"{name} must be between 1 and 100")
    return threshold


def cpu_alert_threshold() -> float:
    return threshold_from_env("CPU_ALERT_THRESHOLD", DEFAULT_CPU_THRESHOLD)
