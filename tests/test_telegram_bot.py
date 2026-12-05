"""Tests for multi-user Telegram delivery and 3-tier access control in output/telegram_bot.py."""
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


def test_three_access_levels_and_hidden_level3_commands(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text('rules:\n  - id: r1\n    name: "iPhone"\n    query: "iphone 13"\n    region: Minsk\n', encoding="utf-8")
    db = Database(tmp_path / "data" / "jcufar.db")
    db.sync_telegram_users(["111"], ["111"], NOW)  # 111 -> Level 3

    sent: list[tuple[str, str]] = []
    updates_queue: list[dict] = [
        # 1. Unauthorized user 999
        {"update_id": 10, "message": {"chat": {"id": 999}, "text": "/rules"}},
        # 2. Level 3 user 111 adds 333 (defaults to Level 2!) and 444 as Level 1
        {"update_id": 11, "message": {"chat": {"id": 111}, "text": "/adduser 333"}},
        {"update_id": 12, "message": {"chat": {"id": 111}, "text": "/adduser 444 1"}},
        # 3. Level 1 user 444: /mute works, /addrule denied, /users hidden
        {"update_id": 13, "message": {"chat": {"id": 444}, "text": "/mute"}},
        {"update_id": 14, "message": {"chat": {"id": 444}, "text": "/addrule x"}},
        {"update_id": 15, "message": {"chat": {"id": 444}, "text": "/users"}},
        # 4. Level 2 user 333: can addrule, setprice, setinterval, setpages, toggle, but /adduser is hidden
        {"update_id": 16, "message": {"chat": {"id": 333}, "text": "/addrule RTX 3060 | Витебск | 700"}},
        {"update_id": 17, "message": {"chat": {"id": 333}, "text": "/setprice r1 850"}},
        {"update_id": 18, "message": {"chat": {"id": 333}, "text": "/setinterval r1 15"}},
        {"update_id": 19, "message": {"chat": {"id": 333}, "text": "/setpages r1 2"}},
        {"update_id": 20, "message": {"chat": {"id": 333}, "text": "/adduser 555"}},
        # 5. Level 3 user 111: /menu hides Level 3 commands, /admin shows hidden panel, /setdedup off works
        {"update_id": 21, "message": {"chat": {"id": 111}, "text": "/menu"}},
        {"update_id": 22, "message": {"chat": {"id": 111}, "text": "/admin"}},
        {"update_id": 23, "message": {"chat": {"id": 111}, "text": "/setdedup off"}},
        {"update_id": 24, "message": {"chat": {"id": 111}, "text": "/setrole 444 2"}},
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

    assert bot.poll_once() == 15
    assert db.get_bot_state("tg_update_offset") == "25"

    # Unauthorized user denied
    assert any(cid == "999" and "Доступ ограничен" in txt for cid, txt in sent)

    # Default role is Level 2; 444 started at Level 1 then promoted to Level 2
    assert db.get_telegram_user("333")["level"] == 2
    assert db.get_telegram_user("444")["level"] == 2
    assert db.get_telegram_user("444")["enabled"] is False

    # Level 1 blocked from Level 2 and Level 3 commands (Level 3 treated as unknown)
    assert any(cid == "444" and "уровня 1" in txt for cid, txt in sent)
    assert any(cid == "444" and "Неизвестная команда" in txt for cid, txt in sent)
    assert any(cid == "333" and "Неизвестная команда" in txt for cid, txt in sent)

    # Level 3 /menu does NOT expose hidden Level 3 commands, while /admin does
    menu_msgs = [txt for cid, txt in sent if cid == "111" and "Панель управления" in txt]
    assert menu_msgs and "/adduser" not in menu_msgs[0] and "/admin" not in menu_msgs[0]
    admin_msgs = [txt for cid, txt in sent if cid == "111" and "Скрытая панель (Уровень 3)" in txt]
    assert admin_msgs and "/adduser" in admin_msgs[0]

    # Dedup toggled off
    assert notifier.config.dedup_global is False

    # Level 2 rule modifications took effect
    rules, problems = load_rules(rules_path)
    assert not problems
    by_id = {r.id: r for r in rules}
    assert int(by_id["r1"].max_price_byn) == 850
    assert by_id["r1"].interval_minutes == 15
    assert by_id["r1"].max_pages == 2
    assert "rtx-3060" in by_id
    assert reloads["count"] == 4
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


def test_level3_manage_other_users_rules_view_add_assign_delete_and_routing(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text('rules:\n  - id: r1\n    name: "iPhone"\n    query: "iphone 13"\n    region: Minsk\n', encoding="utf-8")
    db = Database(tmp_path / "data" / "jcufar.db")
    db.sync_telegram_users(["111", "333"], ["111"], NOW)  # 111=lvl3, 333=lvl2

    sent: list[tuple[str, str]] = []
    updates_queue: list[dict] = [
        {"update_id": 1, "message": {"chat": {"id": 111}, "text": "/adduserrule 333 PS5 | Минск | 1500"}},
        {"update_id": 2, "message": {"chat": {"id": 111}, "text": "/userrules 333"}},
        {"update_id": 3, "message": {"chat": {"id": 333}, "text": "/userrules 333"}},  # hidden for lvl 2!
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

    cfg = TelegramConfig(bot_token="123:SECRET", chat_ids=("111", "333"), admin_ids=("111",))
    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(handler))
    bot = TelegramBotHandler(notifier, db, rules_path)
    assert bot.poll_once() == 3

    # Level 3 sees 333's personal rule; Level 2 gets unknown command for /userrules
    assert any(cid == "111" and "ps5" in txt and "Личные/назначенные правила" in txt for cid, txt in sent)
    assert any(cid == "333" and "Неизвестная команда" in txt for cid, txt in sent)

    # Check rules.yaml has owner_chat_id='333' on ps5
    rules, _ = load_rules(rules_path)
    by_id = {r.id: r for r in rules}
    assert by_id["ps5"].owner_chat_id == "333"
    assert db.list_user_rules("333") == ["ps5"]

    # Routing check via Monitor: ps5 only goes to 333, NOT 111
    db.close()
    delivered_to: list[str] = []

    def mon_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        delivered_to.append(str(body["chat_id"]))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(delivered_to)}})

    mon_notifier = TelegramNotifier(
        TelegramConfig(bot_token="123:SECRET", chat_ids=("111", "333"), admin_ids=("111",), bot_control_enabled=False),
        transport=httpx.MockTransport(mon_handler),
    )

    class _RuleSource(Source):
        def __init__(self):
            self.scans = 0
        def fetch(self, rule):
            self.scans += 1
            if self.scans <= 2:
                return [make_listing(1, "old")]
            if rule.id == "ps5":
                return [make_listing(1, "old"), make_listing(50, "PS5 Slim", region="Минск")]
            return [make_listing(1, "old")]

    clock = {"now": NOW}
    mon = Monitor(
        tmp_path,
        rules_path=rules_path,
        source=_RuleSource(),
        telegram=mon_notifier,
        sleep=lambda _s: None,
        monotonic=lambda: 0.0,
        now=lambda: clock["now"],
    )
    assert mon.run(once=True) == 0
    clock["now"] = NOW + timedelta(minutes=10)
    assert mon.run(once=True) == 0
    assert delivered_to == ["333"]

    # Now Level 3 deletes ps5 from 333 -> removed from both user_rules and rules.yaml
    db2 = Database(tmp_path / "data" / "jcufar.db")
    updates_queue.append({"update_id": 4, "message": {"chat": {"id": 111}, "text": "/deluserrule 333 ps5"}})
    bot2 = TelegramBotHandler(notifier, db2, rules_path)
    assert bot2.poll_once() == 1
    assert db2.list_user_rules("333") == []
    rules_after, _ = load_rules(rules_path)
    assert [r.id for r in rules_after] == ["r1"]
    db2.close()
