"""SQLite storage: what was already seen, what was found, description cache,
persistent multi-user notification outbox, Telegram users/state, and rule state.

All changes made by one scan are written in ONE transaction, so a crash can
neither lose a new ad nor report it twice.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from core.models import Listing

SCHEMA_VERSION = 12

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
            conn.create_function("LOWER_U", 1, lambda s: str(s).lower() if s is not None else "")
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
            self._migrate_v5_to_v6()
            self._migrate_v6_to_v7()
            self._migrate_v7_to_v8()
            self._migrate_v8_to_v9()
            self._migrate_v9_to_v10()
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 3:
            self._migrate_v3_to_v4()
            self._migrate_v4_to_v5()
            self._migrate_v5_to_v6()
            self._migrate_v6_to_v7()
            self._migrate_v7_to_v8()
            self._migrate_v8_to_v9()
            self._migrate_v9_to_v10()
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 4:
            self._migrate_v4_to_v5()
            self._migrate_v5_to_v6()
            self._migrate_v6_to_v7()
            self._migrate_v7_to_v8()
            self._migrate_v8_to_v9()
            self._migrate_v9_to_v10()
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 5:
            self._migrate_v5_to_v6()
            self._migrate_v6_to_v7()
            self._migrate_v7_to_v8()
            self._migrate_v8_to_v9()
            self._migrate_v9_to_v10()
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 6:
            self._migrate_v6_to_v7()
            self._migrate_v7_to_v8()
            self._migrate_v8_to_v9()
            self._migrate_v9_to_v10()
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 7:
            self._migrate_v7_to_v8()
            self._migrate_v8_to_v9()
            self._migrate_v9_to_v10()
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 8:
            self._migrate_v8_to_v9()
            self._migrate_v9_to_v10()
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 9:
            self._migrate_v9_to_v10()
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 10:
            self._migrate_v10_to_v11()
            self._migrate_v11_to_v12()
            return
        if version == 11:
            self._migrate_v11_to_v12()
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
            self._create_v7_tables()
            self._create_v9_tables()
            self._create_v10_tables()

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
                chat_id     TEXT PRIMARY KEY,
                label       TEXT,
                role        TEXT NOT NULL DEFAULT 'user',
                enabled     INTEGER NOT NULL DEFAULT 1,
                added_at    TEXT NOT NULL,
                lang        TEXT NOT NULL DEFAULT 'en',
                nickname    TEXT,
                in_chat     INTEGER NOT NULL DEFAULT 0,
                banned             INTEGER NOT NULL DEFAULT 0,
                chat_banned        INTEGER NOT NULL DEFAULT 0,
                chat_history_limit INTEGER NOT NULL DEFAULT 15,
                chat_auto_history  INTEGER NOT NULL DEFAULT 0,
                chat_ttl_seconds   INTEGER NOT NULL DEFAULT 0,
                public_muted       INTEGER NOT NULL DEFAULT 0,
                active_subchat_id  INTEGER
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
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (5,))

    def _migrate_v5_to_v6(self) -> None:
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(telegram_users)").fetchall()}
        with self._conn:
            if "lang" not in cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN lang TEXT NOT NULL DEFAULT 'en'")
            if "nickname" not in cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN nickname TEXT")
            if "in_chat" not in cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN in_chat INTEGER NOT NULL DEFAULT 0")
            if "banned" not in cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN banned INTEGER NOT NULL DEFAULT 0")
            if "chat_banned" not in cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN chat_banned INTEGER NOT NULL DEFAULT 0")
            self._conn.execute("UPDATE telegram_users SET role='admin' WHERE role IN ('3', 'admin', 'owner')")
            self._conn.execute("UPDATE telegram_users SET role='user' WHERE role NOT IN ('admin')")
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (6,))

    def _create_v7_tables(self) -> None:
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS chat_messages (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id    TEXT NOT NULL,
                nickname   TEXT NOT NULL,
                msg_type   TEXT NOT NULL,
                text       TEXT,
                file_id    TEXT,
                created_at    TEXT NOT NULL,
                expires_at    TEXT,
                subchat_id    INTEGER,
                reply_to_text TEXT
            )"""
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_messages_id ON chat_messages(id DESC)")

    def _migrate_v6_to_v7(self) -> None:
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(telegram_users)").fetchall()}
        with self._conn:
            if "chat_history_limit" not in cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN chat_history_limit INTEGER NOT NULL DEFAULT 15")
            if "chat_auto_history" not in cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN chat_auto_history INTEGER NOT NULL DEFAULT 0")
            self._create_v7_tables()
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (7,))

    def _migrate_v7_to_v8(self) -> None:
        u_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(telegram_users)").fetchall()}
        c_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
        with self._conn:
            if "chat_ttl_seconds" not in u_cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN chat_ttl_seconds INTEGER NOT NULL DEFAULT 0")
            if "expires_at" not in c_cols:
                self._conn.execute("ALTER TABLE chat_messages ADD COLUMN expires_at TEXT")
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (8,))

    def _create_v9_tables(self) -> None:
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS dm_messages (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_id    TEXT NOT NULL,
                recipient_id TEXT NOT NULL,
                sender_nick  TEXT NOT NULL,
                msg_type     TEXT NOT NULL,
                text         TEXT,
                file_id      TEXT,
                created_at   TEXT NOT NULL,
                expires_at   TEXT
            )"""
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_dm_pair ON dm_messages(sender_id, recipient_id, id DESC)")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS dm_blocks (
                blocker_id TEXT NOT NULL,
                blocked_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (blocker_id, blocked_id)
            ) WITHOUT ROWID"""
        )

    def _migrate_v8_to_v9(self) -> None:
        u_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(telegram_users)").fetchall()}
        with self._conn:
            if "public_muted" not in u_cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN public_muted INTEGER NOT NULL DEFAULT 0")
            self._create_v9_tables()
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (9,))

    def _create_v10_tables(self) -> None:
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS subchats (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                slug                TEXT UNIQUE NOT NULL,
                name                TEXT NOT NULL,
                creator_id          TEXT NOT NULL,
                password_hash       TEXT,
                created_at          TEXT NOT NULL,
                auto_history        INTEGER NOT NULL DEFAULT 1,
                ttl_seconds         INTEGER NOT NULL DEFAULT 0,
                save_history        INTEGER NOT NULL DEFAULT 1,
                save_disabled_until TEXT,
                allow_history_view  INTEGER NOT NULL DEFAULT 1,
                listed_in_browser   INTEGER NOT NULL DEFAULT 0,
                ranking_excluded    INTEGER NOT NULL DEFAULT 0,
                can_set_emoji       INTEGER NOT NULL DEFAULT 0,
                badge_emoji         TEXT
            )"""
        )
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS subchat_members (
                subchat_id INTEGER NOT NULL,
                chat_id    TEXT NOT NULL,
                role       TEXT NOT NULL DEFAULT 'member',
                banned     INTEGER NOT NULL DEFAULT 0,
                joined_at  TEXT NOT NULL,
                PRIMARY KEY (subchat_id, chat_id)
            ) WITHOUT ROWID"""
        )

    def _migrate_v9_to_v10(self) -> None:
        u_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(telegram_users)").fetchall()}
        c_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
        with self._conn:
            if "active_subchat_id" not in u_cols:
                self._conn.execute("ALTER TABLE telegram_users ADD COLUMN active_subchat_id INTEGER")
            if "subchat_id" not in c_cols:
                self._conn.execute("ALTER TABLE chat_messages ADD COLUMN subchat_id INTEGER")
            if "reply_to_text" not in c_cols:
                self._conn.execute("ALTER TABLE chat_messages ADD COLUMN reply_to_text TEXT")
            self._create_v10_tables()
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (10,))

    def _migrate_v10_to_v11(self) -> None:
        s_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(subchats)").fetchall()}
        with self._conn:
            if "auto_history" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN auto_history INTEGER NOT NULL DEFAULT 1")
            if "ttl_seconds" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN ttl_seconds INTEGER NOT NULL DEFAULT 0")
            if "save_history" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN save_history INTEGER NOT NULL DEFAULT 1")
            if "save_disabled_until" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN save_disabled_until TEXT")
            if "allow_history_view" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN allow_history_view INTEGER NOT NULL DEFAULT 1")
            self._conn.execute("DELETE FROM schema_version")
            self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (11,))

    def _migrate_v11_to_v12(self) -> None:
        s_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(subchats)").fetchall()}
        with self._conn:
            if "listed_in_browser" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN listed_in_browser INTEGER NOT NULL DEFAULT 0")
            if "ranking_excluded" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN ranking_excluded INTEGER NOT NULL DEFAULT 0")
            if "can_set_emoji" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN can_set_emoji INTEGER NOT NULL DEFAULT 0")
            if "badge_emoji" not in s_cols:
                self._conn.execute("ALTER TABLE subchats ADD COLUMN badge_emoji TEXT")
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
    def normalize_role(role: str | int | None) -> str:
        raw = str(role or "").strip().lower()
        return "admin" if raw in ("3", "admin", "owner") else "user"

    @staticmethod
    def normalize_access_level(role: str | int | None) -> int:
        return 3 if str(role or "").strip().lower() in ("3", "admin", "owner") else 2

    def sync_telegram_users(
        self,
        chat_ids: Iterable[str],
        admin_ids: Iterable[str],
        now: datetime,
    ) -> None:
        """Seed/update configured Telegram users from .env without wiping user preferences."""
        admin_set = {str(a).strip() for a in admin_ids if str(a).strip()}
        stamp = _iso(now)
        with self._conn:
            for raw_cid in chat_ids:
                cid = str(raw_cid).strip()
                if not cid:
                    continue
                role = "admin" if cid in admin_set else "user"
                self._conn.execute(
                    """INSERT INTO telegram_users(chat_id, label, role, enabled, added_at, lang)
                       VALUES (?, NULL, ?, 1, ?, 'en')
                       ON CONFLICT(chat_id) DO UPDATE SET
                           role = CASE WHEN excluded.role='admin' THEN 'admin' ELSE telegram_users.role END""",
                    (cid, role, stamp),
                )

    def ensure_telegram_user(
        self,
        chat_id: str,
        label: str | None = None,
        now: datetime | None = None,
    ) -> dict:
        """Auto-register any Telegram user on first contact (open entry)."""
        cid = str(chat_id).strip()
        existing = self.get_telegram_user(cid)
        if existing is not None:
            return existing
        stamp = _iso(now or utcnow())
        with self._conn:
            self._conn.execute(
                """INSERT INTO telegram_users(chat_id, label, role, enabled, added_at, lang)
                   VALUES (?, ?, 'user', 1, ?, 'en')
                   ON CONFLICT(chat_id) DO NOTHING""",
                (cid, label, stamp),
            )
        return self.get_telegram_user(cid)  # type: ignore[return-value]

    def add_telegram_user(
        self,
        chat_id: str,
        label: str | None = None,
        role: str | int = "user",
        now: datetime | None = None,
    ) -> None:
        cid = str(chat_id).strip()
        stamp = _iso(now or utcnow())
        clean_role = self.normalize_role(role)
        with self._conn:
            self._conn.execute(
                """INSERT INTO telegram_users(chat_id, label, role, enabled, added_at, lang)
                   VALUES (?, ?, ?, 1, ?, 'en')
                   ON CONFLICT(chat_id) DO UPDATE SET
                       label = COALESCE(excluded.label, telegram_users.label),
                       role = excluded.role,
                       enabled = 1,
                       banned = 0""",
                (cid, label, clean_role, stamp),
            )

    def set_telegram_user_role(self, chat_id: str, role: str | int) -> bool:
        clean_role = self.normalize_role(role)
        with self._conn:
            cur = self._conn.execute(
                "UPDATE telegram_users SET role=? WHERE chat_id=?",
                (clean_role, str(chat_id).strip()),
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

    def set_user_lang(self, chat_id: str, lang: str) -> bool:
        clean = "be-tarask" if lang == "be-tarask" else "en"
        with self._conn:
            cur = self._conn.execute(
                "UPDATE telegram_users SET lang=? WHERE chat_id=?",
                (clean, str(chat_id).strip()),
            )
            return cur.rowcount > 0

    def set_user_nickname(self, chat_id: str, nickname: str) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE telegram_users SET nickname=? WHERE chat_id=?",
                (nickname.strip()[:40], str(chat_id).strip()),
            )
            return cur.rowcount > 0

    def set_user_in_chat(self, chat_id: str, in_chat: bool) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE telegram_users SET in_chat=? WHERE chat_id=?",
                (1 if in_chat else 0, str(chat_id).strip()),
            )
            return cur.rowcount > 0

    def set_user_banned(self, chat_id: str, banned: bool) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE telegram_users SET banned=?, in_chat=CASE WHEN ? THEN 0 ELSE in_chat END WHERE chat_id=?",
                (1 if banned else 0, 1 if banned else 0, str(chat_id).strip()),
            )
            return cur.rowcount > 0

    def set_user_chat_banned(self, chat_id: str, chat_banned: bool) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE telegram_users SET chat_banned=?, in_chat=CASE WHEN ? THEN 0 ELSE in_chat END WHERE chat_id=?",
                (1 if chat_banned else 0, 1 if chat_banned else 0, str(chat_id).strip()),
            )
            return cur.rowcount > 0

    @staticmethod
    def _row_to_user(row: tuple) -> dict:
        role = Database.normalize_role(row[2])
        return {
            "chat_id": row[0],
            "label": row[1],
            "role": role,
            "level": 3 if role == "admin" else 2,
            "enabled": bool(row[3]),
            "added_at": row[4],
            "lang": row[5] or "en",
            "nickname": row[6],
            "in_chat": bool(row[7]),
            "banned": bool(row[8]),
            "chat_banned": bool(row[9]),
            "chat_history_limit": int(row[10]) if len(row) > 10 and row[10] else 15,
            "chat_auto_history": bool(row[11]) if len(row) > 11 else False,
            "chat_ttl_seconds": int(row[12]) if len(row) > 12 and row[12] else 0,
            "public_muted": bool(row[13]) if len(row) > 13 else False,
            "active_subchat_id": int(row[14]) if len(row) > 14 and row[14] is not None else None,
        }

    def set_user_chat_settings(
        self,
        chat_id: str,
        history_limit: int | None = None,
        auto_history: bool | None = None,
        ttl_seconds: int | None = None,
    ) -> None:
        cid = str(chat_id).strip()
        with self._conn:
            if history_limit is not None:
                self._conn.execute(
                    "UPDATE telegram_users SET chat_history_limit=? WHERE chat_id=?",
                    (max(5, min(100, int(history_limit))), cid),
                )
            if auto_history is not None:
                self._conn.execute(
                    "UPDATE telegram_users SET chat_auto_history=? WHERE chat_id=?",
                    (1 if auto_history else 0, cid),
                )
            if ttl_seconds is not None:
                self._conn.execute(
                    "UPDATE telegram_users SET chat_ttl_seconds=? WHERE chat_id=?",
                    (max(0, int(ttl_seconds)), cid),
                )

    def save_chat_message(
        self,
        chat_id: str,
        nickname: str,
        msg_type: str,
        text: str | None = None,
        file_id: str | None = None,
        now: datetime | None = None,
        ttl_seconds: int = 0,
        subchat_id: int | None = None,
        reply_to_text: str | None = None,
    ) -> int:
        ts = now or utcnow()
        stamp = _iso(ts)
        exp = _iso(ts + timedelta(seconds=int(ttl_seconds))) if ttl_seconds and int(ttl_seconds) > 0 else None
        with self._conn:
            cur = self._conn.execute(
                """INSERT INTO chat_messages(chat_id, nickname, msg_type, text, file_id, created_at, expires_at, subchat_id, reply_to_text)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (str(chat_id).strip(), nickname, msg_type, text, file_id, stamp, exp, subchat_id, reply_to_text),
            )
            return int(cur.lastrowid or 0)

    def purge_expired_chat_messages(self, now: datetime | None = None) -> int:
        stamp = _iso(now or utcnow())
        with self._conn:
            c1 = self._conn.execute(
                "DELETE FROM chat_messages WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (stamp,),
            ).rowcount
            c2 = self._conn.execute(
                "DELETE FROM dm_messages WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (stamp,),
            ).rowcount
            return c1 + c2

    def get_chat_history(self, limit: int = 15, now: datetime | None = None) -> list[dict]:
        stamp = _iso(now or utcnow())
        rows = self._conn.execute(
            """SELECT id, chat_id, nickname, msg_type, text, file_id, created_at, expires_at
               FROM chat_messages
               WHERE expires_at IS NULL OR expires_at > ?
               ORDER BY id DESC LIMIT ?""",
            (stamp, max(1, int(limit))),
        ).fetchall()
        keys = ("id", "chat_id", "nickname", "msg_type", "text", "file_id", "created_at", "expires_at")
        return [dict(zip(keys, row)) for row in reversed(rows)]

    def get_chat_history_page(
        self,
        page: int = 1,
        page_size: int = 10,
        query: str | None = None,
        now: datetime | None = None,
        subchat_id: int | None = None,
    ) -> tuple[list[dict], int, int]:
        """Return (rows, total_count, total_pages) where page=1 is the latest messages."""
        size = max(1, int(page_size))
        stamp = _iso(now or utcnow())
        clauses = ["(expires_at IS NULL OR expires_at > ?)"]
        params: list = [stamp]
        if subchat_id is None:
            clauses.append("subchat_id IS NULL")
        else:
            clauses.append("subchat_id = ?")
            params.append(int(subchat_id))
        cleaned = str(query or "").strip().lower()
        if cleaned:
            like = f"%{cleaned}%"
            clauses.append("(LOWER_U(COALESCE(text, '')) LIKE ? OR LOWER_U(nickname) LIKE ? OR LOWER_U(msg_type) LIKE ?)")
            params.extend([like, like, like])

        where = "WHERE " + " AND ".join(clauses)
        total = int(self._conn.execute(f"SELECT COUNT(*) FROM chat_messages {where}", tuple(params)).fetchone()[0])
        total_pages = max(1, (total + size - 1) // size)
        cur_page = max(1, min(int(page), total_pages))
        offset = (cur_page - 1) * size

        rows = self._conn.execute(
            f"""SELECT id, chat_id, nickname, msg_type, text, file_id, created_at, expires_at, subchat_id, reply_to_text
                FROM chat_messages {where}
                ORDER BY id DESC LIMIT ? OFFSET ?""",
            (*params, size, offset),
        ).fetchall()
        keys = ("id", "chat_id", "nickname", "msg_type", "text", "file_id", "created_at", "expires_at", "subchat_id", "reply_to_text")
        return [dict(zip(keys, row)) for row in reversed(rows)], total, total_pages

    def get_chat_message(self, msg_id: int, now: datetime | None = None) -> dict | None:
        stamp = _iso(now or utcnow())
        row = self._conn.execute(
            """SELECT id, chat_id, nickname, msg_type, text, file_id, created_at, expires_at, subchat_id, reply_to_text
               FROM chat_messages WHERE id=? AND (expires_at IS NULL OR expires_at > ?)""",
            (int(msg_id), stamp),
        ).fetchone()
        if row is None:
            return None
        keys = ("id", "chat_id", "nickname", "msg_type", "text", "file_id", "created_at", "expires_at", "subchat_id", "reply_to_text")
        return dict(zip(keys, row))

    # ----- subchats (servers) --------------------------------------------
    @staticmethod
    def _hash_password(password: str) -> str:
        return hashlib.sha256(("jcufar_sub:" + password).encode("utf-8")).hexdigest()

    def create_subchat(self, slug: str, name: str, creator_id: str, password: str | None = None, now: datetime | None = None) -> dict:
        stamp = _iso(now or utcnow())
        pwd_hash = self._hash_password(password) if password else None
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO subchats(slug, name, creator_id, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (slug.strip().lower(), name.strip()[:60], str(creator_id).strip(), pwd_hash, stamp),
            )
            sub_id = int(cur.lastrowid or 0)
            self._conn.execute(
                "INSERT INTO subchat_members(subchat_id, chat_id, role, banned, joined_at) VALUES (?, ?, 'admin', 0, ?)",
                (sub_id, str(creator_id).strip(), stamp),
            )
        return self.get_subchat(sub_id)  # type: ignore[return-value]

    _SUBCHAT_COLS = (
        "id, slug, name, creator_id, password_hash, created_at, "
        "auto_history, ttl_seconds, save_history, save_disabled_until, allow_history_view, "
        "listed_in_browser, ranking_excluded, can_set_emoji, badge_emoji"
    )

    def get_subchat(self, subchat_id: int) -> dict | None:
        row = self._conn.execute(
            f"SELECT {self._SUBCHAT_COLS} FROM subchats WHERE id=?",
            (int(subchat_id),),
        ).fetchone()
        return self._row_to_subchat(row) if row else None

    def get_subchat_by_slug(self, slug: str) -> dict | None:
        row = self._conn.execute(
            f"SELECT {self._SUBCHAT_COLS} FROM subchats WHERE slug=?",
            (slug.strip().lower(),),
        ).fetchone()
        return self._row_to_subchat(row) if row else None

    @staticmethod
    def _row_to_subchat(row: tuple) -> dict:
        return {
            "id": int(row[0]),
            "slug": row[1],
            "name": row[2],
            "creator_id": row[3],
            "has_password": bool(row[4]),
            "password_hash": row[4],
            "created_at": row[5],
            "auto_history": bool(row[6]) if len(row) > 6 else True,
            "ttl_seconds": int(row[7]) if len(row) > 7 and row[7] else 0,
            "save_history": bool(row[8]) if len(row) > 8 else True,
            "save_disabled_until": row[9] if len(row) > 9 else None,
            "allow_history_view": bool(row[10]) if len(row) > 10 else True,
            "listed_in_browser": bool(row[11]) if len(row) > 11 else False,
            "ranking_excluded": bool(row[12]) if len(row) > 12 else False,
            "can_set_emoji": bool(row[13]) if len(row) > 13 else False,
            "badge_emoji": row[14] if len(row) > 14 else None,
        }

    def list_subchats(self) -> list[dict]:
        rows = self._conn.execute(
            f"SELECT {self._SUBCHAT_COLS} FROM subchats ORDER BY id ASC"
        ).fetchall()
        return [self._row_to_subchat(r) for r in rows]

    def rename_subchat(self, subchat_id: int, name: str) -> bool:
        clean = name.strip()[:60]
        if not clean:
            return False
        with self._conn:
            cur = self._conn.execute("UPDATE subchats SET name=? WHERE id=?", (clean, int(subchat_id)))
            return cur.rowcount > 0

    def update_subchat_settings(
        self,
        subchat_id: int,
        *,
        auto_history: bool | None = None,
        ttl_seconds: int | None = None,
        save_history: bool | None = None,
        save_disabled_until: str | None = "__UNSET__",
        allow_history_view: bool | None = None,
        listed_in_browser: bool | None = None,
    ) -> None:
        sid = int(subchat_id)
        with self._conn:
            if auto_history is not None:
                self._conn.execute("UPDATE subchats SET auto_history=? WHERE id=?", (1 if auto_history else 0, sid))
            if ttl_seconds is not None:
                self._conn.execute("UPDATE subchats SET ttl_seconds=? WHERE id=?", (max(0, int(ttl_seconds)), sid))
            if save_history is not None:
                self._conn.execute("UPDATE subchats SET save_history=? WHERE id=?", (1 if save_history else 0, sid))
            if save_disabled_until != "__UNSET__":
                self._conn.execute("UPDATE subchats SET save_disabled_until=? WHERE id=?", (save_disabled_until, sid))
            if allow_history_view is not None:
                self._conn.execute(
                    "UPDATE subchats SET allow_history_view=? WHERE id=?",
                    (1 if allow_history_view else 0, sid),
                )
            if listed_in_browser is not None:
                self._conn.execute(
                    "UPDATE subchats SET listed_in_browser=? WHERE id=?",
                    (1 if listed_in_browser else 0, sid),
                )

    @staticmethod
    def is_subchat_history_saving_enabled(sub: dict, now: datetime | None = None) -> bool:
        if not sub.get("save_history", True):
            return False
        until = sub.get("save_disabled_until")
        if until:
            stamp = _iso(now or utcnow())
            if str(until) > stamp:
                return False
        return True

    def clear_subchat_history(self, subchat_id: int) -> int:
        with self._conn:
            return self._conn.execute("DELETE FROM chat_messages WHERE subchat_id=?", (int(subchat_id),)).rowcount

    def set_subchat_password(self, subchat_id: int, password: str | None) -> None:
        pwd_hash = self._hash_password(password) if password else None
        with self._conn:
            if pwd_hash:
                self._conn.execute(
                    "UPDATE subchats SET password_hash=?, listed_in_browser=0 WHERE id=?",
                    (pwd_hash, int(subchat_id)),
                )
            else:
                self._conn.execute("UPDATE subchats SET password_hash=NULL WHERE id=?", (int(subchat_id),))

    def set_subchat_badge_emoji(self, subchat_id: int, emoji: str | None) -> bool:
        clean = emoji.strip()[:8] if emoji and emoji.strip() else None
        with self._conn:
            cur = self._conn.execute("UPDATE subchats SET badge_emoji=? WHERE id=?", (clean, int(subchat_id)))
            return cur.rowcount > 0

    def list_browser_subchats(self, sort_by: str = "new", query: str | None = None) -> list[dict]:
        s_cols = ", ".join(f"s.{c.strip()}" for c in self._SUBCHAT_COLS.split(","))
        clauses = ["s.listed_in_browser=1", "s.password_hash IS NULL"]
        params: list = []
        cleaned = str(query or "").strip().lower()
        if cleaned:
            clauses.append("LOWER_U(s.name) LIKE ?")
            params.append(f"%{cleaned}%")
        order = "member_count DESC, s.id ASC" if sort_by == "top" else "s.id DESC"
        rows = self._conn.execute(
            f"""SELECT {s_cols},
                       (SELECT COUNT(*) FROM subchat_members m WHERE m.subchat_id=s.id AND m.banned=0) AS member_count
                FROM subchats s
                WHERE {' AND '.join(clauses)}
                ORDER BY {order}""",
            tuple(params),
        ).fetchall()
        res = []
        for row in rows:
            item = self._row_to_subchat(row[:-1])
            item["member_count"] = int(row[-1])
            res.append(item)
        return res

    def list_ranking_subchats(self) -> list[dict]:
        s_cols = ", ".join(f"s.{c.strip()}" for c in self._SUBCHAT_COLS.split(","))
        rows = self._conn.execute(
            f"""SELECT {s_cols},
                       (SELECT COUNT(*) FROM subchat_members m WHERE m.subchat_id=s.id AND m.banned=0) AS member_count
                FROM subchats s
                WHERE s.listed_in_browser=1 AND s.password_hash IS NULL AND s.ranking_excluded=0
                ORDER BY member_count DESC, s.id ASC"""
        ).fetchall()
        res = []
        for row in rows:
            item = self._row_to_subchat(row[:-1])
            item["member_count"] = int(row[-1])
            res.append(item)
        return res

    @staticmethod
    def ranking_boundaries(now: datetime | None = None) -> tuple[datetime, datetime]:
        cur = (now or utcnow()).astimezone(timezone.utc)
        days_since_fri = (cur.weekday() - 4) % 7
        last_fri = (cur - timedelta(days=days_since_fri)).replace(hour=18, minute=0, second=0, microsecond=0)
        if last_fri > cur:
            last_fri -= timedelta(days=7)
        return last_fri, last_fri + timedelta(days=7)

    def process_weekly_ranking(self, now: datetime | None = None) -> dict | None:
        cur = (now or utcnow()).astimezone(timezone.utc)
        last_fri, _ = self.ranking_boundaries(cur)
        last_iso = _iso(last_fri)
        prev = self.get_bot_state("last_ranking_finalized_at")
        if prev is None:
            self.set_bot_state("last_ranking_finalized_at", last_iso)
            return None
        if prev >= last_iso:
            return None
        candidates = self.list_ranking_subchats()
        winner = candidates[0] if candidates else None
        with self._conn:
            if winner is not None:
                self._conn.execute(
                    "UPDATE subchats SET can_set_emoji=1, ranking_excluded=1 WHERE id=?",
                    (winner["id"],),
                )
        self.set_bot_state("last_ranking_finalized_at", last_iso)
        return self.get_subchat(winner["id"]) if winner is not None else None

    def check_subchat_password(self, subchat_id: int, password: str) -> bool:
        sub = self.get_subchat(subchat_id)
        if sub is None:
            return False
        if not sub["password_hash"]:
            return True
        return sub["password_hash"] == self._hash_password(password)

    def delete_subchat(self, subchat_id: int) -> bool:
        sid = int(subchat_id)
        with self._conn:
            self._conn.execute("UPDATE telegram_users SET active_subchat_id=NULL WHERE active_subchat_id=?", (sid,))
            self._conn.execute("DELETE FROM chat_messages WHERE subchat_id=?", (sid,))
            self._conn.execute("DELETE FROM subchat_members WHERE subchat_id=?", (sid,))
            cur = self._conn.execute("DELETE FROM subchats WHERE id=?", (sid,))
            return cur.rowcount > 0

    def get_subchat_member(self, subchat_id: int, chat_id: str) -> dict | None:
        row = self._conn.execute(
            "SELECT subchat_id, chat_id, role, banned, joined_at FROM subchat_members WHERE subchat_id=? AND chat_id=?",
            (int(subchat_id), str(chat_id).strip()),
        ).fetchone()
        if not row:
            return None
        return {"subchat_id": int(row[0]), "chat_id": row[1], "role": row[2], "banned": bool(row[3]), "joined_at": row[4]}

    def join_subchat(self, subchat_id: int, chat_id: str, now: datetime | None = None) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO subchat_members(subchat_id, chat_id, role, banned, joined_at) VALUES (?, ?, 'member', 0, ?) ON CONFLICT DO NOTHING",
                (int(subchat_id), str(chat_id).strip(), _iso(now or utcnow())),
            )

    def set_subchat_member_banned(self, subchat_id: int, chat_id: str, banned: bool) -> bool:
        sid, cid = int(subchat_id), str(chat_id).strip()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE subchat_members SET banned=? WHERE subchat_id=? AND chat_id=?",
                (1 if banned else 0, sid, cid),
            )
            if banned:
                self._conn.execute(
                    "UPDATE telegram_users SET active_subchat_id=NULL WHERE chat_id=? AND active_subchat_id=?",
                    (cid, sid),
                )
            return cur.rowcount > 0

    def list_subchat_members(self, subchat_id: int) -> list[dict]:
        u_cols = ", ".join(f"u.{c.strip()}" for c in self._USER_COLS.split(","))
        rows = self._conn.execute(
            f"""SELECT {u_cols}, m.role, m.banned
                FROM subchat_members m
                JOIN telegram_users u ON u.chat_id = m.chat_id
                WHERE m.subchat_id=?
                ORDER BY CASE WHEN m.role='admin' THEN 0 ELSE 1 END, m.joined_at ASC""",
            (int(subchat_id),),
        ).fetchall()
        res = []
        for row in rows:
            u = self._row_to_user(row[:-2])
            u["sub_role"] = row[-2]
            u["sub_banned"] = bool(row[-1])
            res.append(u)
        return res

    def count_chat_messages(self, now: datetime | None = None) -> int:
        stamp = _iso(now or utcnow())
        return int(
            self._conn.execute(
                "SELECT COUNT(*) FROM chat_messages WHERE expires_at IS NULL OR expires_at > ?",
                (stamp,),
            ).fetchone()[0]
        )

    _USER_COLS = (
        "chat_id, label, role, enabled, added_at, lang, nickname, "
        "in_chat, banned, chat_banned, chat_history_limit, chat_auto_history, "
        "chat_ttl_seconds, public_muted, active_subchat_id"
    )

    def get_telegram_user(self, chat_id: str) -> dict | None:
        row = self._conn.execute(
            f"SELECT {self._USER_COLS} FROM telegram_users WHERE chat_id=?",
            (str(chat_id).strip(),),
        ).fetchone()
        return self._row_to_user(row) if row is not None else None

    def list_telegram_users(self, enabled_only: bool = False) -> list[dict]:
        sql = f"SELECT {self._USER_COLS} FROM telegram_users"
        if enabled_only:
            sql += " WHERE enabled=1 AND banned=0"
        sql += " ORDER BY CASE WHEN role='admin' THEN 0 ELSE 1 END, added_at ASC"
        return [self._row_to_user(row) for row in self._conn.execute(sql)]

    def list_chat_users(
        self,
        include_muted: bool = True,
        subchat_id: int | None = None,
        only_main: bool = False,
    ) -> list[dict]:
        clauses = ["in_chat=1", "banned=0", "chat_banned=0"]
        params: list = []
        if not include_muted:
            clauses.append("public_muted=0")
        if subchat_id is not None:
            clauses.append("active_subchat_id=?")
            params.append(int(subchat_id))
        elif only_main:
            clauses.append("active_subchat_id IS NULL")
        sql = f"SELECT {self._USER_COLS} FROM telegram_users WHERE " + " AND ".join(clauses)
        return [self._row_to_user(row) for row in self._conn.execute(sql, tuple(params))]

    def set_active_subchat(self, chat_id: str, subchat_id: int | None) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE telegram_users SET active_subchat_id=? WHERE chat_id=?",
                (int(subchat_id) if subchat_id is not None else None, str(chat_id).strip()),
            )

    def set_public_muted(self, chat_id: str, muted: bool) -> None:
        with self._conn:
            self._conn.execute("UPDATE telegram_users SET public_muted=? WHERE chat_id=?", (1 if muted else 0, str(chat_id).strip()))

    def find_user_by_nickname(self, nickname: str) -> dict | None:
        row = self._conn.execute(
            f"SELECT {self._USER_COLS} FROM telegram_users WHERE LOWER_U(nickname)=? AND banned=0 LIMIT 1",
            (nickname.strip().lower(),),
        ).fetchone()
        return self._row_to_user(row) if row else None

    def list_dm_peers(self, exclude_chat_id: str) -> list[dict]:
        rows = self._conn.execute(
            f"SELECT {self._USER_COLS} FROM telegram_users "
            "WHERE chat_id != ? AND banned=0 AND nickname IS NOT NULL AND nickname != '' "
            "ORDER BY LOWER_U(nickname) ASC",
            (str(exclude_chat_id).strip(),),
        ).fetchall()
        return [self._row_to_user(row) for row in rows]

    def block_dm(self, blocker_id: str, blocked_id: str, now: datetime | None = None) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO dm_blocks(blocker_id, blocked_id, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                (str(blocker_id).strip(), str(blocked_id).strip(), _iso(now or utcnow())),
            )

    def unblock_dm(self, blocker_id: str, blocked_id: str) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM dm_blocks WHERE blocker_id=? AND blocked_id=?",
                (str(blocker_id).strip(), str(blocked_id).strip()),
            )
            return cur.rowcount > 0

    def is_dm_blocked(self, blocker_id: str, blocked_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM dm_blocks WHERE blocker_id=? AND blocked_id=?",
            (str(blocker_id).strip(), str(blocked_id).strip()),
        ).fetchone()
        return row is not None

    def save_dm_message(
        self,
        sender_id: str,
        recipient_id: str,
        sender_nick: str,
        msg_type: str,
        text: str | None = None,
        file_id: str | None = None,
        now: datetime | None = None,
        ttl_seconds: int = 0,
    ) -> int:
        ts = now or utcnow()
        exp = _iso(ts + timedelta(seconds=int(ttl_seconds))) if ttl_seconds and int(ttl_seconds) > 0 else None
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO dm_messages(sender_id, recipient_id, sender_nick, msg_type, text, file_id, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (str(sender_id).strip(), str(recipient_id).strip(), sender_nick, msg_type, text, file_id, _iso(ts), exp),
            )
            return int(cur.lastrowid or 0)

    def get_dm_history_page(
        self,
        user_a: str,
        user_b: str,
        page: int = 1,
        page_size: int = 10,
        now: datetime | None = None,
    ) -> tuple[list[dict], int, int]:
        size = max(1, int(page_size))
        stamp = _iso(now or utcnow())
        a, b = str(user_a).strip(), str(user_b).strip()
        where = "WHERE ((sender_id=? AND recipient_id=?) OR (sender_id=? AND recipient_id=?)) AND (expires_at IS NULL OR expires_at > ?)"
        params = (a, b, b, a, stamp)
        total = int(self._conn.execute(f"SELECT COUNT(*) FROM dm_messages {where}", params).fetchone()[0])
        total_pages = max(1, (total + size - 1) // size)
        cur_page = max(1, min(int(page), total_pages))
        offset = (cur_page - 1) * size
        rows = self._conn.execute(
            f"SELECT id, sender_id, recipient_id, sender_nick, msg_type, text, file_id, created_at, expires_at FROM dm_messages {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            (*params, size, offset),
        ).fetchall()
        keys = ("id", "sender_id", "recipient_id", "sender_nick", "msg_type", "text", "file_id", "created_at", "expires_at")
        return [dict(zip(keys, r)) for r in reversed(rows)], total, total_pages

    def get_dm_message(self, msg_id: int, now: datetime | None = None) -> dict | None:
        stamp = _iso(now or utcnow())
        row = self._conn.execute(
            "SELECT id, sender_id, recipient_id, sender_nick, msg_type, text, file_id, created_at, expires_at FROM dm_messages WHERE id=? AND (expires_at IS NULL OR expires_at > ?)",
            (int(msg_id), stamp),
        ).fetchone()
        if row is None:
            return None
        keys = ("id", "sender_id", "recipient_id", "sender_nick", "msg_type", "text", "file_id", "created_at", "expires_at")
        return dict(zip(keys, row))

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
