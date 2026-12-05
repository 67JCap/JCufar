"""JCufar core models.

Plain dataclasses shared across the application.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class Listing:
    """One parsed advertisement. Never carries private seller PII."""

    ad_id: int
    title: str
    description: str | None
    price_minor: int | None        # minor units (100 = 1 BYN); None when the price is missing/zero
    currency: str                  # always "BYN" (Kufar's price_byn field)
    region: str                    # geographical region / oblast or combined display string
    url: str
    published_at: datetime | None  # timezone-aware (UTC) when known
    details: str | None = None     # short summary, e.g. "Б/у · iPhone 13 Pro · 128 ГБ"
    location: str = ""             # specific city / area (distinct from region & category)
    section: str | None = None     # marketplace section/type (e.g. "sell")
    category: str | None = None    # category ID or name
    subcategory: str | None = None # subcategory display name (e.g. "Мобильные телефоны")
    attributes: tuple[tuple[str, str], ...] = ()
    images: tuple[str, ...] = ()
    seller_type: str | None = None # public seller type ("магазин" / "частное лицо")


@dataclass(frozen=True)
class Rule:
    """A user rule from rules.yaml: one Kufar search target plus local filters."""

    id: str
    name: str
    search_url: str                          # normalized, sorted newest-first
    max_price_byn: Decimal | None = None
    min_price_byn: Decimal | None = None
    require_words: tuple[str, ...] = ()
    exclude_words: tuple[str, ...] = ()
    include_without_price: bool = True
    enabled: bool = True
    interval_minutes: int = 10
    include_existing_on_first_scan: bool = False
    region: str | None = None                # configured monitoring region display name
    source_rule_id: str | None = None        # parent YAML rule ID when expanded across regions
    any_words: tuple[str, ...] = ()          # OR logic: at least one word/phrase must match
    require_regex: tuple[str, ...] = ()      # optional regexes (all must match)
    exclude_regex: tuple[str, ...] = ()      # optional regexes (any match excludes)
    match_in_description: bool = False       # whether word/regex filters also inspect description
    max_pages: int = 1                       # bounded pagination (1..5 pages)
    owner_chat_id: str | None = None         # optional Telegram owner for private user rules

    @property
    def fingerprint(self) -> str:
        """Identity of the *source* of the rule (its URL).

        When the URL changes, the rule gets a new baseline so that old ads of
        the new search are not reported as "new".
        """
        return hashlib.sha256(self.search_url.encode("utf-8")).hexdigest()[:16]
