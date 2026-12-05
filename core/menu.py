"""Interactive Russian settings menu for JCufar (`settings.bat` / `main.py menu`)."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable

import yaml

from core.database import Database, DatabaseError
from core.env import load_dotenv
from core.regions import build_search_url, resolve_region
from core.report import print_status, run_checks
from core.rules import format_problems, has_errors, load_rules
from output.telegram import TelegramConfig, TelegramError, TelegramNotifier

_REGION_CHOICES: tuple[tuple[str, str], ...] = (
    ("minsk", "Минск"),
    ("vitebsk", "Витебск"),
    ("brest", "Брест"),
    ("gomel", "Гомель"),
    ("grodno", "Гродно"),
    ("mogilev", "Могилёв"),
    ("minskaya-obl", "Минская область"),
    ("vitebskaya-obl", "Витебская область"),
    ("brestskaya-obl", "Брестская область"),
    ("gomelskaya-obl", "Гомельская область"),
    ("grodnenskaya-obl", "Гродненская область"),
    ("mogilevskaya-obl", "Могилёвская область"),
)


def _mask_token(token: str) -> str:
    if not token:
        return "не задан"
    if len(token) <= 10:
        return "***"
    return f"{token[:6]}...{token[-4:]}"


def _write_env(env_path: Path, updates: dict[str, str]) -> None:
    lines: list[str] = []
    seen: set[str] = set()
    if env_path.is_file():
        for raw in env_path.read_text(encoding="utf-8-sig").splitlines():
            stripped = raw.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key, _, _ = stripped.partition("=")
                key = key.strip()
                if key in updates:
                    lines.append(f"{key}={updates[key]}")
                    seen.add(key)
                    continue
            lines.append(raw)
    for key, val in updates.items():
        if key not in seen:
            lines.append(f"{key}={val}")
    env_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    for key, val in updates.items():
        os.environ[key] = val


def _load_yaml_entries(rules_path: Path) -> list[dict[str, Any]]:
    if not rules_path.is_file():
        return []
    raw = rules_path.read_bytes()
    for enc in ("utf-8-sig", "cp1251"):
        try:
            data = yaml.safe_load(raw.decode(enc))
            break
        except (UnicodeDecodeError, yaml.YAMLError):
            data = None
    if isinstance(data, dict) and isinstance(data.get("rules"), list):
        return [dict(item) for item in data["rules"] if isinstance(item, dict)]
    if isinstance(data, list):
        return [dict(item) for item in data if isinstance(item, dict)]
    return []


def _save_yaml_entries(rules_path: Path, entries: list[dict[str, Any]]) -> None:
    payload = {"rules": entries}
    text = "# Правила JCufar\n" + yaml.safe_dump(
        payload,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    rules_path.write_text(text, encoding="utf-8-sig")


def _slugify_id(text: str, existing: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", text.lower().strip()).strip("-")
    if not base:
        base = "rule"
    candidate = base
    n = 2
    while candidate in existing:
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def _split_csv(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def run_settings_menu(
    project_root: Path,
    rules_path: Path,
    *,
    input_fn: Callable[[str], str] = input,
    out_fn: Callable[[str], None] = print,
    telegram_factory: Callable[[TelegramConfig], TelegramNotifier] = TelegramNotifier,
) -> int:
    """Interactive settings console for JCufar."""
    project_root = Path(project_root)
    rules_path = Path(rules_path)
    env_path = project_root / ".env"
    load_dotenv(env_path)

    def ask(prompt: str) -> str:
        try:
            return input_fn(prompt).strip()
        except EOFError:
            return ""

    while True:
        tg_cfg = TelegramConfig.from_env()
        tg_status = f"настроен (chat_id={tg_cfg.chat_id})" if tg_cfg.is_configured else "не настроен"
        entries = _load_yaml_entries(rules_path)

        out_fn("")
        out_fn("========================================")
        out_fn("          JCufar — Настройки")
        out_fn("========================================")
        out_fn(f"  Telegram: {tg_status}")
        out_fn(f"  Правил в rules.yaml: {len(entries)}")
        out_fn("----------------------------------------")
        out_fn("  1. Настроить Telegram-бота (.env)")
        out_fn("  2. Отправить тестовое сообщение в Telegram")
        out_fn("  3. Добавить правило поиска")
        out_fn("  4. Управление правилами (список / вкл-выкл / удалить)")
        out_fn("  5. Повторить неотправленные уведомления Telegram")
        out_fn("  6. Проверить установку (check)")
        out_fn("  7. Показать состояние (status)")
        out_fn("  0. Выход")
        out_fn("========================================")

        choice = ask("Выберите пункт [0-7]: ")
        if choice in ("0", "q", "exit", ""):
            return 0
        if choice == "1":
            _menu_configure_telegram(env_path, ask, out_fn, telegram_factory)
        elif choice == "2":
            _menu_test_telegram(env_path, out_fn, telegram_factory)
        elif choice == "3":
            _menu_add_rule(rules_path, ask, out_fn)
        elif choice == "4":
            _menu_manage_rules(rules_path, ask, out_fn)
        elif choice == "5":
            _menu_retry_telegram(project_root, env_path, out_fn, telegram_factory)
        elif choice == "6":
            run_checks(project_root, rules_path, out=out_fn)
        elif choice == "7":
            print_status(project_root, rules_path, out=out_fn)
        else:
            out_fn("Неизвестный пункт. Введите цифру от 0 до 7.")


def _menu_configure_telegram(
    env_path: Path,
    ask: Callable[[str], str],
    out_fn: Callable[[str], None],
    telegram_factory: Callable[[TelegramConfig], TelegramNotifier],
) -> None:
    load_dotenv(env_path)
    cur = TelegramConfig.from_env()
    out_fn("")
    out_fn("--- Настройка Telegram ---")
    out_fn("1) Создайте бота у @BotFather (/newbot) и скопируйте токен.")
    out_fn("2) Откройте бота в Telegram и ОБЯЗАТЕЛЬНО нажмите /start (Старт).")
    out_fn("3) Узнайте свой числовой chat_id (например, у @userinfobot).")
    out_fn("")

    token_in = ask(f"Токен бота [{_mask_token(cur.bot_token)}] (Enter = оставить): ")
    new_token = token_in if token_in else cur.bot_token

    chat_in = ask(f"Ваш TELEGRAM_CHAT_ID [{cur.chat_id or 'не задан'}] (Enter = оставить): ")
    new_chat = chat_in if chat_in else cur.chat_id

    dedup_default = "д" if cur.dedup_global else "н"
    dedup_in = ask(f"Не дублировать одно объявление в Telegram между правилами? (д/н) [{dedup_default}]: ").lower()
    if dedup_in in ("н", "n", "no", "нет", "false", "0"):
        dedup_val = "false"
    elif dedup_in in ("д", "y", "yes", "да", "true", "1"):
        dedup_val = "true"
    else:
        dedup_val = "true" if cur.dedup_global else "false"

    _write_env(
        env_path,
        {
            "TELEGRAM_BOT_TOKEN": new_token,
            "TELEGRAM_CHAT_ID": new_chat,
            "TELEGRAM_ENABLED": "true" if (new_token and new_chat) else "false",
            "TELEGRAM_DEDUP_GLOBAL": dedup_val,
        },
    )
    out_fn(f"[ OK ] Настройки сохранены в {env_path.name}.")

    cfg = TelegramConfig.from_env()
    problems = cfg.validate()
    if problems:
        out_fn("[ ВНИМАНИЕ ] " + "; ".join(problems))
        return

    send_now = ask("Отправить тестовое сообщение прямо сейчас? (д/н) [д]: ").lower()
    if send_now in ("", "д", "y", "yes", "да"):
        _menu_test_telegram(env_path, out_fn, telegram_factory)


def _menu_test_telegram(
    env_path: Path,
    out_fn: Callable[[str], None],
    telegram_factory: Callable[[TelegramConfig], TelegramNotifier],
) -> None:
    load_dotenv(env_path, override=True)
    cfg = TelegramConfig.from_env()
    if not cfg.is_configured:
        out_fn("[ ОШИБКА ] Telegram не настроен. Выберите пункт 1.")
        return
    problems = cfg.validate()
    if problems:
        out_fn("[ ОШИБКА ] " + "; ".join(problems))
        return
    try:
        telegram_factory(cfg).send_text("<b>JCufar:</b> тест подключения успешен!")
        out_fn("[ OK ] Тестовое сообщение отправлено в ваш личный чат!")
    except TelegramError as exc:
        out_fn(f"[ ОШИБКА ] {exc}")


def _menu_add_rule(
    rules_path: Path,
    ask: Callable[[str], str],
    out_fn: Callable[[str], None],
) -> None:
    out_fn("")
    out_fn("--- Новое правило поиска ---")
    query = ask("Что искать (например, iPhone 13 или RTX 3060): ")
    if not query:
        out_fn("Отменено: пустой запрос.")
        return

    out_fn("Выберите регион (можно несколько номеров через запятую, например 1,2):")
    out_fn("  0. Вся Беларусь (без фильтра региона)")
    for idx, (_slug, label) in enumerate(_REGION_CHOICES, start=1):
        out_fn(f"  {idx}. {label}")

    reg_raw = ask("Регион [0]: ")
    selected_regions: list[str] = []
    if reg_raw and reg_raw != "0":
        for part in _split_csv(reg_raw):
            if part.isdigit():
                pos = int(part)
                if 1 <= pos <= len(_REGION_CHOICES):
                    selected_regions.append(_REGION_CHOICES[pos - 1][1])
                elif pos != 0:
                    out_fn(f"Пропущен неизвестный номер региона: {part}")
            else:
                try:
                    _slug, display = resolve_region(part)
                    selected_regions.append(display)
                except ValueError as exc:
                    out_fn(f"Регион {part!r}: {exc}")

    name = ask(f"Название правила [{query}]: ") or query
    max_price = ask("Максимальная цена в BYN (Enter = без ограничения): ")
    min_price = ask("Минимальная цена в BYN (Enter = без ограничения): ")
    req_raw = ask("Обязательные слова через запятую (Enter = не задавать): ")
    exc_raw = ask("Слова-исключения через запятую (например: чехол*, стекл*): ")
    interval_raw = ask("Интервал проверки в минутах (минимум 5) [10]: ")

    entries = _load_yaml_entries(rules_path)
    existing_ids = {str(e.get("id", "")).strip() for e in entries}
    rule_id = _slugify_id(query, existing_ids)

    entry: dict[str, Any] = {
        "id": rule_id,
        "name": name,
        "query": query,
    }
    if len(selected_regions) == 1:
        entry["region"] = selected_regions[0]
    elif len(selected_regions) > 1:
        entry["regions"] = selected_regions

    if max_price:
        try:
            entry["max_price_byn"] = int(max_price) if max_price.isdigit() else float(max_price.replace(",", "."))
        except ValueError:
            out_fn("Максимальная цена не распознана, пропущена.")
    if min_price:
        try:
            entry["min_price_byn"] = int(min_price) if min_price.isdigit() else float(min_price.replace(",", "."))
        except ValueError:
            out_fn("Минимальная цена не распознана, пропущена.")
    if req_raw:
        entry["require_words"] = _split_csv(req_raw)
    if exc_raw:
        entry["exclude_words"] = _split_csv(exc_raw)

    interval = 10
    if interval_raw:
        try:
            interval = max(5, int(interval_raw))
        except ValueError:
            interval = 10
    entry["interval_minutes"] = interval
    entry["enabled"] = True

    entries.append(entry)
    _save_yaml_entries(rules_path, entries)

    parsed, problems = load_rules(rules_path)
    if has_errors(problems):
        out_fn(format_problems(problems))
    else:
        preview_url = build_search_url(query, selected_regions[0] if len(selected_regions) == 1 else None)
        out_fn(f"[ OK ] Правило «{name}» ({rule_id}) добавлено. Всего активных целей: {sum(1 for r in parsed if r.enabled)}")
        out_fn(f"       Пример URL: {preview_url}")


def _menu_manage_rules(
    rules_path: Path,
    ask: Callable[[str], str],
    out_fn: Callable[[str], None],
) -> None:
    entries = _load_yaml_entries(rules_path)
    if not entries:
        out_fn("В rules.yaml пока нет правил.")
        return

    out_fn("")
    out_fn("--- Список правил ---")
    for idx, entry in enumerate(entries, start=1):
        enabled = entry.get("enabled", True)
        state = "ВКЛ" if enabled else "ВЫКЛ"
        reg = entry.get("regions") or entry.get("region") or "вся Беларусь"
        target = entry.get("query") or entry.get("url") or "?"
        out_fn(f"  {idx}. [{state}] {entry.get('id', '?')} — {entry.get('name', '?')} ({target} | {reg})")

    raw = ask("Введите номер правила для изменения (или Enter для возврата): ")
    if not raw.isdigit():
        return
    idx = int(raw) - 1
    if not (0 <= idx < len(entries)):
        out_fn("Неверный номер.")
        return

    entry = entries[idx]
    action = ask("Действие: [1] Вкл/Выкл, [2] Удалить, [Enter] Отмена: ")
    if action == "1":
        entry["enabled"] = not bool(entry.get("enabled", True))
        _save_yaml_entries(rules_path, entries)
        out_fn(f"[ OK ] Правило {entry.get('id')} теперь {'включено' if entry['enabled'] else 'выключено'}.")
    elif action == "2":
        removed = entries.pop(idx)
        _save_yaml_entries(rules_path, entries)
        out_fn(f"[ OK ] Правило {removed.get('id')} удалено.")


def _menu_retry_telegram(
    project_root: Path,
    env_path: Path,
    out_fn: Callable[[str], None],
    telegram_factory: Callable[[TelegramConfig], TelegramNotifier],
) -> None:
    import json

    load_dotenv(env_path, override=True)
    cfg = TelegramConfig.from_env()
    if not cfg.is_configured:
        out_fn("[ ОШИБКА ] Сначала настройте Telegram (пункт 1).")
        return

    db_path = project_root / "data" / "jcufar.db"
    if not db_path.exists():
        out_fn("База данных ещё не создана.")
        return

    try:
        db = Database(db_path)
    except DatabaseError as exc:
        out_fn(f"[ ОШИБКА ] {exc}")
        return

    try:
        requeued = db.retry_failed_notifications("telegram")
        from core.database import utcnow

        pending = db.get_pending_notifications("telegram", utcnow(), limit=50)
        if not pending:
            out_fn("Нет ожидающих или ошибочных уведомлений.")
            return
        notifier = telegram_factory(cfg)
        sent = 0
        for row in pending:
            try:
                payload = json.loads(row["payload_json"])
                notifier.send_listing(payload)
                db.mark_notification_sent(row["id"], utcnow())
                sent += 1
            except TelegramError as exc:
                out_fn(f"[ ОШИБКА ] {exc}")
                break
        out_fn(f"[ OK ] Возвращено в очередь: {requeued}, отправлено сейчас: {sent}.")
    finally:
        db.close()
