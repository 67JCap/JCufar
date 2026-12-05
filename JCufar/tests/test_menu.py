"""Tests for interactive settings menu (core/menu.py) and failed notification retry."""
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from core.database import Database
from core.menu import run_settings_menu
from core.rules import load_rules
from output.telegram import TelegramConfig, TelegramNotifier, TelegramPermanentError


def test_menu_configure_telegram_and_add_multi_region_rule(tmp_path: Path, monkeypatch):
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_CHAT_IDS", "TELEGRAM_ENABLED", "TELEGRAM_DEDUP_GLOBAL"):
        monkeypatch.delenv(key, raising=False)
    rules_path = tmp_path / "rules.yaml"

    answers = iter(
        [
            "1",                 # configure Telegram
            "123456:TESTTOKEN",  # bot token
            "998877",            # chat_id
            "д",                 # dedup global
            "н",                 # don't send test right now
            "3",                 # add rule
            "iPhone 13",         # query
            "1,2",               # Minsk, Vitebsk
            "iPhone 13",         # name
            "900",               # max price
            "",                  # min price
            "",                  # require words
            "чехол*, стекл*",    # exclude words
            "10",                # interval
            "0",                 # exit
        ]
    )
    out_lines: list[str] = []
    rc = run_settings_menu(
        tmp_path,
        rules_path,
        input_fn=lambda _p: next(answers, "0"),
        out_fn=out_lines.append,
    )
    assert rc == 0

    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "TELEGRAM_BOT_TOKEN=123456:TESTTOKEN" in env_text
    assert "TELEGRAM_CHAT_ID=998877" in env_text

    # Token must never be printed in plain text in menu output
    joined_out = "\n".join(out_lines)
    assert "123456:TESTTOKEN" not in joined_out

    rules, problems = load_rules(rules_path)
    assert not problems
    assert len(rules) == 2
    assert [r.region for r in rules] == ["Минск", "Витебск"]
    assert rules[0].search_url == "https://www.kufar.by/l/r~minsk?query=iPhone+13"
    assert rules[1].search_url == "https://www.kufar.by/l/r~vitebsk?query=iPhone+13"


def test_chat_not_found_gives_clear_start_hint_and_can_be_retried(tmp_path: Path):
    cfg = TelegramConfig(bot_token="123:SECRET", chat_id="555", enabled=True)

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"ok": False, "description": "Bad Request: chat not found"})

    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(handler))
    try:
        notifier.send_text("test")
        assert False, "expected TelegramPermanentError"
    except TelegramPermanentError as exc:
        assert "/start" in str(exc)
        assert "TELEGRAM_CHAT_ID" in str(exc)

    db = Database(tmp_path / "data" / "jcufar.db")
    now = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)
    db.enqueue_notification("telegram", "1", 1, "r1", "iPhone", "Минск", json.dumps({"title": "iPhone"}), now)
    pending = db.get_pending_notifications("telegram", now)
    db.mark_notification_retry(pending[0]["id"], "Bad Request: chat not found", permanent=True)
    assert db.outbox_counts("telegram") == {"pending": 0, "sent": 0, "failed": 1}

    assert db.retry_failed_notifications("telegram") == 1
    assert db.outbox_counts("telegram") == {"pending": 1, "sent": 0, "failed": 0}
    db.close()
