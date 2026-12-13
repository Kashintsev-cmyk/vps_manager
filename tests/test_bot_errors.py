"""Tests for safe diagnostic failure reporting."""

from __future__ import annotations

import logging

from vps_manager.bot import _log_diagnostic_failure


def test_diagnostic_failure_does_not_log_exception_or_secret(caplog) -> None:
    with caplog.at_level(logging.ERROR):
        response = _log_diagnostic_failure("disk")

    assert response == "Не удалось выполнить проверку. Попробуйте позже."
    assert "Traceback" not in caplog.text
