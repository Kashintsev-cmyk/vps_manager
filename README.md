# vps_manager

Read-only ядро мониторинга VPS: предопределённые системные проверки без LLM,
Telegram и команд изменения сервера. Приложение показывает ресурсы и состояние
системы; анализ файлов с LLM — отдельный будущий этап.

## Telegram-бот

В `.env` задайте `TELEGRAM_TOKEN` и `TELEGRAM_USER_ID` (числовые Telegram user ID, через запятую). Секреты не публикуйте и не добавляйте в Git. Пример имён переменных находится в `.env.example`.

Запустить read-only Telegram-бота:

    python -m vps_manager.bot

Для оповещений используйте `/alerts on [cpu|memory|disk|services|all]`, `/alerts off [тип|all]`, `/alerts status`. Проверка раз в минуту; ресурсные уведомления отправляются после превышения порога в течение пяти минут и повторяются при восстановлении. Пороги CPU (85%), RAM (90%) и корневого диска (90%) задаются переменными `CPU_ALERT_THRESHOLD`, `MEMORY_ALERT_THRESHOLD`, `DISK_ALERT_THRESHOLD` в `.env`. Failed systemd-сервисы проверяются отдельно. Оповещения выключены по умолчанию; включённые типы сбрасываются после перезапуска бота.

## Установка

    python3.12 -m venv .venv
    source .venv/bin/activate
    uv pip install -r requirements-dev.txt

## Запуск

Показать доступные проверки:

    python -m vps_manager

Запустить одну read-only проверку:

    python -m vps_manager disk
    python -m vps_manager failed_services

Произвольные команды и операции изменения сервера не поддерживаются.

## Структура

    vps_manager/        # код
    tests/            # pytest
    main.py           # entry point

## Перезапуск (systemd-бот)

Запускайте службу от отдельного непривилегированного пользователя. Храните
`.env` вне Git и ограничьте его чтение владельцем (`chmod 600 .env`); в unit
укажите того же пользователя через `User=` и каталог проекта через
`WorkingDirectory=`. Не запускайте бота от root.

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
