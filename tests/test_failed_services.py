"""Tests for failed systemd unit reporting."""

from __future__ import annotations

import subprocess

import pytest

from vps_manager import server_monitor
from vps_manager.alerts import MAX_LISTED_UNITS, AlertTracker, services_spec


def _fake_systemctl(
    monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int = 0
) -> list[tuple[tuple[str, ...], dict[str, object]]]:
    completed = subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=""
    )
    calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

    def fake_run(argv: tuple[str, ...], **kwargs: object) -> object:
        calls.append((argv, kwargs))
        return completed

    monkeypatch.setattr(server_monitor.subprocess, "run", fake_run)
    return calls


def test_failed_service_names_returns_first_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _fake_systemctl(
        monkeypatch,
        "nginx.service loaded failed failed Nginx\n"
        "foo@bar.service loaded failed failed Foo\n",
    )

    assert server_monitor.failed_service_names() == ["nginx.service", "foo@bar.service"]
    argv, kwargs = calls[0]
    assert "--plain" in argv
    assert kwargs["shell"] is False


def test_failed_service_names_masks_unexpected_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_systemctl(monkeypatch, "<b>x</b> loaded failed failed Evil\n")

    assert server_monitor.failed_service_names() == ["(unrecognized unit)"]
    assert server_monitor.failed_services_count() == 1


def test_failed_service_names_raises_when_systemctl_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_systemctl(monkeypatch, "", returncode=1)

    with pytest.raises(RuntimeError):
        server_monitor.failed_service_names()


def test_services_alert_names_failed_units() -> None:
    spec = services_spec(lambda: ["nginx.service", "foo.service"])

    value = spec.read()
    text = spec.firing_text(value)

    assert value == 2.0
    assert "failed: 2" in text
    assert "• nginx.service" in text
    assert "• foo.service" in text
    assert "journalctl -u ИМЯ" in text


def test_services_alert_limits_listed_units() -> None:
    names = [f"unit{i}.service" for i in range(MAX_LISTED_UNITS + 5)]
    spec = services_spec(lambda: names)

    text = spec.firing_text(spec.read())

    assert names[MAX_LISTED_UNITS - 1] in text
    assert names[MAX_LISTED_UNITS] not in text
    assert "… и ещё 5" in text


def test_services_alert_message_comes_through_tracker() -> None:
    spec = services_spec(lambda: ["nginx.service"])
    tracker = AlertTracker(0.0)

    message = tracker.update(spec, spec.read(), now=0.0)

    assert message is not None
    assert "nginx.service" in message
