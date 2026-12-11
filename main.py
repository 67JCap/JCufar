"""JCufar command line.

Commands: setup | rules validate | check | run [--once] [--dry-run] | parse FILE |
          status | stop [--force]

User-facing text is Russian, code is English. Only the standard library is imported
at module level, so `setup` and `check` work (and explain what is missing)
even when the dependencies are not installed yet.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
RULES_PATH = PROJECT_ROOT / "rules.yaml"
VERSION = "0.2.1"

RULES_TEMPLATE = '''\
# JCufar rules
#
# Example:
# rules:
#   - id: item-1
#     name: "Item"
#     query: "item"
#     region: "Minsk"
#     max_price_byn: 500
#     interval_minutes: 5
#     enabled: true

rules: []
'''


def _console_safe() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


# ----------------------------------------------------------------------
def cmd_setup() -> int:
    print("=== JCufar: подготовка ===")
    for folder in ("data", "logs"):
        (PROJECT_ROOT / folder).mkdir(exist_ok=True)
    if RULES_PATH.exists():
        print(f"  rules.yaml уже существует - не трогаю: {RULES_PATH}")
    else:
        RULES_PATH.write_text(RULES_TEMPLATE, encoding="utf-8-sig")
        print(f"  Создан rules.yaml: {RULES_PATH}")
    print("  Дальше: откройте rules.yaml в Блокноте, поправьте ссылки и цены под себя,")
    print("  затем запустите check.bat (проверка) и start.bat (запуск).")
    return 0


def cmd_rules_validate() -> int:
    from core.rules import describe_rule, format_problems, has_errors, load_rules

    rules, problems = load_rules(RULES_PATH)
    if problems:
        print(format_problems(problems))
    print(f"Правил загружено: {len(rules)}")
    for rule in rules:
        for line in describe_rule(rule):
            print("  " + line)
    return 1 if has_errors(problems) else 0


def cmd_check() -> int:
    from core.report import run_checks

    return run_checks(PROJECT_ROOT, RULES_PATH)


def cmd_menu() -> int:
    from core.menu import run_settings_menu

    return run_settings_menu(PROJECT_ROOT, RULES_PATH)


def cmd_status() -> int:
    from core.report import print_status

    return print_status(PROJECT_ROOT, RULES_PATH)


def cmd_stop(force: bool) -> int:
    from core.control import request_stop

    return request_stop(PROJECT_ROOT, force=force)


def cmd_run(once: bool, dry_run: bool) -> int:
    from core.logsetup import setup_logging
    from core.monitor import Monitor

    if dry_run:
        return Monitor(PROJECT_ROOT, RULES_PATH).dry_run()
    setup_logging(PROJECT_ROOT / "logs")
    return Monitor(PROJECT_ROOT, RULES_PATH).run(once=once)


def cmd_parse(file_name: str, rule_id: str | None) -> int:
    """Offline check: parse a saved Kufar page and show what the parser (and a rule) would see."""
    from core.filters import filter_listings
    from core.rules import load_rules
    from output.text_file import format_local, format_price
    from sources.base import SourceError
    from sources.kufar import parse_listings

    path = Path(file_name)
    try:
        html = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"Не удалось прочитать файл {path}: {exc}")
        return 1
    try:
        listings = parse_listings(html)
    except SourceError as exc:
        print(f"Страница не распознана: {exc}")
        return 1
    print(f"Объявлений на странице: {len(listings)}")

    selected = listings
    if rule_id:
        rules, _ = load_rules(RULES_PATH)
        rule = next((r for r in rules if r.id == rule_id), None)
        if rule is None:
            print(f"Правило «{rule_id}» не найдено в rules.yaml")
            return 1
        selected = filter_listings(listings, rule)
        print(f"Подходят под правило «{rule.name}»: {len(selected)}")
    for item in selected:
        print(f"  {format_price(item.price_minor)} | {item.title} | {item.region} | {format_local(item.published_at.isoformat() if item.published_at else None)}")
        print(f"      {item.url}")
        if item.description:
            print(f"      Описание: {item.description}")
    return 0


# ----------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py", description="JCufar - мониторинг новых объявлений на kufar.by"
    )
    parser.add_argument("--version", action="version", version=f"JCufar {VERSION}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("setup", help="создать rules.yaml (если его нет), папки data и logs")
    rules = sub.add_parser("rules", help="работа с правилами")
    rules_sub = rules.add_subparsers(dest="rules_cmd")
    rules_sub.add_parser("validate", help="проверить rules.yaml")
    sub.add_parser("check", help="проверить установку (без обращения к сайту)")

    run = sub.add_parser("run", help="запустить мониторинг")
    run.add_argument("--once", action="store_true", help="одна проверка всех правил и выход")
    run.add_argument(
        "--dry-run", action="store_true", help="пробный запуск: запрос выполняется, но ничего не сохраняется"
    )

    parse = sub.add_parser("parse", help="проверить разбор сохранённой страницы Куфара (без сети)")
    parse.add_argument("file", help="файл .htm/.html, сохранённый из браузера")
    parse.add_argument("--rule", help="показать только объявления, подходящие под правило с этим id")

    sub.add_parser("menu", help="открыть интерактивное меню настроек")
    sub.add_parser("status", help="показать состояние")
    stop = sub.add_parser("stop", help="остановить запущенный мониторинг")
    stop.add_argument("--force", action="store_true", help="завершить процесс принудительно, если не отвечает")
    return parser


def main(argv: list[str] | None = None) -> int:
    _console_safe()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "setup":
            return cmd_setup()
        if args.command == "rules":
            if args.rules_cmd == "validate":
                return cmd_rules_validate()
            print("Использование: main.py rules validate")
            return 2
        if args.command == "check":
            return cmd_check()
        if args.command == "run":
            return cmd_run(args.once, args.dry_run)
        if args.command == "parse":
            return cmd_parse(args.file, args.rule)
        if args.command == "menu":
            return cmd_menu()
        if args.command == "status":
            return cmd_status()
        if args.command == "stop":
            return cmd_stop(args.force)
    except KeyboardInterrupt:
        print("\nПрервано пользователем.")
        return 130
    except ImportError as exc:
        print(f"Не хватает библиотеки: {exc}. Запустите install.bat (или: pip install -r requirements.txt).")
        return 1

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
