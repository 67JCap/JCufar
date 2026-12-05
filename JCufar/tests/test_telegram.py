"""Private Telegram bot delivery, formatting, security, and outbox persistence tests."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from core.database import Database
from core.env import redact_secrets
from core.monitor import Monitor
from helpers import make_listing, make_rule
from output.telegram import (
    TelegramConfig,
    TelegramNotifier,
    TelegramPermanentError,
    TelegramRateLimitError,
    TelegramRetryableError,
    format_telegram_message,
)
from sources.base import Source

NOW = datetime(2026, 12, 5, 8, 18, tzinfo=timezone.utc)


def test_format_telegram_message_escapes_html_and_preserves_cyrillic_and_newlines():
    msg = format_telegram_message(
        {
            "title": "NVIDIA GeForce RTX 3060 <12GB> & Box",
            "price_minor": 45000,
            "location": "Минск, Фрунзенский",
            "monitored_region": "Минск",
            "subcategory": "Видеокарты",
            "rule_name": "RTX 3060",
            "description": "Состояние отличное\nНе майнилась & без ремонта",
            "published_at": "2026-12-05T08:15:00+00:00",
            "found_at": "2026-12-05T08:18:00+00:00",
            "url": "https://www.kufar.by/item/123456",
        }
    )
    assert "<b>NEW KUFAR LISTING</b>" in msg
    assert "RTX 3060 &lt;12GB&gt; &amp; Box" in msg
    assert "450 BYN" in msg
    assert "<b>Region:</b> Минск" in msg
    assert "<b>Category:</b> Видеокарты" in msg
    assert "Состояние отличное\nНе майнилась &amp; без ремонта" in msg
    assert "https://www.kufar.by/item/123456" in msg


def test_format_telegram_message_truncates_long_description_within_4096():
    msg = format_telegram_message(
        {
            "title": "RTX 3060",
            "price_minor": 45000,
            "location": "Минск",
            "rule_name": "RTX 3060",
            "description": "А" * 6000,
            "url": "https://www.kufar.by/item/1",
        }
    )
    assert len(msg) <= 4096
    assert msg.endswith("https://www.kufar.by/item/1</a>")


def test_telegram_config_validation_and_secret_redaction():
    bad = TelegramConfig(bot_token="invalid_token", chat_id="abc", enabled=True)
    problems = bad.validate()
    assert len(problems) == 2

    masked = redact_secrets("Request failed: https://api.telegram.org/bot123456:SECRET_ABC/sendMessage", ("123456:SECRET_ABC",))
    assert "SECRET_ABC" not in masked
    assert "<REDACTED>" in masked


def test_telegram_notifier_handles_429_401_500_and_success():
    cfg = TelegramConfig(bot_token="123456:SECRET_TOKEN", chat_id="99887766", enabled=True)

    # 200 OK
    sent_bodies = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    TelegramNotifier(cfg, transport=httpx.MockTransport(ok_handler)).send_listing(
        {"title": "iPhone 13", "url": "https://www.kufar.by/item/1"}
    )
    assert sent_bodies[0]["chat_id"] == "99887766"

    # 429 rate limit
    def rl_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 17}})

    try:
        TelegramNotifier(cfg, transport=httpx.MockTransport(rl_handler)).send_text("hi")
        assert False, "expected TelegramRateLimitError"
    except TelegramRateLimitError as exc:
        assert exc.retry_after == 17

    # 401 invalid token (must not leak token)
    def auth_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

    try:
        TelegramNotifier(cfg, transport=httpx.MockTransport(auth_handler)).send_text("hi")
        assert False, "expected TelegramPermanentError"
    except TelegramPermanentError as exc:
        assert "SECRET_TOKEN" not in str(exc)

    # 502 temporary outage
    def outage_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"ok": False, "description": "Bad Gateway"})

    try:
        TelegramNotifier(cfg, transport=httpx.MockTransport(outage_handler)).send_text("hi")
        assert False, "expected TelegramRetryableError"
    except TelegramRetryableError:
        pass


class _StubSource(Source):
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    def fetch(self, rule):
        idx = min(self.calls, len(self.pages) - 1)
        self.calls += 1
        return list(self.pages[idx])


def test_outbox_survives_telegram_outage_and_dedups_across_rules(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(
        """
rules:
  - id: r1
    name: "iPhone Minsk"
    query: "iphone 13"
    region: Minsk
  - id: r2
    name: "iPhone All"
    query: "iphone 13"
""",
        encoding="utf-8",
    )

    fail_mode = {"down": True}
    delivered = []

    def tg_handler(request: httpx.Request) -> httpx.Response:
        if fail_mode["down"]:
            return httpx.Response(503, json={"ok": False, "description": "Service Unavailable"})
        delivered.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(delivered)}})

    cfg = TelegramConfig(bot_token="123:ABCSECRET", chat_id="555111", enabled=True, dedup_global=True)
    notifier = TelegramNotifier(cfg, transport=httpx.MockTransport(tg_handler))

    old = make_listing(100, "iPhone 13 old")
    new_ad = make_listing(200, "iPhone 13 new", region="Минск")
    source = _StubSource([[old], [old], [old, new_ad], [old, new_ad]])

    clock = {"now": NOW}
    mon = Monitor(
        tmp_path,
        rules_path=rules_path,
        source=source,
        telegram=notifier,
        sleep=lambda _s: None,
        monotonic=lambda: 0.0,
        now=lambda: clock["now"],
    )

    # First run: baseline only
    assert mon.run(once=True) == 0
    assert len(delivered) == 0

    # Second run: new_ad discovered by BOTH rules while Telegram is DOWN
    clock["now"] = NOW + timedelta(minutes=10)
    assert mon.run(once=True) == 0
    assert len(delivered) == 0

    db = Database(tmp_path / "data" / "jcufar.db")
    counts = db.outbox_counts("telegram")
    assert counts["pending"] == 1  # globally deduplicated across r1 and r2!
    assert counts["sent"] == 0
    db.close()

    # Telegram recovers -> next run flushes the pending outbox item!
    fail_mode["down"] = False
    clock["now"] = NOW + timedelta(minutes=20)
    source.pages.append([old, new_ad])
    source.pages.append([old, new_ad])
    assert mon.run(once=True) == 0
    assert len(delivered) == 1
    assert "iPhone 13 new" in delivered[0]["text"]

    db = Database(tmp_path / "data" / "jcufar.db")
    counts = db.outbox_counts("telegram")
    assert counts == {"pending": 0, "sent": 1, "failed": 0}
    db.close()
