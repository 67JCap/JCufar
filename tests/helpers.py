"""Shared helpers for the tests (no network, no real Kufar data besides the sanitized fixture)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from core.models import Listing, Rule

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH_URL = "https://www.kufar.by/l?query=iphone13"


def fixture_html(name: str = "search_iphone13.html") -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_ads() -> list[dict]:
    """Raw ad dicts of the sanitized fixture page."""
    import re

    html = fixture_html()
    match = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    return json.loads(match.group(1))["props"]["initialState"]["listing"]["ads"]


def page_with(ads: list[dict], total: int | None = None) -> str:
    """A minimal Kufar-like page containing the given raw ads."""
    data = {
        "props": {"initialState": {"listing": {"ads": ads, "total": len(ads) if total is None else total}}},
        "page": "/listings",
    }
    blob = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>'
        f'<script id="__NEXT_DATA__" type="application/json">{blob}</script></body></html>'
    )


def item_page(
    ad_id: int = 1097000001,
    description: str | None = None,
    body: str | None = None,
    initial_body: str | None = None,
    **extra,
) -> str:
    """A minimal Kufar-like ad page (/item/<id>) with the given description fields.

    Mirrors the real structure: props.initialState.adView.data.{description,body,initial.body}.
    """
    data: dict = {"id": ad_id, "adId": ad_id, "listId": ad_id, "subject": "iPhone 13"}
    if description is not None:
        data["description"] = description
    if body is not None:
        data["body"] = body
    if initial_body is not None:
        data["initial"] = {"body": initial_body}
    data.update(extra)
    page = {"props": {"initialState": {"adView": {"data": data}}}, "page": "/item/[id]"}
    blob = json.dumps(page, ensure_ascii=False).replace("<", "\\u003c")
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>'
        f'<script id="__NEXT_DATA__" type="application/json">{blob}</script></body></html>'
    )


def raw_ad(
    ad_id: int,
    subject: str,
    price_byn: str = "50000",
    list_time: str = "2026-11-28T10:00:00Z",
    region: str = "Минск",
    area: str = "Центральный",
    **extra,
) -> dict:
    ad = {
        "ad_id": ad_id,
        "list_id": ad_id,
        "subject": subject,
        "price_byn": price_byn,
        "price_usd": "0",
        "currency": "BYR",
        "list_time": list_time,
        "ad_link": f"https://www.kufar.by/item/{ad_id}",
        "category": "17010",
        "company_ad": False,
        "body_short": None,
        "ad_parameters": [
            {"p": "region", "pl": "Регион", "vl": region, "v": 7},
            {"p": "area", "pl": "Город / Район", "vl": area, "v": "27"},
            {"p": "condition", "pl": "Состояние", "vl": "Б/у", "v": "1"},
        ],
        # seller fields that must never reach the output
        "account_id": "0000000",
        "account_parameters": [{"p": "name", "v": "TEST SELLER NAME"}],
        "phone_hidden": True,
    }
    ad.update(extra)
    return ad


def make_listing(
    ad_id: int = 1,
    title: str = "iPhone 13",
    price_minor: int | None = 50000,
    region: str = "Минск",
    published_at: datetime | None = None,
    **kwargs,
) -> Listing:
    return Listing(
        ad_id=ad_id,
        title=title,
        description=kwargs.pop("description", None),
        price_minor=price_minor,
        currency="BYN",
        region=region,
        url=kwargs.pop("url", f"https://www.kufar.by/item/{ad_id}"),
        published_at=published_at or datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc),
        details=kwargs.pop("details", None),
    )


def make_rule(**kwargs) -> Rule:
    values = dict(id="r1", name="Rule 1", search_url=SEARCH_URL)
    values.update(kwargs)
    return Rule(**values)


RULES_YAML = """\
rules:
  - id: iphone13
    name: "iPhone 13"
    url: "https://www.kufar.by/l?query=iphone13"
    max_price_byn: 1000
    exclude_words: ["чехол*", "чехл*"]
    interval_minutes: 10
"""
