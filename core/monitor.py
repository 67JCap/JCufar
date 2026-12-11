"""Monitoring engine: schedule, polite fetching, dedup, export, Telegram outbox, clean stop.

Design notes
  * one source request per rule per interval (+-10 % jitter), never faster than
    one request per 5-9 seconds overall;
  * failures back off 1, 2, 4 ... 60 minutes (at least 30 for HTTP 403/429/captcha);
  * a failing rule never stops the others, an unexpected exception never kills the loop;
  * the loop sleeps in 1-second slices, so Ctrl+C and stop.bat react within a second;
  * rules.yaml is re-read automatically when it changes;
  * a second instance cannot start (OS-level lock, released automatically);
  * Telegram notifications use a persistent SQLite outbox so outages never lose ads.
"""
from __future__ import annotations

import json
import logging
import random
import signal
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator

from core.control import clear_stop_flag, lock_path, stop_requested
from core.database import Database, DatabaseError, utcnow
from core.env import load_dotenv
from core.filters import filter_listings
from core.instance_lock import InstanceLock, read_lock_pid
from core.models import Listing, Rule
from core.rules import format_problems, has_errors, load_rules
from output.base import Exporter
from output.telegram import (
    TelegramConfig,
    TelegramNotifier,
    TelegramPermanentError,
    TelegramRateLimitError,
    TelegramRetryableError,
)
from output.telegram_bot import TelegramBotHandler
from output.text_file import ExportError, TextFileExporter, format_price
from sources.base import BlockedError, Source, SourceError
from sources.kufar import KufarSource

log = logging.getLogger("jcufar")

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_CONFIG = 2
EXIT_ALREADY_RUNNING = 3

# Full descriptions are extra requests to the site (one per new ad), so they are
# capped per scan; the listing page never carries descriptions itself.
MAX_DESCRIPTIONS_PER_SCAN = 10

PAUSE_BETWEEN_FETCHES = (5.0, 9.0)  # seconds; random value in this range
JITTER = 0.10                       # +-10 % of a rule's interval
BACKOFF_MINUTES = (1, 2, 4, 8, 16, 32, 60)
BLOCKED_MIN_BACKOFF_MINUTES = 30
SLEEP_SLICE = 1.0
MAX_IDLE_WAIT = 30.0
EXPORT_RETRY_SECONDS = 60.0
PRUNE_EVERY_SECONDS = 24 * 3600.0
OVERFLOW_SHARE = 0.8
BOT_POLL_INTERVAL = 3.0
EXPORT_ROWS = 1500


class Monitor:
    def __init__(
        self,
        project_root: Path,
        rules_path: Path | None = None,
        source: Source | None = None,
        db_path: Path | None = None,
        exporter: Exporter | None = None,
        telegram: TelegramNotifier | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = utcnow,
        rng: random.Random | None = None,
        out: Callable[[str], None] = print,
    ):
        self.project_root = Path(project_root)
        self.rules_path = Path(rules_path) if rules_path else self.project_root / "rules.yaml"
        self.db_path = Path(db_path) if db_path else self.project_root / "data" / "jcufar.db"
        self.source: Source = source or KufarSource()
        self.exporter: Exporter = exporter or TextFileExporter(self.project_root)

        if telegram is not None:
            self._telegram: TelegramNotifier | None = telegram
        else:
            load_dotenv(self.project_root / ".env")
            tg_cfg = TelegramConfig.from_env()
            self._telegram = TelegramNotifier(tg_cfg) if tg_cfg.is_configured else None

        self._sleep = sleep
        self._monotonic = monotonic
        self._now = now
        self._rng = rng or random.Random()
        self._out = out

        self._db: Database | None = None
        self._rules: list[Rule] = []
        self._rules_stamp: tuple | None = None
        self._fingerprints: dict[str, str] = {}
        self._next_due: dict[str, float] = {}
        self._failures: dict[str, int] = {}
        self._desc_cache: dict[int, str] = {}
        self._last_fetch_at: float | None = None
        self._export_pending = False
        self._export_retry_at = 0.0
        self._last_prune = 0.0
        self._last_bot_poll = 0.0
        self._tg_bot: TelegramBotHandler | None = None

        self._stop = False
        self._signal_received = False
        self._stop_logged = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def request_stop(self) -> None:
        self._stop = True

    def run(self, once: bool = False) -> int:
        """Run until stopped (or one pass with once=True). Returns the process exit code."""
        lock = InstanceLock(lock_path(self.project_root))
        if not lock.acquire():
            pid = read_lock_pid(lock.path)
            who = f" (PID {pid})" if pid else ""
            log.error(
                "JCufar уже запущен%s - второй экземпляр не нужен. "
                "Остановить запущенный: stop.bat; посмотреть состояние: status.bat",
                who,
            )
            return EXIT_ALREADY_RUNNING
        try:
            clear_stop_flag(self.project_root)  # a leftover from an earlier stop request
            with self._signal_handlers():
                return self._run_locked(once)
        except DatabaseError as exc:
            log.error("%s", exc)
            return EXIT_FAILURE
        finally:
            clear_stop_flag(self.project_root)
            lock.release()

    def dry_run(self, limit: int = 10) -> int:
        """One real request per rule; nothing is saved. Shows what the rules would report."""
        rules, problems = load_rules(self.rules_path)
        if problems:
            self._out(format_problems(problems))
        enabled = [r for r in rules if r.enabled]
        if not enabled:
            self._out("Нет ни одного включённого правила: проверять нечего.")
            return EXIT_CONFIG
        self._out("ПРОБНЫЙ ЗАПУСК: по одному запросу на правило, ничего не сохраняется.")
        failed = 0
        for index, rule in enumerate(enabled):
            if index:
                self._wait(self._rng.uniform(*PAUSE_BETWEEN_FETCHES))
            self._out("")
            self._out(f"«{rule.name}» ({rule.id})")
            try:
                listings = self.source.fetch(rule)
            except SourceError as exc:
                self._out(f"  ОШИБКА: {exc}")
                failed += 1
                continue
            self._last_fetch_at = self._monotonic()
            matched = filter_listings(listings, rule)
            self._out(f"  Объявлений на странице: {len(listings)}; подходят под фильтры: {len(matched)}")
            for item in matched[:limit]:
                self._out(f"   - {format_price(item.price_minor)} | {item.title} | {item.region} | {item.url}")
                description = item.description or self._desc_cache.get(item.ad_id) or self._fetch_description(item.url)
                if description:
                    self._desc_cache[item.ad_id] = description
                    self._out(f"     Описание: {description}")
            if len(matched) > limit:
                self._out(f"   ... и ещё {len(matched) - limit}")
        return EXIT_FAILURE if failed else EXIT_OK

    # ------------------------------------------------------------------
    # Run loop
    # ------------------------------------------------------------------
    def _run_locked(self, once: bool) -> int:
        self._db = Database(self.db_path)
        try:
            self._load_rules(initial=True)
            self._init_telegram_runtime()
            enabled = [r for r in self._rules if r.enabled]
            if not enabled:
                if once or self._tg_bot is None:
                    log.error(
                        "Нет ни одного включённого правила. Откройте rules.yaml, добавьте правило "
                        "(пример внутри файла) и запустите снова."
                    )
                    return EXIT_CONFIG
                log.info("Правил пока нет — жду команды в Telegram-боте (/menu) или правки rules.yaml.")
            self._prune_if_needed(force=True)
            self._export()
            self._flush_notifications()
            if once:
                log.info("Разовая проверка: правил %d", len(enabled))
                return self._run_once()
            log.info("JCufar запущен. Правил: %d. Остановка: Ctrl+C или stop.bat", len(enabled))
            self._poll_telegram_bot()
            return self._loop()
        finally:
            self._tg_bot = None
            self._retry_export_now()
            self._db.close()
            self._db = None

    def _loop(self) -> int:
        while not self._should_stop():
            self._reload_rules_if_changed()
            due = self._due_rules()
            if not due:
                self._maintenance()
                self._wait(self._seconds_until_next_due())
                continue
            for rule in due:
                if self._should_stop():
                    break
                self._scan_rule(rule)
        log.info("JCufar остановлен.")
        return EXIT_OK

    def _run_once(self) -> int:
        failed = 0
        for rule in [r for r in self._rules if r.enabled]:
            if self._should_stop():
                break
            before = self._failures.get(rule.id, 0)
            self._scan_rule(rule)
            if self._failures.get(rule.id, 0) > before:
                failed += 1
        return EXIT_FAILURE if failed else EXIT_OK

    def _maintenance(self) -> None:
        self._poll_telegram_bot()
        if self._export_pending and self._monotonic() >= self._export_retry_at:
            self._export()
        self._flush_notifications()
        self._prune_if_needed()

    # ------------------------------------------------------------------
    # Scanning one rule
    # ------------------------------------------------------------------
    def _scan_rule(self, rule: Rule) -> None:
        assert self._db is not None
        self._polite_pause()
        if self._should_stop():
            return
        try:
            listings = self.source.fetch(rule)
        except BlockedError as exc:
            self._on_failure(rule, str(exc), blocked=True)
            return
        except SourceError as exc:
            self._on_failure(rule, str(exc))
            return
        except Exception as exc:  # a parser bug must not kill the whole monitor
            log.debug("Подробности ошибки правила %s:", rule.id, exc_info=exc)
            self._on_failure(rule, f"неожиданная ошибка при загрузке: {exc.__class__.__name__}: {exc}")
            return
        finally:
            self._last_fetch_at = self._monotonic()

        scan_now = self._now()
        try:
            matched = filter_listings(listings, rule)
            reported, first_scan, unseen = self._db.process_scan(
                rule.id,
                rule.fingerprint,
                listings,
                {item.ad_id for item in matched},
                scan_now,
                report_existing=rule.include_existing_on_first_scan,
                monitored_region=rule.region,
            )
        except Exception as exc:
            log.debug("Подробности ошибки правила %s:", rule.id, exc_info=exc)
            self._on_failure(rule, f"ошибка базы данных: {exc.__class__.__name__}: {exc}")
            return

        self._failures[rule.id] = 0
        self._next_due[rule.id] = self._monotonic() + self._interval_seconds(rule)
        if reported:
            reported = self._enrich_descriptions(rule, reported)
            self._enqueue_notifications(rule, reported, scan_now)
        self._log_scan(rule, listings, matched, reported, first_scan, unseen)
        if reported:
            self._export()
            self._flush_notifications()

    # ------------------------------------------------------------------
    # Full descriptions of new ads (from each ad's own page, with cache)
    # ------------------------------------------------------------------
    def _fetch_description(self, url: str) -> str | None:
        """Description of one ad page; a failure here must never break a scan."""
        fetch = getattr(self.source, "fetch_description", None)
        if not callable(fetch):
            return None
        self._polite_pause()
        try:
            return fetch(url)
        except Exception as exc:  # blocked item page, network, parser - all fine here
            log.debug("Не удалось загрузить описание по ссылке %s: %s", url, exc)
            return None
        finally:
            self._last_fetch_at = self._monotonic()

    def _enrich_descriptions(self, rule: Rule, reported: list[Listing]) -> list[Listing]:
        """Download the full description of every new ad (best effort + cache)."""
        fetch_supported = callable(getattr(self.source, "fetch_description", None))
        enriched = list(reported)
        attempts = fetched = failed = 0
        for position, item in enumerate(reported):
            if item.description:
                self._desc_cache[item.ad_id] = item.description
                continue

            cached = self._desc_cache.get(item.ad_id)
            if not cached and self._db is not None:
                try:
                    cached = self._db.get_cached_description(item.ad_id)
                except Exception:
                    cached = None
            if cached:
                self._desc_cache[item.ad_id] = cached
                if self._db is not None:
                    try:
                        self._db.update_description(rule.id, item.ad_id, cached)
                    except Exception:
                        pass
                enriched[position] = replace(item, description=cached)
                continue

            if not fetch_supported:
                continue
            if self._should_stop():
                break
            if attempts >= MAX_DESCRIPTIONS_PER_SCAN:
                log.info(
                    "«%s»: новые объявления - %d, описания загружены только для первых %d",
                    rule.name, len(reported), MAX_DESCRIPTIONS_PER_SCAN,
                )
                break
            attempts += 1
            text = self._fetch_description(item.url)
            if not text:
                failed += 1
                continue
            fetched += 1
            self._desc_cache[item.ad_id] = text
            if self._db is not None:
                try:
                    self._db.cache_description(item.ad_id, text, self._now())
                    self._db.update_description(rule.id, item.ad_id, text)
                except Exception as exc:
                    log.debug("Не удалось сохранить описание объявления %d: %s", item.ad_id, exc)
            enriched[position] = replace(item, description=text)
        if failed and not fetched:
            log.warning(
                "«%s»: описания новых объявлений не удалось загрузить (%d шт.) - "
                "объявления записаны без описания", rule.name, failed,
            )
        return enriched

    # ------------------------------------------------------------------
    # Telegram outbox & interactive bot control
    # ------------------------------------------------------------------
    def _init_telegram_runtime(self) -> None:
        if self._db is None or self._telegram is None or not self._telegram.config.is_configured:
            self._tg_bot = None
            log.info("Telegram не настроен (.env) — уведомления только в new_listings.txt")
            return
        self._db.sync_telegram_users(
            self._telegram.config.chat_ids,
            self._telegram.config.admin_ids,
            self._now(),
        )
        users = self._db.list_telegram_users(enabled_only=True)
        if self._telegram.config.bot_control_enabled:
            self._tg_bot = TelegramBotHandler(
                self._telegram,
                self._db,
                self.rules_path,
                on_rules_changed=self._reload_rules_if_changed,
                on_stop=self.request_stop,
                on_flush=self._flush_notifications,
            )
            log.info(
                "Telegram-бот активен (получателей: %d, управление командами: вкл)",
                len(users),
            )
        else:
            self._tg_bot = None
            log.info("Telegram-уведомления активны (получателей: %d, управление командами: выкл)", len(users))

    def _poll_telegram_bot(self) -> None:
        if self._tg_bot is None:
            return
        self._last_bot_poll = self._monotonic()
        self._tg_bot.poll_once()

    def _enqueue_notifications(self, rule: Rule, reported: list[Listing], scan_now: datetime) -> None:
        if self._db is None or self._telegram is None or not self._telegram.config.is_configured:
            return
        found_iso = scan_now.isoformat(timespec="seconds")
        dedup_global = self._telegram.config.dedup_global
        all_enabled = [u["chat_id"] for u in self._db.list_telegram_users(enabled_only=True)]
        if not all_enabled and not self._db.list_telegram_users(enabled_only=False):
            all_enabled = list(self._telegram.config.chat_ids)
        if not all_enabled:
            return

        parent_id = rule.source_rule_id or rule.id
        assigned_for_rule = set(self._db.list_rule_users(rule.id)) | set(self._db.list_rule_users(parent_id))
        recipients: list[str] = []
        for cid in all_enabled:
            if rule.owner_chat_id:
                if cid == rule.owner_chat_id or cid in assigned_for_rule:
                    recipients.append(cid)
                continue
            user_rules = set(self._db.list_user_rules(cid))
            if user_rules:
                if rule.id in user_rules or parent_id in user_rules:
                    recipients.append(cid)
            else:
                recipients.append(cid)
        if not recipients:
            return

        for item in reported:
            payload = {
                "ad_id": item.ad_id,
                "title": item.title,
                "price_minor": item.price_minor,
                "location": item.location or item.region,
                "region": item.region,
                "monitored_region": rule.region,
                "category": item.category,
                "subcategory": item.subcategory,
                "rule_id": rule.id,
                "rule_name": rule.name,
                "description": item.description,
                "published_at": item.published_at.isoformat(timespec="seconds") if item.published_at else None,
                "found_at": found_iso,
                "url": item.url,
            }
            payload_json = json.dumps(payload, ensure_ascii=False)
            for chat_id in recipients:
                dedup_key = f"{chat_id}:{item.ad_id}" if dedup_global else f"{chat_id}:{rule.id}:{item.ad_id}"
                try:
                    self._db.enqueue_notification(
                        channel="telegram",
                        dedup_key=dedup_key,
                        ad_id=item.ad_id,
                        rule_id=rule.id,
                        rule_name=rule.name,
                        monitored_region=rule.region,
                        payload_json=payload_json,
                        now=scan_now,
                        chat_id=chat_id,
                    )
                except Exception as exc:
                    log.warning("Не удалось поставить уведомление %d в очередь (%s): %s", item.ad_id, chat_id, exc)

    def _flush_notifications(self) -> None:
        if self._db is None or self._telegram is None or not self._telegram.config.is_configured:
            return
        now = self._now()
        try:
            pending = self._db.get_pending_notifications("telegram", now, limit=30)
        except Exception as exc:
            log.debug("Не удалось прочитать очередь Telegram: %s", exc)
            return

        for row in pending:
            if self._should_stop():
                break
            try:
                payload = json.loads(row["payload_json"])
            except ValueError:
                self._db.mark_notification_retry(row["id"], "повреждённый JSON уведомления", permanent=True)
                continue

            target_chat = row.get("chat_id") or self._telegram.config.chat_id
            try:
                self._telegram.send_listing(payload, chat_id=target_chat)
                self._db.mark_notification_sent(row["id"], self._now())
            except TelegramRateLimitError as exc:
                retry_at = self._now() + timedelta(seconds=exc.retry_after)
                self._db.mark_notification_retry(row["id"], str(exc), next_retry_at=retry_at)
                log.warning("%s. Пауза отправки на %d с.", exc, exc.retry_after)
                break
            except TelegramPermanentError as exc:
                self._db.mark_notification_retry(row["id"], str(exc), permanent=True)
                log.error("Ошибка Telegram (%s, повтор невозможен): %s", target_chat, exc)
            except TelegramRetryableError as exc:
                attempts = int(row.get("attempts") or 0)
                backoff_min = min(60, 2 ** min(attempts, 5))
                retry_at = self._now() + timedelta(minutes=backoff_min)
                self._db.mark_notification_retry(row["id"], str(exc), next_retry_at=retry_at)
                log.warning("%s. Уведомление сохранено в очереди, повтор через %d мин.", exc, backoff_min)
                break

    def _log_scan(
        self,
        rule: Rule,
        listings: list[Listing],
        matched: list[Listing],
        reported: list[Listing],
        first_scan: bool,
        unseen: int,
    ) -> None:
        if first_scan:
            log.info(
                "«%s»: первая проверка. На странице %d объявлений, все запомнены как уже виденные; "
                "новыми будут считаться только те, что появятся после этого.",
                rule.name,
                len(listings),
            )
            if reported:
                log.info("«%s»: include_existing_on_first_scan - в список добавлено подходящих: %d", rule.name, len(reported))
        else:
            log.info(
                "«%s»: на странице %d, подходят под фильтры %d, новых подходящих %d",
                rule.name,
                len(listings),
                len(matched),
                len(reported),
            )
            if len(listings) >= 10 and unseen >= OVERFLOW_SHARE * len(listings):
                log.warning(
                    "«%s»: почти вся страница новая (%d из %d) - часть объявлений могла не поместиться "
                    "на первую страницу. Уменьшите interval_minutes или задайте max_pages: 2.",
                    rule.name,
                    unseen,
                    len(listings),
                )
        for item in reported:
            log.info("  НОВОЕ: %s | %s | %s | %s", item.title, format_price(item.price_minor), item.region, item.url)

    def _on_failure(self, rule: Rule, message: str, blocked: bool = False) -> None:
        count = self._failures.get(rule.id, 0) + 1
        self._failures[rule.id] = count
        minutes = BACKOFF_MINUTES[min(count - 1, len(BACKOFF_MINUTES) - 1)]
        if blocked:
            minutes = max(minutes, BLOCKED_MIN_BACKOFF_MINUTES)
        self._next_due[rule.id] = self._monotonic() + minutes * 60.0
        log.warning("«%s»: %s. Повторю через %d мин.", rule.name, message, minutes)
        if self._db is not None:
            try:
                self._db.record_error(rule.id, message, self._now())
            except Exception:  # recording the problem must never cause another one
                pass

    # ------------------------------------------------------------------
    # Scheduling helpers
    # ------------------------------------------------------------------
    def _interval_seconds(self, rule: Rule) -> float:
        base = rule.interval_minutes * 60.0
        return base * (1.0 + self._rng.uniform(-JITTER, JITTER))

    def _due_rules(self) -> list[Rule]:
        now = self._monotonic()
        due = [r for r in self._rules if r.enabled and self._next_due.get(r.id, 0.0) <= now]
        due.sort(key=lambda r: self._next_due.get(r.id, 0.0))
        return due

    def _seconds_until_next_due(self) -> float:
        times = [self._next_due.get(r.id, 0.0) for r in self._rules if r.enabled]
        if not times:
            return MAX_IDLE_WAIT
        wait = min(times) - self._monotonic()
        return max(0.5, min(wait, MAX_IDLE_WAIT))

    def _polite_pause(self) -> None:
        """Keep 5-9 seconds between two requests to the site."""
        if self._last_fetch_at is None:
            return
        needed = self._rng.uniform(*PAUSE_BETWEEN_FETCHES)
        remaining = needed - (self._monotonic() - self._last_fetch_at)
        if remaining > 0:
            self._wait(remaining)

    def _wait(self, seconds: float) -> None:
        """Sleep in short slices so that stop requests and bot commands react quickly."""
        remaining = float(seconds)
        while remaining > 0 and not self._should_stop():
            step = min(SLEEP_SLICE, remaining)
            self._sleep(step)
            remaining -= step
            if self._tg_bot is not None and (self._monotonic() - self._last_bot_poll) >= BOT_POLL_INTERVAL:
                self._poll_telegram_bot()

    def _should_stop(self) -> bool:
        if not self._stop:
            if self._signal_received:
                self._stop = True
            elif stop_requested(self.project_root):
                self._stop = True
        if self._stop and not self._stop_logged:
            self._stop_logged = True
            log.info("Получен запрос на остановку - завершаю после текущего шага...")
        return self._stop

    # ------------------------------------------------------------------
    # Rules (hot reload)
    # ------------------------------------------------------------------
    def _rules_file_stamp(self) -> tuple | None:
        try:
            info = self.rules_path.stat()
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _load_rules(self, initial: bool = False) -> None:
        stamp = self._rules_file_stamp()
        rules, problems = load_rules(self.rules_path)
        for problem in problems:
            line = f"rules.yaml{'' if problem.rule_id == '<file>' else ' [' + problem.rule_id + ']'}: {problem.message}"
            (log.error if problem.is_error else log.warning)("%s", line)
        self._rules_stamp = stamp
        if not initial and not rules and has_errors(problems):
            log.error("Файл правил сейчас не читается - продолжаю работать по прежним правилам.")
            return
        self._rules = rules
        ids = {rule.id for rule in rules}
        for rule_id in list(self._next_due):
            if rule_id not in ids:
                self._next_due.pop(rule_id, None)
                self._failures.pop(rule_id, None)
                self._fingerprints.pop(rule_id, None)
        for rule in rules:
            changed = self._fingerprints.get(rule.id) not in (None, rule.fingerprint)
            if rule.id not in self._next_due or changed:
                self._next_due[rule.id] = 0.0  # check right away
                self._failures[rule.id] = 0
            self._fingerprints[rule.id] = rule.fingerprint

    def _reload_rules_if_changed(self) -> None:
        stamp = self._rules_file_stamp()
        if stamp is None or stamp == self._rules_stamp:
            return
        log.info("rules.yaml изменён - перечитываю правила.")
        self._load_rules()
        log.info("Правил включено: %d", sum(1 for r in self._rules if r.enabled))

    # ------------------------------------------------------------------
    # Output file, housekeeping
    # ------------------------------------------------------------------
    def _entries(self) -> list[dict]:
        assert self._db is not None
        names = {rule.id: rule.name for rule in self._rules}
        merged: dict[int, dict] = {}
        for row in self._db.get_new_ads(limit=EXPORT_ROWS):  # newest first
            entry = merged.get(row["ad_id"])
            if entry is None:
                entry = dict(row)
                entry["rules"] = []
                merged[row["ad_id"]] = entry
            name = names.get(row["rule_id"], row["rule_id"])
            if name not in entry["rules"]:
                entry["rules"].append(name)
        return list(merged.values())

    def _export(self) -> None:
        try:
            self.exporter.write(self._entries())
            self._export_pending = False
        except ExportError as exc:
            self._export_pending = True
            self._export_retry_at = self._monotonic() + EXPORT_RETRY_SECONDS
            log.warning("%s. Новые объявления сохранены в базе; файл обновлю при следующей возможности.", exc)

    def _retry_export_now(self) -> None:
        if self._export_pending and self._db is not None:
            self._export()

    def _prune_if_needed(self, force: bool = False) -> None:
        if self._db is None:
            return
        now = self._monotonic()
        if not force and now - self._last_prune < PRUNE_EVERY_SECONDS:
            return
        self._last_prune = now
        try:
            seen, found = self._db.prune(self._now())
            if seen or found:
                log.debug("Очистка базы: забыто %d старых объявлений, удалено %d записей истории", seen, found)
        except Exception as exc:
            log.debug("Очистка базы не удалась: %s", exc)

    # ------------------------------------------------------------------
    # Signals
    # ------------------------------------------------------------------
    @contextmanager
    def _signal_handlers(self) -> Iterator[None]:
        if threading.current_thread() is not threading.main_thread():
            yield
            return

        def handler(_signum: int, _frame: object) -> None:
            self._signal_received = True  # only set a flag; the loop does the rest

        previous: dict[int, object] = {}
        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                previous[sig] = signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
        try:
            yield
        finally:
            for sig, old in previous.items():
                try:
                    signal.signal(sig, old)  # type: ignore[arg-type]
                except (ValueError, OSError, TypeError):
                    pass
