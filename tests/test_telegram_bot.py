"""Tests for multi-user Telegram delivery and in-bot management (output/telegram_bot.py)."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from core.database import Database
from core.monitor import Monitor
from core.rules import load_rules
from helpers import make_listing
from output.telegram import TelegramConfig, TelegramNotifier
from output.telegram_bot import TelegramBotHandler
from sources.base import Source

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


class _StubSource(Source):
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    def fetch(self, rule):
        idx = min(self.calls, len(self.pages) - 1)
        self.calls += 1
        return list(self.pages[idx])


def test_multi_user_delivery_isolates_failures(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text('rules:\n  - id: r1\n    query: "iphone 13"\n    region: Minsk\n', encoding="utf-8")

    delivered: list[tuple[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        cid = str(body["chat_id"])
        if cid == "222":
            return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})
        delivered.append((cid, body["text"]))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(delivered)}})

    cfg = TelegramConfig(
        bot_token="123:SECRET",
        chat_ids=("111", "222"),
        admin_ids=("111",),
        bot_control_enabled=False,
    )
    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(handler))
    old = make_listing(1, "old")
    new_ad = make_listing(2, "iPhone 13 128GB", region="Минск")
    src = _StubSource([[old], [old, new_ad]])

    clock = {"now": NOW}
    mon = Monitor(
        tmp_path,
        rules_path=rules_path,
        source=src,
        telegram=notifier,
        sleep=lambda _s: None,
        monotonic=lambda: 0.0,
        now=lambda: clock["now"],
    )
    assert mon.run(once=True) == 0  # baseline
    clock["now"] = NOW + timedelta(minutes=10)
    assert mon.run(once=True) == 0  # delivers to 111 even though 222 failed

    assert [cid for cid, _ in delivered] == ["111"]
    db = Database(tmp_path / "data" / "jcufar.db")
    assert db.outbox_counts("telegram") == {"pending": 0, "sent": 1, "failed": 1}
    db.close()


def test_bot_commands_authorization_users_rules_and_wizard(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text('rules:\n  - id: r1\n    name: "iPhone"\n    query: "iphone 13"\n    region: Minsk\n', encoding="utf-8")
    db = Database(tmp_path / "data" / "jcufar.db")
    db.sync_telegram_users(["111"], ["111"], NOW)

    sent: list[tuple[str, str]] = []
    updates_queue: list[dict] = [
        # 1. Unauthorized user 999
        {"update_id": 10, "message": {"chat": {"id": 999}, "text": "/rules"}},
        # 2. Admin 111 adds subscriber 333
        {"update_id": 11, "message": {"chat": {"id": 111}, "text": "/adduser 333"}},
        # 3. Subscriber 333 tries admin command (denied) and /mute (allowed)
        {"update_id": 12, "message": {"chat": {"id": 333}, "text": "/delrule r1"}},
        {"update_id": 13, "message": {"chat": {"id": 333}, "text": "/mute"}},
        # 4. Admin 111 quick-adds a rule
        {"update_id": 14, "message": {"chat": {"id": 111}, "text": "/addrule RTX 3060 | Витебск | 700"}},
        # 5. Admin 111 toggles r1 via callback
        {"update_id": 15, "callback_query": {"id": "cb1", "message": {"chat": {"id": 111}}, "data": "toggle_rule:r1"}},
        # 6. Admin 111 runs wizard
        {"update_id": 16, "callback_query": {"id": "cb2", "message": {"chat": {"id": 111}}, "data": "wizard_start"}},
        {"update_id": 17, "message": {"chat": {"id": 111}, "text": "MacBook Air"}},
        {"update_id": 18, "callback_query": {"id": "cb3", "message": {"chat": {"id": 111}}, "data": "wiz_reg:minsk"}},
        {"update_id": 19, "message": {"chat": {"id": 111}, "text": "1800"}},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content.decode("utf-8"))
        if method == "getUpdates":
            batch = list(updates_queue)
            updates_queue.clear()
            return httpx.Response(200, json={"ok": True, "result": batch})
        if method == "sendMessage":
            sent.append((str(body["chat_id"]), body["text"]))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    cfg = TelegramConfig(bot_token="123:SECRET", chat_ids=("111",), admin_ids=("111",))
    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(handler))
    reloads = {"count": 0}
    bot = TelegramBotHandler(
        notifier,
        db,
        rules_path,
        on_rules_changed=lambda: reloads.__setitem__("count", reloads["count"] + 1),
    )

    assert bot.poll_once() == 10
    assert db.get_bot_state("tg_update_offset") == "20"

    # Unauthorized user got denied
    assert any(cid == "999" and "Доступ ограничен" in txt for cid, txt in sent)
    # Subscriber 333 was added, denied /delrule, and muted
    u333 = db.get_telegram_user("333")
    assert u333 is not None and u333["role"] == "user" and u333["enabled"] is False
    assert any(cid == "333" and "только администратору" in txt for cid, txt in sent)

    # Rules updated: r1 toggled off, RTX 3060 added, MacBook Air added via wizard
    rules, problems = load_rules(rules_path)
    assert not problems
    assert len(rules) == 3
    by_query = {r.name: r for r in rules}
    assert by_query["iPhone"].enabled is False
    assert by_query["RTX 3060"].search_url == "https://www.kufar.by/l/r~vitebsk?query=RTX+3060"
    assert by_query["MacBook Air"].search_url == "https://www.kufar.by/l/r~minsk?query=MacBook+Air"
    assert reloads["count"] == 3
    db.close()


def test_v3_to_v4_migration_preserves_data(tmp_path: Path):
    db_path = tmp_path / "data" / "jcufar.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (3)")
        conn.execute("CREATE TABLE rule_state (rule_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, baseline_at TEXT NOT NULL, last_ok_at TEXT, last_error_at TEXT, last_error TEXT)")
        conn.execute("CREATE TABLE seen_ads (rule_id TEXT NOT NULL, ad_id INTEGER NOT NULL, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, PRIMARY KEY (rule_id, ad_id)) WITHOUT ROWID")
        conn.execute("CREATE TABLE new_ads (id INTEGER PRIMARY KEY AUTOINCREMENT, ad_id INTEGER NOT NULL, rule_id TEXT NOT NULL, found_at TEXT NOT NULL, title TEXT NOT NULL, price_minor INTEGER, currency TEXT, region TEXT, url TEXT, published_at TEXT, details TEXT, description TEXT, location TEXT, monitored_region TEXT, category TEXT, subcategory TEXT, section TEXT, seller_type TEXT, UNIQUE (rule_id, ad_id))")
        conn.execute("CREATE TABLE description_cache (ad_id INTEGER PRIMARY KEY, description TEXT NOT NULL, fetched_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE notification_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, dedup_key TEXT NOT NULL, ad_id INTEGER NOT NULL, rule_id TEXT NOT NULL, rule_name TEXT NOT NULL, monitored_region TEXT, payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, next_retry_at TEXT, last_error TEXT, created_at TEXT NOT NULL, sent_at TEXT, UNIQUE (channel, dedup_key))")
        conn.execute("INSERT INTO notification_outbox (channel, dedup_key, ad_id, rule_id, rule_name, payload_json, created_at) VALUES ('telegram', '42', 42, 'r1', 'iPhone', '{}', '2026-12-05T00:00:00+00:00')")
    conn.close()

    db = Database(db_path)
    pending = db.get_pending_notifications("telegram", NOW)
    assert len(pending) == 1
    assert pending[0]["chat_id"] == ""
    assert db.list_telegram_users() == []
    db.close()
