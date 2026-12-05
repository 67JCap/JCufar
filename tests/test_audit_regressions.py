"""Additional audit & regression tests: full parsing, pagination, multilingual matching, caching, DB migration."""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx

from core.database import Database
from core.filters import matches_rule
from core.monitor import Monitor
from core.rules import has_errors, load_rules
from helpers import make_listing, make_rule
from sources.kufar import KufarSource, parse_ad, parse_description, parse_next_page_token


def test_parse_ad_extracts_full_fields_without_confusing_location_and_category():
    raw = {
        "ad_id": 990011,
        "subject": "RTX 3060 12GB",
        "price_byn": "65000",
        "type": "sell",
        "category": "16030",
        "company_ad": False,
        "ad_link": "/item/990011?rank=1",
        "list_time": "2026-12-05T08:00:00Z",
        "images": [{"path": "adim1/abc.jpg"}],
        "ad_parameters": [
            {"p": "category", "pl": "Подкатегория", "vl": "Видеокарты"},
            {"p": "region", "pl": "Регион", "vl": "Витебская область"},
            {"p": "area", "pl": "Город / Район", "vl": "Витебск"},
            {"p": "condition", "pl": "Состояние", "vl": "Б/у"},
            {"p": "chipset", "pl": "Чипсет", "vl": "RTX 3060"},
        ],
    }
    item = parse_ad(raw)
    assert item is not None
    assert item.location == "Витебск"
    assert item.region == "Витебская область, Витебск"
    assert item.subcategory == "Видеокарты"
    assert item.category == "16030"
    assert item.section == "sell"
    assert item.seller_type == "частное лицо"
    assert ("Чипсет", "RTX 3060") in item.attributes
    assert item.images == ("https://rms.kufar.by/v1/gallery/adim1/abc.jpg",)
    assert item.url == "https://www.kufar.by/item/990011"


def test_parse_description_supports_ld_json_dom_entities_and_line_breaks():
    ld_html = (
        '<html><head><script type="application/ld+json">'
        '{"@type":"Product","description":"Первая строка &amp; тест<br>Вторая строка"}'
        "</script></head><body></body></html>"
    )
    assert parse_description(ld_html) == "Первая строка & тест\nВторая строка"

    dom_html = (
        '<html><body><div itemprop="description">'
        "<p>Хорошее состояние &quot;как новый&quot;</p><p>Торг уместен</p>"
        "</div></body></html>"
    )
    assert parse_description(dom_html) == 'Хорошее состояние "как новый"\nТорг уместен'


def test_pagination_fetches_multiple_pages_when_configured():
    page1 = json.dumps(
        {
            "props": {
                "initialState": {
                    "listing": {
                        "total": 2,
                        "pagination": [{"label": "next", "num": 2, "token": "tok2"}],
                        "ads": [{"ad_id": 1, "subject": "iPhone 13 page 1", "price_byn": "50000"}],
                    }
                }
            }
        }
    )
    page2 = json.dumps(
        {
            "props": {
                "initialState": {
                    "listing": {
                        "total": 2,
                        "pagination": [{"label": "next", "num": 3, "token": None}],
                        "ads": [{"ad_id": 2, "subject": "iPhone 13 page 2", "price_byn": "52000"}],
                    }
                }
            }
        }
    )
    html1 = f'<script id="__NEXT_DATA__" type="application/json">{page1}</script>'
    html2 = f'<script id="__NEXT_DATA__" type="application/json">{page2}</script>'
    assert parse_next_page_token(html1) == "tok2"

    seen_urls = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        return httpx.Response(200, text=html2 if "cursor=tok2" in str(req.url) else html1)

    src = KufarSource(transport=httpx.MockTransport(handler), sleep=lambda _s: None, page_pause=0.0)
    rule = make_rule(search_url="https://www.kufar.by/l/r~minsk?query=iphone13", max_pages=2)
    items = src.fetch(rule)
    assert [i.ad_id for i in items] == [1, 2]
    assert len(seen_urls) == 2
    assert "cursor=tok2" in seen_urls[1]


def test_multilingual_matching_belarusian_russian_english_and_or_regex():
    # Cross-script & punctuation variations
    rule_iphone = make_rule(require_words=("iphone 13",))
    for title in ("iPhone 13 128GB", "iphone13", "IPHONE-13", "Продам айфон 13"):
        assert matches_rule(make_listing(title=title), rule_iphone), title

    rule_rtx = make_rule(require_words=("rtx 3060",))
    for title in ("RTX 3060 12GB", "RTX3060", "Видеокарта rtx-3060"):
        assert matches_rule(make_listing(title=title), rule_rtx), title

    # Belarusian apostrophe & ў/і
    rule_by = make_rule(require_words=("камп'ютар",), any_words=("мінск", "віцебск"))
    assert matches_rule(make_listing(title="Магутны камп'ютар у Мінску",), rule_by) is False  # мінску != мінск without *
    rule_by_prefix = make_rule(require_words=("камп'ютар",), any_words=("мінск*", "віцебск*"))
    assert matches_rule(make_listing(title="Магутны кампютар у Мінску"), rule_by_prefix)

    # Regex filter + match_in_description
    rule_rx = make_rule(require_regex=(r"\b(128|256)\s*(gb|гб)\b",), match_in_description=True)
    assert matches_rule(make_listing(title="iPhone 13", description="Память 256 ГБ"), rule_rx)
    assert not matches_rule(make_listing(title="iPhone 13", description="Память 64 ГБ"), rule_rx)


def test_overbroad_regex_rejected_in_rules_yaml(tmp_path: Path):
    p = tmp_path / "rules.yaml"
    p.write_text('rules:\n  - id: bad\n    query: iphone\n    require_regex: [".*"]\n', encoding="utf-8")
    rules, problems = load_rules(p)
    assert rules == []
    assert has_errors(problems)


def test_description_cache_avoids_duplicate_item_requests(tmp_path: Path):
    rules_path = tmp_path / "rules.yaml"
    rules_path.write_text(
        """
rules:
  - id: r1
    query: "iphone 13"
    region: Minsk
  - id: r2
    query: "iphone 13"
    region: Vitebsk
""",
        encoding="utf-8",
    )

    class _CachingSource:
        def __init__(self):
            self.calls = 0
            self.desc_calls = 0

        def fetch(self, rule):
            self.calls += 1
            if self.calls <= 2:
                return [make_listing(1, "old")]
            return [make_listing(1, "old"), make_listing(99, "iPhone 13 new")]

        def fetch_description(self, url):
            self.desc_calls += 1
            return "Cached full description"

    src = _CachingSource()
    mon = Monitor(tmp_path, rules_path=rules_path, source=src, sleep=lambda _s: None, monotonic=lambda: 0.0)
    assert mon.run(once=True) == 0  # baseline
    assert mon.run(once=True) == 0  # both rules see ad 99, but fetch_description called only ONCE!
    assert src.desc_calls == 1


def test_v2_to_v3_database_migration_preserves_existing_data(tmp_path: Path):
    db_path = tmp_path / "data" / "jcufar.db"
    db_path.parent.mkdir(parents=True)
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        conn.execute("INSERT INTO schema_version(version) VALUES (2)")
        conn.execute(
            "CREATE TABLE rule_state (rule_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, baseline_at TEXT NOT NULL, last_ok_at TEXT, last_error_at TEXT, last_error TEXT)"
        )
        conn.execute(
            "CREATE TABLE seen_ads (rule_id TEXT NOT NULL, ad_id INTEGER NOT NULL, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, PRIMARY KEY (rule_id, ad_id)) WITHOUT ROWID"
        )
        conn.execute(
            "CREATE TABLE new_ads (id INTEGER PRIMARY KEY AUTOINCREMENT, ad_id INTEGER NOT NULL, rule_id TEXT NOT NULL, found_at TEXT NOT NULL, title TEXT NOT NULL, price_minor INTEGER, currency TEXT, region TEXT, url TEXT, published_at TEXT, details TEXT, description TEXT, UNIQUE (rule_id, ad_id))"
        )
        conn.execute("INSERT INTO seen_ads VALUES ('r1', 123, '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')")
        conn.execute(
            "INSERT INTO new_ads (ad_id, rule_id, found_at, title) VALUES (123, 'r1', '2026-12-01T00:00:00+00:00', 'Saved v2 ad')"
        )
    conn.close()

    db = Database(db_path)
    assert db.count_seen("r1") == 1
    assert db.count_new_ads() == 1
    assert db.get_new_ads()[0]["title"] == "Saved v2 ad"
    assert db.outbox_counts("telegram") == {"pending": 0, "sent": 0, "failed": 0}
    db.close()
