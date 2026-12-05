"""`status` and `check` commands: what is going on / is everything set up right (Russian)."""
from __future__ import annotations

import os
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from core.control import lock_path
from core.env import load_dotenv
from core.instance_lock import is_locked, read_lock_pid
from core.rules import format_problems, has_errors, load_rules
from output.telegram import TelegramConfig
from output.text_file import format_local

TASK_NAME = "JCufar"
MIN_PYTHON = (3, 10)

OK = "[ OK ]"
WARN = "[ ВНИМАНИЕ ]"
FAIL = "[ ОШИБКА ]"


def autostart_state() -> str | None:
    """Description of the configured autostart on Windows; None on other systems."""
    if sys.platform != "win32":
        return None
    found: list[str] = []
    try:
        result = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME], capture_output=True, timeout=15)
        if result.returncode == 0:
            found.append(f"задача планировщика «{TASK_NAME}»")
    except (OSError, subprocess.SubprocessError):
        pass
    appdata = os.environ.get("APPDATA")
    if appdata:
        shortcut = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "JCufar.lnk"
        if shortcut.exists():
            found.append("ярлык в папке «Автозагрузка»")
    return ", ".join(found) if found else "не настроен"


def print_status(project_root: Path, rules_path: Path, out: Callable[[str], None] = print) -> int:
    project_root = Path(project_root)
    load_dotenv(project_root / ".env")
    out("JCufar - состояние")
    lock = lock_path(project_root)
    if is_locked(lock):
        pid = read_lock_pid(lock)
        out(f"  Мониторинг: ЗАПУЩЕН{f' (PID {pid})' if pid else ''}")
    else:
        out("  Мониторинг: не запущен (start.bat)")
    autostart = autostart_state()
    if autostart is not None:
        out(f"  Автозапуск: {autostart}")

    tg_cfg = TelegramConfig.from_env()
    if tg_cfg.is_configured:
        out(f"  Telegram: настроен (chat_id={tg_cfg.chat_id})")
    elif tg_cfg.enabled:
        out("  Telegram: включён, но не настроен (проверьте .env)")
    else:
        out("  Telegram: отключён (уведомления только в new_listings.txt)")

    rules, problems = load_rules(rules_path)
    out(f"  Правила: {len(rules)} (включено {sum(1 for r in rules if r.enabled)})")
    if problems:
        out(format_problems(problems))

    db_path = project_root / "data" / "jcufar.db"
    states: dict[str, dict] = {}
    total_found = None
    outbox_stats = None
    db = None
    if db_path.exists():
        from core.database import Database, DatabaseError

        try:
            db = Database(db_path)
            states = db.rule_states()
            total_found = db.count_new_ads()
            outbox_stats = db.outbox_counts("telegram")
        except DatabaseError as exc:
            out(f"  База данных: {exc}")
    else:
        out("  База данных ещё не создана (мониторинг не запускался).")

    for rule in rules:
        state = states.get(rule.id, {})
        last_ok = format_local(state.get("last_ok_at")) if state.get("last_ok_at") else "ещё не было"
        out(f"  - {rule.id} «{rule.name}»{'' if rule.enabled else ' (выключено)'}")
        out(f"      последняя успешная проверка: {last_ok}")
        if db is not None:
            out(f"      запомнено объявлений: {db.count_seen(rule.id)}; найдено новых: {db.count_found(rule.id)}")
        if state.get("last_error"):
            out(f"      последняя ошибка ({format_local(state.get('last_error_at'))}): {state['last_error']}")
    if db is not None:
        db.close()

    if outbox_stats is not None and any(outbox_stats.values()):
        out(
            f"  Очередь Telegram: отправлено {outbox_stats['sent']}, "
            f"ожидает {outbox_stats['pending']}, ошибок {outbox_stats['failed']}"
        )

    target = project_root / "new_listings.txt"
    if total_found is not None:
        when = ""
        if target.exists():
            from datetime import datetime, timezone

            when = f", обновлён {format_local(datetime.fromtimestamp(target.stat().st_mtime, timezone.utc).isoformat())}"
        out(f"  Найдено новых объявлений всего: {total_found}; файл new_listings.txt{when}")
    log_file = project_root / "logs" / "jcufar.log"
    out(f"  Лог: {log_file}")
    return 1 if has_errors(problems) else 0


def run_checks(project_root: Path, rules_path: Path, out: Callable[[str], None] = print) -> int:
    """Offline self-check of the installation. Returns 1 if something is broken."""
    project_root = Path(project_root)
    load_dotenv(project_root / ".env")
    failures = 0

    def report(kind: str, text: str) -> None:
        nonlocal failures
        if kind == FAIL:
            failures += 1
        out(f"{kind} {text}")

    out("JCufar - проверка установки (без обращения к сайту)")

    version = sys.version_info
    text = f"Python {version.major}.{version.minor}.{version.micro}"
    if (version.major, version.minor) >= MIN_PYTHON:
        report(OK, text)
    else:
        report(FAIL, f"{text}: нужен Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} или новее")

    for module, label in (("httpx", "httpx"), ("yaml", "PyYAML")):
        try:
            loaded = __import__(module)
            report(OK, f"{label} {getattr(loaded, '__version__', '')}".rstrip())
        except ImportError:
            report(FAIL, f"не установлен {label}: запустите install.bat")

    try:
        ssl.create_default_context()
        report(OK, "HTTPS: используется хранилище сертификатов системы")
    except (ssl.SSLError, OSError) as exc:
        report(FAIL, f"HTTPS: не удалось загрузить сертификаты ({exc})")

    for folder in (project_root, project_root / "data", project_root / "logs"):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".kh_write_test_"):
                pass
            report(OK, f"запись в папку разрешена: {folder}")
        except OSError as exc:
            report(FAIL, f"нельзя писать в папку {folder}: {exc}. Перенесите программу, например, в C:\\JCufar")

    lowered = str(project_root).lower()
    if "onedrive" in lowered or "dropbox" in lowered:
        report(WARN, "программа лежит в папке облачной синхронизации - база данных может блокироваться; лучше C:\\JCufar")
    if "program files" in lowered:
        report(WARN, "не держите программу в Program Files: там нет прав на запись")

    encoding = getattr(sys.stdout, "encoding", None) or "неизвестна"
    report(OK, f"кодировка консоли Python: {encoding} (русский текст выводится корректно)")

    tg_cfg = TelegramConfig.from_env()
    tg_problems = tg_cfg.validate()
    if tg_problems:
        report(WARN, "Telegram: " + "; ".join(tg_problems))
    elif tg_cfg.is_configured:
        report(OK, f"Telegram: бот настроен (получателей: {len(tg_cfg.chat_ids)}: {', '.join(tg_cfg.chat_ids)})")
    else:
        report(WARN, "Telegram: не настроен (уведомления только в new_listings.txt; см. .env.example)")

    rules, problems = load_rules(rules_path)
    if problems:
        out(format_problems(problems))
    if has_errors(problems) and not rules:
        report(FAIL, f"rules.yaml: нет ни одного рабочего правила ({rules_path})")
    elif not rules:
        report(WARN, "rules.yaml: правил пока нет - добавьте хотя бы одно")
    else:
        report(OK, f"rules.yaml: правил {len(rules)}, включено {sum(1 for r in rules if r.enabled)}")

    try:
        from core.database import Database

        db = Database(project_root / "data" / "jcufar.db")
        db.close()
        report(OK, "база данных открывается")
    except Exception as exc:  # any failure here is a finding, not a crash
        report(FAIL, f"база данных: {exc}")

    lock = lock_path(project_root)
    if is_locked(lock):
        pid = read_lock_pid(lock)
        report(OK, f"мониторинг сейчас запущен{f' (PID {pid})' if pid else ''}")
    else:
        report(OK, "мониторинг сейчас не запущен")

    autostart = autostart_state()
    if autostart is not None:
        report(OK if autostart != "не настроен" else WARN, f"автозапуск: {autostart}")

    out("")
    out("Напоминание: robots.txt Куфара запрещает автоматические обращения к страницам поиска.")
    out("Программа делает редкие запросы (не чаще раза в 5 минут на правило, паузы между запросами),")
    out("но использование - на ваш риск. Не уменьшайте интервалы.")
    out("Итог: " + ("есть проблемы, см. строки [ ОШИБКА ]." if failures else "всё в порядке."))
    return 1 if failures else 0
