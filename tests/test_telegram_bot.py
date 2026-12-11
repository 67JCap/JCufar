"""Tests for open-entry multi-user Telegram bot, EN/Taraskievica Settings UI, rules, and bans."""
import json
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

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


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
    assert mon.run(once=True) == 0
    clock["now"] = NOW + timedelta(minutes=10)
    assert mon.run(once=True) == 0

    assert [cid for cid, _ in delivered] == ["111"]
    db = Database(tmp_path / "data" / "jcufar.db")
    assert db.outbox_counts("telegram") == {"pending": 0, "sent": 1, "failed": 1}
    db.close()


def test_open_entry_settings_language_and_rules_without_chat(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text('rules:\n  - id: global1\n    name: "Global"\n    query: "iphone 13"\n    region: Minsk\n', encoding="utf-8")
    db = Database(tmp_path / "data" / "jcufar.db")
    db.sync_telegram_users(["111"], ["111"], NOW)  # 111 = admin

    sent: list[tuple[str, dict]] = []
    updates_queue: list[dict] = [
        {"update_id": 1, "message": {"chat": {"id": 999}, "from": {"first_name": "Alex"}, "text": "/menu"}},
        {"update_id": 2, "callback_query": {"id": "c0", "from": {"id": 999}, "message": {"chat": {"id": 999}, "message_id": 1}, "data": "settings"}},
        {"update_id": 3, "callback_query": {"id": "c1", "from": {"id": 999}, "message": {"chat": {"id": 999}, "message_id": 1}, "data": "lang"}},
        {"update_id": 4, "message": {"chat": {"id": 999}, "text": "/addrule PS5 | Менск | 1500"}},
        {"update_id": 5, "callback_query": {"id": "c2", "from": {"id": 999}, "message": {"chat": {"id": 999}, "message_id": 2}, "data": "del_rule:ps5"}},
        {"update_id": 6, "message": {"chat": {"id": 999}, "text": "/delrule global1"}},
        {"update_id": 7, "message": {"chat": {"id": 999}, "text": "/chat"}},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content.decode("utf-8"))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"id": 999, "is_bot": True, "username": "JCufarBot"}})
        if method == "getUpdates":
            batch = list(updates_queue)
            updates_queue.clear()
            return httpx.Response(200, json={"ok": True, "result": batch})
        if method in ("sendMessage", "editMessageText"):
            sent.append((str(body["chat_id"]), body))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    cfg = TelegramConfig(bot_token="123:SECRET", chat_ids=("111",), admin_ids=("111",))
    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(handler))
    bot = TelegramBotHandler(notifier, db, rules_path)
    assert bot.poll_once() == 7

    # Main menu has Rules, Status, Settings — NO chat button
    menu_btns = [btn["callback_data"] for row in sent[0][1]["reply_markup"]["inline_keyboard"] for btn in row]
    assert set(menu_btns) == {"rules", "status", "settings"}

    # Settings has language button and switched to be-tarask
    settings_btns = [btn["callback_data"] for row in sent[1][1]["reply_markup"]["inline_keyboard"] for btn in row]
    assert "lang" in settings_btns
    u999 = db.get_telegram_user("999")
    assert u999 is not None and u999["role"] == "user" and u999["lang"] == "be-tarask"
    assert "Налады" in sent[2][1]["text"]

    # ps5 was added and deleted; global1 remains untouched
    rules, _ = load_rules(rules_path)
    assert [r.id for r in rules] == ["global1"]

    # /chat is completely removed -> unknown command
    assert "Невядомая каманда" in sent[-1][1]["text"]
    db.close()


def test_admin_ban_bot(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text('rules:\n  - id: r1\n    query: "iphone 13"\n', encoding="utf-8")
    db = Database(tmp_path / "data" / "jcufar.db")
    db.sync_telegram_users(["111", "222"], ["111"], NOW)

    sent: list[tuple[str, str]] = []
    updates_queue: list[dict] = [
        {"update_id": 1, "message": {"chat": {"id": 222}, "text": "/rules"}},
        {"update_id": 2, "message": {"chat": {"id": 111}, "text": "/ban 222"}},
        {"update_id": 3, "message": {"chat": {"id": 222}, "text": "/menu"}},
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

    cfg = TelegramConfig(bot_token="123:SECRET", chat_ids=("111", "222"), admin_ids=("111",))
    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(handler))
    bot = TelegramBotHandler(notifier, db, rules_path)
    assert bot.poll_once() == 3

    assert any(cid == "222" and "Rules" in txt for cid, txt in sent)
    assert any(cid == "222" and "Access denied" in txt for cid, txt in sent)
    assert db.list_telegram_users(enabled_only=True) == [db.get_telegram_user("111")]
    db.close()


def test_monitor_stays_running_with_empty_rules_when_telegram_bot_enabled(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text("rules: []\n", encoding="utf-8")

    api_calls: list[str] = []
    updates_queue: list[dict] = [
        {"update_id": 1, "message": {"chat": {"id": 111}, "text": "/addrule Laptop | Minsk | 1000"}},
        {"update_id": 2, "message": {"chat": {"id": 111}, "text": "/stop"}},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        api_calls.append(method)
        if method == "getUpdates":
            batch = list(updates_queue)
            updates_queue.clear()
            return httpx.Response(200, json={"ok": True, "result": batch})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    cfg = TelegramConfig(bot_token="123:SECRET", chat_ids=("111",), admin_ids=("111",))
    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(handler))
    mon = Monitor(
        tmp_path,
        rules_path=rules_path,
        source=_StubSource([[]]),
        telegram=notifier,
        sleep=lambda _s: None,
        monotonic=lambda: 0.0,
        now=lambda: NOW,
    )
    assert mon.run(once=False) == 0
    rules, _ = load_rules(rules_path)
    assert [r.id for r in rules] == ["laptop"]


def test_rule_settings_exclude_words(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(
        'rules:\n  - id: global1\n    name: "Global"\n    query: "iphone 13"\n    region: Minsk\n',
        encoding="utf-8",
    )
    db = Database(tmp_path / "data" / "jcufar.db")
    db.sync_telegram_users(["111"], ["111"], NOW)

    sent: list[tuple[str, dict]] = []
    updates_queue: list[dict] = [
        {"update_id": 1, "message": {"chat": {"id": 999}, "text": "/addrule iPhone 15 | Minsk | 2500"}},
        {"update_id": 2, "message": {"chat": {"id": 999}, "text": "/rules"}},
        {"update_id": 3, "callback_query": {"id": "c1", "from": {"id": 999}, "message": {"chat": {"id": 999}, "message_id": 2}, "data": "rule_cfg:iphone-15"}},
        {"update_id": 4, "callback_query": {"id": "c2", "from": {"id": 999}, "message": {"chat": {"id": 999}, "message_id": 2}, "data": "rule_exc_add:iphone-15"}},
        {"update_id": 5, "message": {"chat": {"id": 999}, "text": "чехол, стекло"}},
        {"update_id": 6, "callback_query": {"id": "c3", "from": {"id": 999}, "message": {"chat": {"id": 999}, "message_id": 3}, "data": "rule_exc_add:iphone-15"}},
        {"update_id": 7, "message": {"chat": {"id": 999}, "text": "Чехол, бу"}},
        {"update_id": 8, "callback_query": {"id": "c4", "from": {"id": 999}, "message": {"chat": {"id": 999}, "message_id": 4}, "data": "rule_exc_clear:global1"}},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content.decode("utf-8"))
        if method == "getUpdates":
            batch = list(updates_queue)
            updates_queue.clear()
            return httpx.Response(200, json={"ok": True, "result": batch})
        if method in ("sendMessage", "editMessageText"):
            sent.append((str(body["chat_id"]), body))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(sent)}})

    cfg = TelegramConfig(bot_token="123:SECRET", chat_ids=("111",), admin_ids=("111",))
    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(handler))
    bot = TelegramBotHandler(notifier, db, rules_path)
    assert bot.poll_once() == 8

    # /rules shows ⚙️ button for user's own rule
    rules_msg = sent[1][1]
    rules_btns = [btn["callback_data"] for row in rules_msg["reply_markup"]["inline_keyboard"] for btn in row]
    assert "rule_cfg:iphone-15" in rules_btns

    # Exclude words were merged and deduplicated case-insensitively
    rules, problems = load_rules(rules_path)
    assert not [p for p in problems if p.level == "error"]
    iphone_rule = next(r for r in rules if r.id == "iphone-15")
    assert iphone_rule.exclude_words == ("чехол", "стекло", "бу")

    # Non-owner cannot clear global1 exclude words
    assert "Not allowed" in sent[-1][1]["text"]

    # Now clear own rule exclude words
    updates_queue.append(
        {"update_id": 9, "callback_query": {"id": "c5", "from": {"id": 999}, "message": {"chat": {"id": 999}, "message_id": 4}, "data": "rule_exc_clear:iphone-15"}}
    )
    assert bot.poll_once() == 1
    rules, _ = load_rules(rules_path)
    iphone_rule = next(r for r in rules if r.id == "iphone-15")
    assert iphone_rule.exclude_words == ()
    db.close()
