"""SQLite storage: what was already seen, what was found, description cache,
persistent multi-user notification outbox, Telegram users/state, and rule state.

All changes made by one scan are written in ONE transaction, so a crash can
neither lose a new ad nor report it twice.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from core.models import Listing

SCHEMA_VERSION = 5

SEEN_KEEP_DAYS = 60      # forget ads that have not been on the page for this long
FOUND_KEEP_DAYS = 120    # keep the history of reported ads this long


class DatabaseError(RuntimeError):
    """The database cannot be used (message is Russian, user-facing)."""


def _iso(when: datetime) -> str:
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).isoformat(timespec="seconds")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Database:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = self._open()
        self._init_schema()

    # ----- setup ---------------------------------------------------------
    def _open(self) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
            return conn
        except sqlite3.Error as exc:
            raise DatabaseError(f"не удалось открыть базу данных {self.db_path}: {exc}") from exc

    def _init_schema(self) -> None:
        has_version = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
        ).fetchone()
        if has_version is None:
            self._create_schema()
            return
        row = self._conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        version = row[0] if row and row[0] is not None else 0
        if version == SCHEMA_VERSION:
            return
        if version == 2:
            self._migrate_v2_to_v3()
            self._migrate_v3_to_v4()
            self._migrate_v4_to_v5()
            return
        if version == 3:
            self._migrate_v3_to_v4()
            self._migrate_v4_to_v5()
            return
        if version == 4:
            self._migrate_v4_to_v5()
            return
        if version > SCHEMA_VERSION:
            raise DatabaseError(
                f"база данных создана более новой версией программы (v{version}); "
                "обновите JCufar или удалите data/jcufar.db"
            )
        self._archive_old_database(version)

    def _create_schema(self) -> None:
        with self._conn:
            self._conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
            self._conn.execute(
                """CREATE TABLE rule_state (
                    rule_id        TEXT PRIMARY KEY,
                    fingerprint    TEXT NOT NULL,
                    baseline_at    TEXT NOT NULL,
                    last_ok_at     TEXT,
                    last_error_at  TEXT,
                    last_error     TEXT
                )"""
            )
            self._conn.execute(
                """CREATE TABLE seen_ads (
                    rule_id        TEXT NOT NULL,
                    ad_id          INTEGER NOT NULL,
                    first_seen_at  TEXT NOT NULL,
                    last_seen_at   TEXT NOT NULL,
                    PRIMARY KEY (rule_id, ad_id)
                ) WITHOUT ROWID"""
            )
            self._conn.execute(
                """CREATE TABLE new_ads (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    ad_id            INTEGER NOT NULL,
                    rule_id          TEXT NOT NULL,
                    found_at         TEXT NOT NULL,
                    title            TEXT NOT NULL,
                    price_minor      INTEGER,
                    currency         TEXT,
                    region           TEXT,
                    url              TEXT,
                    published_at     TEXT,
                    details          TEXT,
                    description      TEXT,
                    location         TEXT,
                    monitored_region TEXT,
                    category         TEXT,
                    subcategory      TEXT,
                    section          TEXT,
                    seller_type      TEXT,
                    UNIQUE (rule_id, ad_id)
                )"""
            )
            self._conn.execute("CREATE INDEX idx_new_ads_found ON new_ads(found_at)")
            self._create_v3_tables()
            self._create_v4_tables()
            self._create_v5_tables()

    def _create_v3_tables(self) -> None:
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS description_cache (
                ad_id       INTEGER PRIMARY KEY,
                description TEXT NOT NULL,
                fetched_at  TEXT NOT NULL
            )"""
        )
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS notification_outbox (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                channel          TEXT NOT NULL,
                dedup_key        TEXT NOT NULL,
                chat_id          TEXT NOT NULL DEFAULT '',
                ad_id            INTEGER NOT NULL,
                rule_id          TEXT NOT NULL,
                rule_name        TEXT NOT NULL,
                monitored_region TEXT,
                payload_json     TEXT NOT NULL,
                status           TEXT NOT NULL DEFAULT 'pending',
                attempts         INTEGER NOT NULL DEFAULT 0,
                next_retry_at    TEXT,
                last_error       TEXT,
                created_at       TEXT NOT NULL,
                sent_at          TEXT,
                UNIQUE (channel, dedup_key)
            )"""
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_outbox_status_retry ON notification_outbox(channel, status, next_retry_at)"
        )

    def _create_v4_tables(self) -> None:
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS telegram_users (
                chat_id   TEXT PRIMARY KEY,
                label     TEXT,
                role      TEXT NOT NULL DEFAULT 'user',
                enabled   INTEGER NOT NULL DEFAULT 1,
                added_at  TEXT NOT NULL
            )"""
        )
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS bot_state (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )"""
        )

    def _migrate_v2_to_v3(self) -> None:
        """In-place non-destructive migration from schema v2 to v3."""
        existing_cols = {
            row[1] for row in self._conn.execute("PRAGMA table_info(new_ads)").fetchall()
        }
        new_cols = (
            "location",
            "monitored_region",
            "category",
            "subcategory",
            "section",
            "seller_type",
        )
        with self._conn:
            for col in new_cols:
                if col not in existing_cols:
                    self._conn.execute(f"ALTER TABLE new_ads ADD COLUMN {col} TEXT")
            self._create_v3_tables()
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (3,))

    def _migrate_v3_to_v4(self) -> None:
        """In-place non-destructive migration from schema v3 to v4."""
        outbox_cols = {
            row[1] for row in self._conn.execute("PRAGMA table_info(notification_outbox)").fetchall()
        }
        with self._conn:
            if "chat_id" not in outbox_cols:
                self._conn.execute("ALTER TABLE notification_outbox ADD COLUMN chat_id TEXT NOT NULL DEFAULT ''")
            self._create_v4_tables()
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (4,))

    def _create_v5_tables(self) -> None:
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS user_rules (
                chat_id  TEXT NOT NULL,
                rule_id  TEXT NOT NULL,
                added_at TEXT NOT NULL,
                PRIMARY KEY (chat_id, rule_id)
            ) WITHOUT ROWID"""
        )

    def _migrate_v4_to_v5(self) -> None:
        with self._conn:
            self._create_v5_tables()
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))

    def _archive_old_database(self, version: int) -> None:
        """Legacy v1 schema: keep the old file as a backup and start fresh."""
        self._conn.close()
        backup = self.db_path.with_name(f"{self.db_path.stem}.v{version}.bak")
        try:
            if backup.exists():
                backup.unlink()
            os.replace(self.db_path, backup)
            for suffix in ("-wal", "-shm"):
                sidecar = Path(str(self.db_path) + suffix)
                if sidecar.exists():
                    sidecar.unlink()
        except OSError as exc:
            raise DatabaseError(
                f"база данных старой версии (v{version}) не может быть заменена: {exc}. "
                "Закройте JCufar (stop.bat) и удалите data/jcufar.db вручную"
            ) from exc
        self._conn = self._open()
        self._create_schema()

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass

    # ----- scans ---------------------------------------------------------
    def process_scan(
        self,
        rule_id: str,
        fingerprint: str,
        listings: Iterable[Listing],
        matched_ids: set[int],
        now: datetime,
        report_existing: bool = False,
        monitored_region: str | None = None,
    ) -> tuple[list[Listing], bool, int]:
        """Record one successful scan of a rule (single transaction)."""
        stamp = _iso(now)
        page: dict[int, Listing] = {}
        for item in listings:
            page.setdefault(item.ad_id, item)

        with self._conn:
            state = self._conn.execute(
                "SELECT fingerprint FROM rule_state WHERE rule_id=?", (rule_id,)
            ).fetchone()
            first_scan = state is None or state[0] != fingerprint
            if state is not None and first_scan:
                self._conn.execute("DELETE FROM seen_ads WHERE rule_id=?", (rule_id,))

            known = {
                row[0]
                for row in self._conn.execute("SELECT ad_id FROM seen_ads WHERE rule_id=?", (rule_id,))
            }
            unseen = [item for item in page.values() if item.ad_id not in known]

            self._conn.executemany(
                """INSERT INTO seen_ads(rule_id, ad_id, first_seen_at, last_seen_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(rule_id, ad_id) DO UPDATE SET last_seen_at=excluded.last_seen_at""",
                [(rule_id, ad_id, stamp, stamp) for ad_id in page],
            )

            if first_scan and not report_existing:
                reported: list[Listing] = []
            else:
                reported = [item for item in unseen if item.ad_id in matched_ids]

            for item in reported:
                self._conn.execute(
                    """INSERT INTO new_ads
                       (ad_id, rule_id, found_at, title, price_minor, currency, region, url,
                        published_at, details, description, location, monitored_region,
                        category, subcategory, section, seller_type)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(rule_id, ad_id) DO NOTHING""",
                    (
                        item.ad_id,
                        rule_id,
                        stamp,
                        item.title,
                        item.price_minor,
                        item.currency,
                        item.region,
                        item.url,
                        _iso(item.published_at) if item.published_at else None,
                        item.details,
                        item.description,
                        item.location or None,
                        monitored_region,
                        item.category,
                        item.subcategory,
                        item.section,
                        item.seller_type,
                    ),
                )

            self._conn.execute(
                """INSERT INTO rule_state(rule_id, fingerprint, baseline_at, last_ok_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(rule_id) DO UPDATE SET
                       fingerprint = excluded.fingerprint,
                       baseline_at = CASE WHEN ? THEN excluded.baseline_at ELSE rule_state.baseline_at END,
                       last_ok_at  = excluded.last_ok_at,
                       last_error  = NULL,
                       last_error_at = NULL""",
                (rule_id, fingerprint, stamp, stamp, 1 if first_scan else 0),
            )
        return reported, first_scan, len(unseen)

    def record_error(self, rule_id: str, message: str, now: datetime) -> None:
        stamp = _iso(now)
        with self._conn:
            updated = self._conn.execute(
                "UPDATE rule_state SET last_error=?, last_error_at=? WHERE rule_id=?",
                (message[:500], stamp, rule_id),
            ).rowcount
            if not updated:
                self._conn.execute(
                    """INSERT INTO rule_state(rule_id, fingerprint, baseline_at, last_error, last_error_at)
                       VALUES (?, '', '', ?, ?)""",
                    (rule_id, message[:500], stamp),
                )

    def update_description(self, rule_id: str, ad_id: int, description: str) -> int:
        with self._conn:
            return self._conn.execute(
                "UPDATE new_ads SET description=? "
                "WHERE rule_id=? AND ad_id=? AND (description IS NULL OR description='')",
                (description, rule_id, int(ad_id)),
            ).rowcount

    # ----- description cache ---------------------------------------------
    def get_cached_description(self, ad_id: int) -> str | None:
        row = self._conn.execute(
            "SELECT description FROM description_cache WHERE ad_id=?",
            (int(ad_id),),
        ).fetchone()
        if row and row[0]:
            return str(row[0])
        row = self._conn.execute(
            "SELECT description FROM new_ads WHERE ad_id=? AND description IS NOT NULL AND description != '' LIMIT 1",
            (int(ad_id),),
        ).fetchone()
        return str(row[0]) if row and row[0] else None

    def cache_description(self, ad_id: int, description: str, now: datetime) -> None:
        if not description:
            return
        with self._conn:
            self._conn.execute(
                """INSERT INTO description_cache(ad_id, description, fetched_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(ad_id) DO UPDATE SET description=excluded.description, fetched_at=excluded.fetched_at""",
                (int(ad_id), description, _iso(now)),
            )

    # ----- telegram users & bot state ------------------------------------
    @staticmethod
    def normalize_access_level(role: str | int | None) -> int:
        raw = str(role or "").strip().lower()
        if raw in ("1", "viewer", "notify"):
            return 1
        if raw in ("3", "admin", "owner"):
            return 3
        return 2  # default: notifications + rule settings

    def sync_telegram_users(
        self,
        chat_ids: Iterable[str],
        admin_ids: Iterable[str],
        now: datetime,
    ) -> None:
        """Seed/update configured Telegram users from .env without wiping user mute preferences."""
        admin_set = {str(a).strip() for a in admin_ids if str(a).strip()}
        stamp = _iso(now)
        with self._conn:
            for raw_cid in chat_ids:
                cid = str(raw_cid).strip()
                if not cid:
                    continue
                role = "3" if cid in admin_set else "2"
                self._conn.execute(
                    """INSERT INTO telegram_users(chat_id, label, role, enabled, added_at)
                       VALUES (?, NULL, ?, 1, ?)
                       ON CONFLICT(chat_id) DO UPDATE SET
                           role = CASE WHEN excluded.role='3' THEN '3' ELSE telegram_users.role END""",
                    (cid, role, stamp),
                )

    def add_telegram_user(
        self,
        chat_id: str,
        label: str | None = None,
        role: str | int = "2",
        now: datetime | None = None,
    ) -> None:
        cid = str(chat_id).strip()
        stamp = _iso(now or utcnow())
        level = str(self.normalize_access_level(role))
        with self._conn:
            self._conn.execute(
                """INSERT INTO telegram_users(chat_id, label, role, enabled, added_at)
                   VALUES (?, ?, ?, 1, ?)
                   ON CONFLICT(chat_id) DO UPDATE SET
                       label = COALESCE(excluded.label, telegram_users.label),
                       role = excluded.role,
                       enabled = 1""",
                (cid, label, level, stamp),
            )

    def set_telegram_user_role(self, chat_id: str, role: str | int) -> bool:
        level = str(self.normalize_access_level(role))
        with self._conn:
            cur = self._conn.execute(
                "UPDATE telegram_users SET role=? WHERE chat_id=?",
                (level, str(chat_id).strip()),
            )
            return cur.rowcount > 0

    def remove_telegram_user(self, chat_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute("DELETE FROM telegram_users WHERE chat_id=?", (str(chat_id).strip(),))
            return cur.rowcount > 0

    def set_telegram_user_enabled(self, chat_id: str, enabled: bool) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE telegram_users SET enabled=? WHERE chat_id=?",
                (1 if enabled else 0, str(chat_id).strip()),
            )
            return cur.rowcount > 0

    def get_telegram_user(self, chat_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT chat_id, label, role, enabled, added_at FROM telegram_users WHERE chat_id=?",
            (str(chat_id).strip(),),
        ).fetchone()
        if row is None:
            return None
        level = self.normalize_access_level(row[2])
        return {
            "chat_id": row[0],
            "label": row[1],
            "role": row[2],
            "level": level,
            "enabled": bool(row[3]),
            "added_at": row[4],
        }

    def list_telegram_users(self, enabled_only: bool = False) -> list[dict]:
        sql = "SELECT chat_id, label, role, enabled, added_at FROM telegram_users"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY CASE WHEN role IN ('3', 'admin') THEN 0 WHEN role IN ('2', 'user', 'editor') THEN 1 ELSE 2 END, added_at ASC"
        return [
            {
                "chat_id": row[0],
                "label": row[1],
                "role": row[2],
                "level": self.normalize_access_level(row[2]),
                "enabled": bool(row[3]),
                "added_at": row[4],
            }
            for row in self._conn.execute(sql)
        ]

    def assign_user_rule(self, chat_id: str, rule_id: str, now: datetime | None = None) -> None:
        with self._conn:
            self._conn.execute(
                """INSERT INTO user_rules(chat_id, rule_id, added_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(chat_id, rule_id) DO NOTHING""",
                (str(chat_id).strip(), str(rule_id).strip(), _iso(now or utcnow())),
            )

    def unassign_user_rule(self, chat_id: str, rule_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM user_rules WHERE chat_id=? AND rule_id=?",
                (str(chat_id).strip(), str(rule_id).strip()),
            )
            return cur.rowcount > 0

    def list_user_rules(self, chat_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT rule_id FROM user_rules WHERE chat_id=? ORDER BY added_at ASC",
            (str(chat_id).strip(),),
        ).fetchall()
        return [str(r[0]) for r in rows]

    def list_rule_users(self, rule_id: str) -> list[str]:
        rows = self._conn.execute(
            "SELECT chat_id FROM user_rules WHERE rule_id=? ORDER BY added_at ASC",
            (str(rule_id).strip(),),
        ).fetchall()
        return [str(r[0]) for r in rows]

    def get_bot_state(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM bot_state WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else None

    def set_bot_state(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO bot_state(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )

    # ----- notification outbox -------------------------------------------
    def enqueue_notification(
        self,
        channel: str,
        dedup_key: str,
        ad_id: int,
        rule_id: str,
        rule_name: str,
        monitored_region: str | None,
        payload_json: str,
        now: datetime,
        chat_id: str = "",
    ) -> bool:
        """Enqueue a notification in the persistent outbox. Returns True if inserted."""
        with self._conn:
            cur = self._conn.execute(
                """INSERT INTO notification_outbox
                   (channel, dedup_key, chat_id, ad_id, rule_id, rule_name, monitored_region,
                    payload_json, status, attempts, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?)
                   ON CONFLICT(channel, dedup_key) DO NOTHING""",
                (
                    channel,
                    dedup_key,
                    str(chat_id),
                    int(ad_id),
                    rule_id,
                    rule_name,
                    monitored_region,
                    payload_json,
                    _iso(now),
                ),
            )
            return cur.rowcount > 0

    def get_pending_notifications(self, channel: str, now: datetime, limit: int = 20) -> list[dict]:
        stamp = _iso(now)
        rows = self._conn.execute(
            """SELECT id, channel, dedup_key, chat_id, ad_id, rule_id, rule_name, monitored_region,
                      payload_json, attempts, created_at
               FROM notification_outbox
               WHERE channel=? AND status='pending'
                 AND (next_retry_at IS NULL OR next_retry_at <= ?)
               ORDER BY id ASC
               LIMIT ?""",
            (channel, stamp, int(limit)),
        )
        keys = (
            "id", "channel", "dedup_key", "chat_id", "ad_id", "rule_id", "rule_name",
            "monitored_region", "payload_json", "attempts", "created_at",
        )
        return [dict(zip(keys, row)) for row in rows]

    def mark_notification_sent(self, outbox_id: int, now: datetime) -> None:
        with self._conn:
            self._conn.execute(
                """UPDATE notification_outbox
                   SET status='sent', sent_at=?, next_retry_at=NULL, last_error=NULL
                   WHERE id=?""",
                (_iso(now), int(outbox_id)),
            )

    def mark_notification_retry(
        self,
        outbox_id: int,
        error: str,
        next_retry_at: datetime | None = None,
        permanent: bool = False,
    ) -> None:
        status = "failed" if permanent else "pending"
        retry_str = _iso(next_retry_at) if next_retry_at is not None else None
        with self._conn:
            self._conn.execute(
                """UPDATE notification_outbox
                   SET status=?, attempts=attempts + 1, next_retry_at=?, last_error=?
                   WHERE id=?""",
                (status, retry_str, error[:500], int(outbox_id)),
            )

    def retry_failed_notifications(self, channel: str = "telegram") -> int:
        """Reset permanently failed notifications back to pending so they can be retried."""
        with self._conn:
            return self._conn.execute(
                """UPDATE notification_outbox
                   SET status='pending', attempts=0, next_retry_at=NULL
                   WHERE channel=? AND status='failed'""",
                (channel,),
            ).rowcount

    def outbox_counts(self, channel: str = "telegram") -> dict[str, int]:
        counts = {"pending": 0, "sent": 0, "failed": 0}
        rows = self._conn.execute(
            "SELECT status, COUNT(*) FROM notification_outbox WHERE channel=? GROUP BY status",
            (channel,),
        ).fetchall()
        for status, count in rows:
            if status in counts:
                counts[status] = int(count)
        return counts

    # ----- reading -------------------------------------------------------
    def get_new_ads(self, limit: int | None = None) -> list[dict]:
        sql = (
            "SELECT ad_id, rule_id, found_at, title, price_minor, currency, region, url, "
            "published_at, details, description, location, monitored_region, category, "
            "subcategory, section, seller_type FROM new_ads "
            "ORDER BY found_at DESC, COALESCE(published_at, '') DESC, id DESC"
        )
        params: tuple = ()
        if limit is not None:
            sql += " LIMIT ?"
            params = (int(limit),)
        keys = (
            "ad_id", "rule_id", "found_at", "title", "price_minor", "currency", "region",
            "url", "published_at", "details", "description", "location", "monitored_region",
            "category", "subcategory", "section", "seller_type",
        )
        return [dict(zip(keys, row)) for row in self._conn.execute(sql, params)]

    def count_new_ads(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM new_ads").fetchone()[0])

    def count_seen(self, rule_id: str) -> int:
        return int(
            self._conn.execute("SELECT COUNT(*) FROM seen_ads WHERE rule_id=?", (rule_id,)).fetchone()[0]
        )

    def count_found(self, rule_id: str) -> int:
        return int(
            self._conn.execute("SELECT COUNT(*) FROM new_ads WHERE rule_id=?", (rule_id,)).fetchone()[0]
        )

    def rule_states(self) -> dict[str, dict]:
        rows = self._conn.execute(
            "SELECT rule_id, fingerprint, baseline_at, last_ok_at, last_error_at, last_error FROM rule_state"
        )
        keys = ("rule_id", "fingerprint", "baseline_at", "last_ok_at", "last_error_at", "last_error")
        return {row[0]: dict(zip(keys, row)) for row in rows}

    # ----- maintenance ---------------------------------------------------
    def prune(self, now: datetime) -> tuple[int, int]:
        seen_cut = _iso(now - timedelta(days=SEEN_KEEP_DAYS))
        found_cut = _iso(now - timedelta(days=FOUND_KEEP_DAYS))
        with self._conn:
            seen = self._conn.execute("DELETE FROM seen_ads WHERE last_seen_at < ?", (seen_cut,)).rowcount
            found = self._conn.execute("DELETE FROM new_ads WHERE found_at < ?", (found_cut,)).rowcount
            self._conn.execute("DELETE FROM description_cache WHERE fetched_at < ?", (found_cut,))
            self._conn.execute(
                "DELETE FROM notification_outbox WHERE status IN ('sent', 'failed') AND created_at < ?",
                (found_cut,),
            )
        return seen, found

    def reset(self) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM seen_ads")
            self._conn.execute("DELETE FROM new_ads")
            self._conn.execute("DELETE FROM rule_state")
            self._conn.execute("DELETE FROM description_cache")
            self._conn.execute("DELETE FROM notification_outbox")
