"""End to end: real HTTP layer (mocked transport) -> parser -> filters -> SQLite -> new_listings.txt.

The pages are the sanitized fixture of a real saved Kufar search page, with new ads injected
the way they appear on Kufar: at the top of the newest-first list.
"""
import random
from datetime import datetime, timedelta, timezone

import httpx

from core.database import Database
from core.monitor import EXIT_OK, Monitor
from helpers import RULES_YAML, fixture_ads, fixture_html, page_with, raw_ad
from output.text_file import TextFileExporter
from sources.kufar import KufarSource

START = 5000.0
T0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.t = START

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds

    def now(self):
        return T0 + timedelta(seconds=self.t - START)


def test_new_ads_travel_from_the_site_to_the_text_file(tmp_path):
    (tmp_path / "rules.yaml").write_text(RULES_YAML, encoding="utf-8")
    clock = Clock()
    requests = []
    holder = {}

    fresh = [
        raw_ad(2000000001, "iPhone 13 128gb как новый", "89000", "2026-11-28T11:58:00Z", "Минск", "Ленинский",
               ad_parameters=[
                   {"p": "region", "pl": "Регион", "vl": "Минск"},
                   {"p": "area", "pl": "Город / Район", "vl": "Ленинский"},
                   {"p": "condition", "pl": "Состояние", "vl": "Б/у"},
                   {"p": "phones_model", "pl": "Модель", "vl": "iPhone 13"},
                   {"p": "phablet_phones_memory", "pl": "Память", "vl": "128 ГБ"},
               ]),
        raw_ad(2000000002, "Чехол на iPhone 13", "1500", "2026-11-28T11:57:00Z", "Минск", "Центральный"),
        raw_ad(2000000003, "iPhone 13 Pro Max 1TB", "399900", "2026-11-28T11:56:00Z", "Гомель", "Гомель"),  # 3999 BYN: too dear
        raw_ad(2000000004, "iPhone13 без цены", "0", "2026-11-28T11:55:00Z", "Брестская область", "Брест"),
    ]
    old_html = fixture_html()
    new_html = page_with(fresh + fixture_ads())

    def handler(request):
        requests.append(request)
        n = len(requests)
        if n == 3:
            holder["monitor"].request_stop()        # stop after this answer has been processed
        html = new_html if n >= 3 else old_html
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})

    monitor = Monitor(
        tmp_path,
        rules_path=tmp_path / "rules.yaml",
        source=KufarSource(transport=httpx.MockTransport(handler)),
        exporter=TextFileExporter(tmp_path, sleep=clock.sleep, now=clock.now),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=clock.now,
        rng=random.Random(3),
        out=lambda _line: None,
    )
    holder["monitor"] = monitor
    assert monitor.run() == EXIT_OK

    # three polls of exactly the user's link, nothing else was requested
    assert len(requests) == 3
    assert {str(r.url) for r in requests} == {"https://www.kufar.by/l?query=iphone13"}
    assert all("JCufar" in r.headers["user-agent"] for r in requests)

    db = Database(tmp_path / "data" / "jcufar.db")
    try:
        reported = db.get_new_ads()
        assert [row["ad_id"] for row in reported] == [2000000001, 2000000004]   # same scan: newest publication first
        assert db.count_seen("iphone13") == len(fixture_ads()) + 4
    finally:
        db.close()

    text = (tmp_path / "new_listings.txt").read_text(encoding="utf-8-sig")
    assert "iPhone 13 128gb как новый" in text
    assert "https://www.kufar.by/item/2000000001" in text
    assert "890 BYN" in text and "Минск, Ленинский" in text
    assert "Б/у · iPhone 13 · 128 ГБ" in text
    assert "iPhone13 без цены" in text and "не указана (договорная)" in text
    assert text.index("iPhone 13 128gb как новый") < text.index("iPhone13 без цены")   # newest first
    assert "Чехол на iPhone 13" not in text                 # excluded word
    assert "Pro Max 1TB" not in text                        # above max_price_byn
    # the 26 ads of the baseline page are not "new"
    assert text.count("Ссылка:") == 2
    assert "TEST SELLER" not in text                        # seller fields never reach the output
