"""Entry point for local read-only diagnostics."""

from __future__ import annotations

import argparse

from vps_manager.server_monitor import list_checks, run_check


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only VPS diagnostics")
    parser.add_argument("check", nargs="?", help="check ID; omit to list checks")
    args = parser.parse_args()

    if args.check is None:
        for check in list_checks():
            print(f"{check.id:16} {check.label} — {check.description}")
        return

    try:
        result = run_check(args.check)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"{result.check.label} — {result.check.description}")
    if result.output:
        print(result.output, end="" if result.output.endswith("\n") else "\n")
    print("\nЧтобы запустить Telegram-бота: python -m vps_manager.bot")


if __name__ == "__main__":
    main()
