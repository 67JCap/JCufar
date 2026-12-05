"""Kufar.by source: downloads the user's search/list page and parses its ads.

Kufar pages are server-rendered by Next.js: the ads of the page are inside
<script id="__NEXT_DATA__" type="application/json"> at
props.initialState.listing.ads (the same for search, region, and category pages).

Only public ad fields are read. Private seller identifiers (account_id,
account_parameters, phone_hidden) are never read or stored.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import ssl
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from core.models import Listing, Rule
from sources.base import BlockedError, ParserError, Source, SourceError

__all__ = [
    "BASE_URL", "USER_AGENT", "KufarSource", "SourceError", "BlockedError", "ParserError",
    "parse_listings", "parse_ad", "parse_description", "parse_next_page_token",
]

BASE_URL = "https://www.kufar.by"
USER_AGENT = "JCufar/0.3 (personal monitor)"
TIMEOUT_SECONDS = 30.0
CONNECT_TIMEOUT_SECONDS = 15.0

_NEXT_DATA_RE = re.compile(r'<script[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)
_LD_JSON_RE = re.compile(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)
_DIGITS_RE = re.compile(r"[0-9]+")
_SPACES_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_BLOCK_END_RE = re.compile(r"</(?:p|div|li|tr|h[1-6])>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_CHALLENGE_MARKERS = ("captcha", "just a moment", "cf-browser-verification", "cf-chl")

MAX_TITLE_LENGTH = 300
MAX_DESCRIPTION_LENGTH = 1500

# Parameters of an ad that say nothing useful about the item itself.
_SKIP_DETAIL_KEYS = {
    "category", "region", "area", "remuneration_type", "delivery_enabled", "safedeal_enabled",
    "delivery_pro", "multiregion_enabled", "multiregion_regions", "trademark", "content_video",
    "shop_guarantee", "users_synonyms", "possible_exchange",
}
_PRIORITY_DETAIL_KEY = re.compile(r"(model|memory|_type$|chipset|capacity|series)")
_FLAG_VALUES = {"да", "нет", "-", ""}
MAX_DETAIL_PARTS = 4
MAX_ATTRIBUTES = 12
MAX_IMAGES = 5


# --------------------------------------------------------------------------
# Network
# --------------------------------------------------------------------------
class KufarSource(Source):
    """Reads the rule's Kufar search page(s) and individual ad descriptions."""

    def __init__(
        self,
        user_agent: str = USER_AGENT,
        timeout: float = TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        page_pause: float = 2.5,
    ):
        self.user_agent = user_agent
        self.timeout = timeout
        self._transport = transport  # tests inject httpx.MockTransport here
        self._sleep = sleep
        self._page_pause = page_pause

    def fetch(self, rule: Rule) -> list[Listing]:
        max_pages = max(1, int(getattr(rule, "max_pages", 1) or 1))
        html = self._download(rule.search_url)
        listings = parse_listings(html)
        if max_pages <= 1 or not listings:
            return listings

        seen_ids = {item.ad_id for item in listings}
        all_listings = list(listings)
        current_html = html
        for _page in range(2, max_pages + 1):
            token = parse_next_page_token(current_html)
            if not token:
                break
            if self._page_pause > 0:
                self._sleep(self._page_pause)
            next_url = _with_query_param(rule.search_url, "cursor", token)
            current_html = self._download(next_url)
            page_items = parse_listings(current_html)
            if not page_items:
                break
            added = 0
            for item in page_items:
                if item.ad_id not in seen_ids:
                    seen_ids.add(item.ad_id)
                    all_listings.append(item)
                    added += 1
            if added == 0:
                break
        return all_listings

    def fetch_description(self, url: str) -> str | None:
        """Full description of one ad; the listing page never carries it."""
        return parse_description(self._download(url))

    def _download(self, url: str) -> str:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "ru,en;q=0.8",
        }
        try:
            with httpx.Client(
                headers=headers,
                timeout=httpx.Timeout(self.timeout, connect=CONNECT_TIMEOUT_SECONDS),
                follow_redirects=True,
                max_redirects=3,
                verify=_tls_context(),
                transport=self._transport,
            ) as client:
                response = client.get(url)
        except httpx.TimeoutException:
            raise SourceError("Куфар не ответил вовремя (таймаут)") from None
        except httpx.TooManyRedirects:
            raise SourceError("Слишком много перенаправлений при загрузке страницы") from None
        except httpx.HTTPError as exc:
            raise SourceError(f"Ошибка сети: {exc.__class__.__name__}: {exc}") from None

        status = response.status_code
        if status in (403, 429):
            raise BlockedError(
                f"Куфар отказал в доступе (HTTP {status}): слишком частые запросы или сработала "
                "защита от роботов"
            )
        if status == 404:
            raise SourceError("Страница не найдена (HTTP 404): проверьте ссылку в rules.yaml")
        if status >= 500:
            raise SourceError(f"Ошибка на стороне Куфара (HTTP {status})")
        if status != 200:
            raise SourceError(f"Неожиданный ответ сервера: HTTP {status}")

        host = (response.url.host or "").lower()
        if host != "kufar.by" and not host.endswith(".kufar.by"):
            raise SourceError(
                f"Запрос был перенаправлен на другой сайт ({host}): проверьте подключение к интернету"
            )
        return response.text


def _with_query_param(url: str, key: str, value: str) -> str:
    parts = urlsplit(url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() != key.lower()]
    params.append((key, value))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params, encoding="utf-8"), ""))


def _tls_context() -> ssl.SSLContext | bool:
    """Use the operating system's certificate store."""
    try:
        return ssl.create_default_context()
    except (ssl.SSLError, OSError):
        return True


# --------------------------------------------------------------------------
# Description HTML fallback parser
# --------------------------------------------------------------------------
class _DescriptionHTMLParser(HTMLParser):
    """Fallback HTML extractor for itemprop='description' or data-name='description-block'."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._depth = 0
        self._chunks: list[str] = []
        self.found: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if self._depth > 0:
            self._depth += 1
            if tag.lower() == "br":
                self._chunks.append("\n")
            return
        if self.found is None and (
            attr_map.get("itemprop") == "description"
            or attr_map.get("data-name") in ("description-block", "ad-description")
        ):
            self._depth = 1

    def handle_endtag(self, tag: str) -> None:
        if self._depth <= 0:
            return
        if tag.lower() in ("p", "div", "li"):
            self._chunks.append("\n")
        self._depth -= 1
        if self._depth == 0:
            text = "".join(self._chunks).strip()
            if text:
                self.found = text
            self._chunks.clear()

    def handle_data(self, data: str) -> None:
        if self._depth > 0:
            self._chunks.append(data)


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------
def parse_description(html: str) -> str | None:
    """Full description of an ad page (/item/<id>), preserving meaningful line breaks.

    Supports multiple structures:
      1. __NEXT_DATA__ -> props.initialState.adView.data (description, body, initial.body)
      2. __NEXT_DATA__ -> props.initialState.listing.ads[0]
      3. <script type="application/ld+json"> description
      4. HTML DOM fallback (itemprop="description" / data-name="description-block")
    """
    try:
        data = _extract_next_data(html)
    except ParserError:
        data = None

    if isinstance(data, dict):
        node: Any = data
        for key in ("props", "initialState", "adView", "data"):
            node = node.get(key) if isinstance(node, dict) else None
        if isinstance(node, dict):
            initial = node.get("initial")
            for value in (
                node.get("description"),
                node.get("body"),
                initial.get("body") if isinstance(initial, dict) else None,
                node.get("body_short"),
            ):
                text = _clean_multiline_text(value, MAX_DESCRIPTION_LENGTH)
                if text:
                    return text

        listing_node: Any = data
        for key in ("props", "initialState", "listing"):
            listing_node = listing_node.get(key) if isinstance(listing_node, dict) else None
        if isinstance(listing_node, dict) and isinstance(listing_node.get("ads"), list) and listing_node["ads"]:
            first_ad = listing_node["ads"][0]
            if isinstance(first_ad, dict):
                for value in (first_ad.get("description"), first_ad.get("body"), first_ad.get("body_short")):
                    text = _clean_multiline_text(value, MAX_DESCRIPTION_LENGTH)
                    if text:
                        return text

    # Fallback 3: JSON-LD
    for match in _LD_JSON_RE.finditer(html or ""):
        try:
            ld = json.loads(match.group(1))
        except ValueError:
            continue
        items = ld if isinstance(ld, list) else [ld]
        for obj in items:
            if isinstance(obj, dict) and obj.get("description"):
                text = _clean_multiline_text(obj.get("description"), MAX_DESCRIPTION_LENGTH)
                if text:
                    return text

    # Fallback 4: HTML DOM
    dom_parser = _DescriptionHTMLParser()
    try:
        dom_parser.feed(html or "")
        dom_parser.close()
    except Exception:
        pass
    if dom_parser.found:
        text = _clean_multiline_text(dom_parser.found, MAX_DESCRIPTION_LENGTH)
        if text:
            return text

    if data is None:
        lowered = (html or "").lower()
        if any(marker in lowered for marker in _CHALLENGE_MARKERS):
            raise BlockedError(
                "Вместо страницы объявления получена страница проверки (captcha)"
            )
        raise ParserError(
            "В ответе нет данных объявления (__NEXT_DATA__): страница изменилась или это не страница Куфара"
        )
    return None


def parse_next_page_token(html: str) -> str | None:
    """Extract the next-page cursor token from __NEXT_DATA__ listing.pagination."""
    try:
        state = _listing_state(_extract_next_data(html))
    except SourceError:
        return None
    pagination = state.get("pagination")
    if not isinstance(pagination, list):
        return None
    for entry in pagination:
        if not isinstance(entry, dict):
            continue
        label = str(entry.get("label") or "").lower()
        token = entry.get("token")
        if label == "next" and isinstance(token, str) and token.strip():
            return token.strip()
    return None


def parse_listings(html: str) -> list[Listing]:
    """Parse a Kufar list page. Raises ParserError/BlockedError when it is not one."""
    state = _listing_state(_extract_next_data(html))
    raw_ads = state.get("ads")
    if not isinstance(raw_ads, list):
        raise ParserError("В данных страницы нет списка объявлений (listing.ads): формат сайта изменился?")

    if not raw_ads:
        total = state.get("total")
        if total in (0, None, "0", ""):
            return []  # a legitimate empty result
        raise ParserError(
            f"Куфар сообщает о найденных объявлениях ({total}), но список страницы пуст: "
            "формат сайта изменился?"
        )

    listings: list[Listing] = []
    seen: set[int] = set()
    bad = 0
    for raw in raw_ads:
        item = parse_ad(raw)
        if item is None:
            bad += 1
            continue
        if item.ad_id in seen:
            continue
        seen.add(item.ad_id)
        listings.append(item)

    if not listings:
        raise ParserError("Не удалось разобрать ни одного объявления: формат сайта изменился?")
    if bad * 2 > len(raw_ads):
        raise ParserError(
            f"Слишком много непонятных объявлений ({bad} из {len(raw_ads)}): формат сайта изменился?"
        )
    return listings


def _extract_next_data(html: str) -> dict:
    match = _NEXT_DATA_RE.search(html or "")
    if match is None:
        lowered = (html or "").lower()
        if any(marker in lowered for marker in _CHALLENGE_MARKERS):
            raise BlockedError(
                "Вместо списка объявлений получена страница проверки (captcha): сайт принял запрос "
                "за робота. Попробуйте позже и увеличьте interval_minutes"
            )
        raise ParserError(
            "В ответе нет данных объявлений (__NEXT_DATA__): страница изменилась "
            "или это не страница Куфара"
        )
    try:
        data = json.loads(match.group(1))
    except ValueError:
        raise ParserError("Не удалось разобрать данные страницы (повреждённый JSON)") from None
    if not isinstance(data, dict):
        raise ParserError("Неожиданная структура данных страницы")
    return data


def _listing_state(data: dict) -> dict:
    node: Any = data
    for key in ("props", "initialState", "listing"):
        node = node.get(key) if isinstance(node, dict) else None
    if not isinstance(node, dict):
        raise ParserError("В данных страницы нет раздела props.initialState.listing: формат сайта изменился?")
    return node


def parse_ad(ad: Any) -> Listing | None:
    """Parse one ad block. Returns None when it has no usable id or title."""
    if not isinstance(ad, dict):
        return None
    ad_id = _parse_int(ad.get("ad_id"))
    if ad_id is None:
        ad_id = _parse_int(ad.get("list_id"))
    if ad_id is None or ad_id <= 0:
        return None

    title = _clean_text(ad.get("subject"), MAX_TITLE_LENGTH) or _clean_text(ad.get("title"), MAX_TITLE_LENGTH)
    if not title:
        return None

    params = _normalize_params(ad.get("ad_parameters"))
    region_str = _region_text(params)
    area = _param_text(params, "area")
    region_only = _param_text(params, "region")
    location = area or region_only or ""

    category_id = _clean_text(ad.get("category"), 40) or None
    subcategory = _param_text(params, "category")
    section = _clean_text(ad.get("type"), 40) or None
    company = bool(ad.get("company_ad"))
    seller_type = "магазин" if company else "частное лицо"

    return Listing(
        ad_id=ad_id,
        title=title,
        description=_clean_multiline_text(ad.get("body_short") or ad.get("body"), MAX_DESCRIPTION_LENGTH) or None,
        price_minor=_parse_price_minor(ad.get("price_byn")),
        currency="BYN",  # the field is called price_byn (Kufar labels the currency "BYR")
        region=region_str,
        url=_item_url(ad.get("ad_link"), ad_id),
        published_at=_parse_time(ad.get("list_time")),
        details=_details_text(params, company),
        location=location,
        section=section,
        category=category_id,
        subcategory=subcategory,
        attributes=_extract_attributes(params),
        images=_extract_images(ad.get("images")),
        seller_type=seller_type,
    )


def _parse_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _DIGITS_RE.fullmatch(value.strip()):
        return int(value.strip())
    return None


def _clean_text(value: Any, limit: int) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    text = html_lib.unescape(str(value))
    text = _SPACES_RE.sub(" ", text.replace("\n", " ")).strip()
    return text[:limit]


def _clean_multiline_text(value: Any, limit: int) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    text = str(value)
    text = _BR_RE.sub("\n", text)
    text = _BLOCK_END_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = html_lib.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [_SPACES_RE.sub(" ", line).strip() for line in text.split("\n")]
    cleaned = "\n".join(lines).strip()
    cleaned = _MULTI_NL_RE.sub("\n\n", cleaned)
    return cleaned[:limit].strip()


def _parse_price_minor(value: Any) -> int | None:
    """price_byn is a string of minor units: "65000" = 650.00 BYN, "0" = no price."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not _DIGITS_RE.fullmatch(text):
        return None
    number = int(text)
    if number <= 0 or number > 10**12:
        return None
    return number


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _item_url(link: Any, ad_id: int) -> str:
    """Canonical ad URL. ad_link is absolute in the page data; relative links are handled too."""
    text = str(link or "").strip()
    if text:
        parts = urlsplit(urljoin(BASE_URL + "/", text))
        if parts.scheme == "https" and (parts.hostname or "").lower() in ("www.kufar.by", "kufar.by"):
            return f"https://{parts.netloc}{parts.path}"  # no tracking query string
    return f"{BASE_URL}/item/{ad_id}"


def _normalize_params(raw: Any) -> list[dict]:
    """ad_parameters is a LIST of {p, pl, vl, v, pu}; a dict form is tolerated."""
    if isinstance(raw, list):
        return [p for p in raw if isinstance(p, dict)]
    if isinstance(raw, dict):
        result = []
        for key, value in raw.items():
            if isinstance(value, dict):
                result.append({"p": key, "vl": value.get("vl"), "pl": value.get("pl")})
            else:
                result.append({"p": key, "vl": value})
        return result
    return []


def _param_text(params: list[dict], key: str) -> str | None:
    for param in params:
        if param.get("p") == key:
            value = param.get("vl")
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _region_text(params: list[dict]) -> str:
    region = _param_text(params, "region")
    area = _param_text(params, "area")
    if region and area and area != region:
        return f"{region}, {area}"
    return region or area or "Не указано"


def _extract_attributes(params: list[dict]) -> tuple[tuple[str, str], ...]:
    attrs: list[tuple[str, str]] = []
    for param in params:
        key = param.get("p")
        val = param.get("vl")
        label = param.get("pl") or key
        if not isinstance(key, str) or key in _SKIP_DETAIL_KEYS:
            continue
        if isinstance(val, list):
            joined = ", ".join(str(v).strip() for v in val if str(v).strip())
            if joined:
                attrs.append((str(label), joined[:80]))
        elif isinstance(val, str) and val.strip():
            attrs.append((str(label), _clean_text(val, 80)))
        if len(attrs) >= MAX_ATTRIBUTES:
            break
    return tuple(attrs)


def _extract_images(raw_images: Any) -> tuple[str, ...]:
    if not isinstance(raw_images, list):
        return ()
    urls: list[str] = []
    for entry in raw_images:
        if isinstance(entry, str) and entry.startswith("http"):
            urls.append(entry)
        elif isinstance(entry, dict):
            url = entry.get("url") or entry.get("src")
            if isinstance(url, str) and url.startswith("http"):
                urls.append(url)
            elif isinstance(entry.get("path"), str) and entry["path"].strip():
                path = entry["path"].lstrip("/")
                urls.append(f"https://rms.kufar.by/v1/gallery/{path}")
        if len(urls) >= MAX_IMAGES:
            break
    return tuple(urls)


def _details_text(params: list[dict], company: bool) -> str | None:
    """A short summary like "Б/у · iPhone 13 · 128 ГБ" built from public ad parameters."""
    parts: list[str] = []

    def add(text: str | None) -> None:
        if text and text not in parts and len(parts) < MAX_DETAIL_PARTS:
            parts.append(text)

    add(_param_text(params, "condition"))
    scalars = []
    for param in params:
        key, value = param.get("p"), param.get("vl")
        if not isinstance(key, str) or key in _SKIP_DETAIL_KEYS or key == "condition":
            continue
        if not isinstance(value, str):
            continue  # lists (SIM formats, compatible brands...) are noise here
        value = _clean_text(value, 60)
        if value.lower() in _FLAG_VALUES:
            continue
        scalars.append((key, value))
    for key, value in scalars:
        if _PRIORITY_DETAIL_KEY.search(key):
            add(value)
    if len(parts) < 2:  # unknown category: fall back to the first plain parameters
        for key, value in scalars:
            add(value)
    result = " · ".join(parts)
    if company:
        result = f"{result} · магазин" if result else "магазин"
    return result or None
