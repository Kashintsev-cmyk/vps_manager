# vps_manager

Описание проекта.

## Установка

    python3.12 -m venv .venv
    source .venv/bin/activate
    uv pip install -r requirements-dev.txt

## Запуск

    python -m vps_manager

## Структура

    vps_manager/        # код
    tests/            # pytest
    main.py           # entry point

## Перезапуск (systemd-бот)

Единый способ — `systemctl`; на хосте с `botctl` (обёртка над
`systemctl`/`journalctl`, `/usr/local/bin/botctl`, требует sudo):

    # вариант 1: напрямую systemd (работает всегда)
    sudo systemctl restart vps_manager-bot.service
    sudo systemctl status vps_manager-bot.service

    # вариант 2: через botctl (короче, есть logs/logs-follow)
    sudo botctl restart vps_manager-bot
    sudo botctl status vps_manager-bot
    sudo botctl logs-follow vps_manager-bot

Имя юнита — `<проект>-bot.service` (дефисы, не подчёркивания).
Ошибка `Unit ... could not be found` = имя юнита не совпадает.
После правки кода: рестарт → `status` (active/running) → `logs`
без traceback. Проверки до рестарта: `ruff check .` и `pytest -q`.

## Проверки

    ruff check .            # линт
    ruff format --check .   # форматирование
    mypy                    # типы (конфиг в pyproject.toml)
    pytest -q --cov --cov-report=term-missing  # тесты + покрытие
    bandit -q -r .                 # анализ безопасности
    pip-audit -r requirements-dev.txt  # уязвимости зависимостей
    python -m build                # сборка дистрибутива
