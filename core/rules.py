"""Loading and validation of rules.yaml (user-facing messages are in Russian).

A rule can be defined either by:
  * `query` + optional `region` / `regions` (recommended: builds region-aware Kufar URLs), or
  * an explicit `url` / `search_url` copied from kufar.by.

A rule with an error is skipped, while other rules keep working.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from core.models import Rule
from core.regions import BASE_URL, build_search_url, region_display_from_url, resolve_region

KUFAR_HOSTS = ("kufar.by", "www.kufar.by")
NEWEST_FIRST_SORT = "lst.d"

MIN_INTERVAL_MINUTES = 5
DEFAULT_INTERVAL_MINUTES = 10
MAX_INTERVAL_MINUTES = 7 * 24 * 60
MAX_PAGES_LIMIT = 5

_ID_RE = re.compile(r"^[\w.\-]+$")
_FALSE_WORDS = {"false", "no", "off", "0", "нет"}
_TRUE_WORDS = {"true", "yes", "on", "1", "да"}
_OVERBROAD_REGEXES = {"", ".*", ".+", "^$", "^.*$", "^.+$", "\\w+", "\\d+"}


@dataclass(frozen=True)
class RulesError:
    """A problem found in rules.yaml.

    level "error"   - the rule is skipped;
    level "warning" - the rule works, but the user should know about it.
    """

    rule_id: str
    message: str  # Russian, user-facing
    level: str = "error"

    @property
    def is_error(self) -> bool:
        return self.level == "error"


def has_errors(problems: list[RulesError]) -> bool:
    return any(p.is_error for p in problems)


# --------------------------------------------------------------------------
# URL handling
# --------------------------------------------------------------------------
def normalize_search_url(raw: str) -> tuple[str, list[str]]:
    """Validate a Kufar listing link and normalize it.

    Returns (url, warnings). Raises ValueError (Russian message) when the link
    cannot be used. The user's own query string is kept as written - only the
    pagination cursor is removed, spaces become "+", the fragment is dropped.
    """
    text = str(raw or "").strip()
    if not text:
        raise ValueError("ссылка пустая")
    if "://" not in text:
        text = "https://" + text.lstrip("/")
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
    except ValueError:
        raise ValueError("не удалось разобрать ссылку") from None
    if parts.scheme not in ("http", "https"):
        raise ValueError("ссылка должна начинаться с https://")
    if host not in KUFAR_HOSTS:
        raise ValueError("ссылка должна вести на сайт kufar.by")

    path = parts.path or "/"
    if path.startswith("/item/") or path.startswith("/vi/"):
        raise ValueError(
            "это ссылка на одно объявление; нужна ссылка на поиск или список "
            "(например https://www.kufar.by/l?query=iphone13)"
        )
    if path != "/l" and not path.startswith("/l/"):
        raise ValueError(
            "ссылка должна вести на список объявлений "
            "(адрес вида https://www.kufar.by/l?query=iphone13)"
        )

    warnings: list[str] = []
    kept: list[str] = []
    for pair in (p for p in parts.query.strip().replace(" ", "+").split("&") if p):
        key, _, value = pair.partition("=")
        key = key.lower()
        if key == "cursor":
            warnings.append(
                "параметр cursor (номер страницы) убран: всегда читается только первая страница"
            )
            continue
        if key == "sort" and value != NEWEST_FIRST_SORT:
            warnings.append(
                f"в ссылке задана сортировка sort={value or '?'}: новые объявления попадут "
                "в отчёт, только если они окажутся на первой странице выдачи. "
                "Для отслеживания новинок лучше сортировка «сначала новые» (по умолчанию)"
            )
        kept.append(pair)

    url = BASE_URL + path
    if kept:
        url += "?" + "&".join(kept)
    return url, warnings


def url_from_query(query: str | None, region: str | None = None) -> str:
    """Build a Kufar search URL from a query string and optional region."""
    return build_search_url(query=query, region=region)


# --------------------------------------------------------------------------
# Field parsers
# --------------------------------------------------------------------------
def _parse_bool(value: Any, field: str, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in _TRUE_WORDS:
            return True
        if low in _FALSE_WORDS:
            return False
    raise ValueError(f"{field}: ожидается true или false")


def _parse_price(value: Any, field: str) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field}: ожидается число (BYN)")
    try:
        if isinstance(value, (int, float, Decimal)):
            number = Decimal(str(value))
        elif isinstance(value, str):
            cleaned = value.strip().replace(",", ".").replace(" ", "").replace("\u00a0", "")
            number = Decimal(cleaned)
        else:
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field}: ожидается число (BYN), а не {value!r}") from None
    if not number.is_finite():
        raise ValueError(f"{field}: ожидается обычное число")
    return number


def _parse_words(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        items: list[Any] = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise ValueError(f"{field}: ожидается список слов, например [pro, max]")
    words = [str(item).strip() for item in items if str(item).strip()]
    return tuple(words)


def _parse_regexes(value: Any, field: str) -> tuple[str, ...]:
    patterns = _parse_words(value, field)
    for pat in patterns:
        if pat.strip() in _OVERBROAD_REGEXES:
            raise ValueError(f"{field}: слишком широкое регулярное выражение {pat!r}")
        try:
            re.compile(pat, re.IGNORECASE | re.UNICODE)
        except re.error as exc:
            raise ValueError(f"{field}: некорректное регулярное выражение {pat!r}: {exc}") from None
    return patterns


def _parse_interval(value: Any) -> int:
    if value is None:
        return DEFAULT_INTERVAL_MINUTES
    if isinstance(value, bool):
        raise ValueError("interval_minutes: ожидается целое число минут")
    try:
        if isinstance(value, float) and not value.is_integer():
            raise ValueError
        minutes = int(value)
    except (TypeError, ValueError):
        raise ValueError("interval_minutes: ожидается целое число минут") from None
    if minutes < MIN_INTERVAL_MINUTES:
        raise ValueError(
            f"interval_minutes: интервал должен быть не меньше {MIN_INTERVAL_MINUTES} минут "
            "(чаще опрашивать сайт нельзя - это нагрузка на Куфар и риск блокировки)"
        )
    if minutes > MAX_INTERVAL_MINUTES:
        raise ValueError(f"interval_minutes: слишком большой интервал (максимум {MAX_INTERVAL_MINUTES})")
    return minutes


def _parse_max_pages(value: Any) -> int:
    if value is None:
        return 1
    if isinstance(value, bool):
        raise ValueError("max_pages: ожидается целое число от 1 до 5")
    try:
        pages = int(value)
    except (TypeError, ValueError):
        raise ValueError("max_pages: ожидается целое число от 1 до 5") from None
    if pages < 1 or pages > MAX_PAGES_LIMIT:
        raise ValueError(f"max_pages: допустимо от 1 до {MAX_PAGES_LIMIT} страниц")
    return pages


def _parse_regions(entry: dict[str, Any]) -> list[tuple[str, str]]:
    """Parse `region` / `regions` / `region_slug` into a list of (slug, display_name)."""
    raw_regions = entry.get("regions")
    raw_single = entry.get("region")
    if raw_single in (None, ""):
        raw_single = entry.get("region_slug")

    items: list[str] = []
    if raw_regions not in (None, ""):
        if isinstance(raw_regions, str):
            items.extend(part.strip() for part in raw_regions.split(",") if part.strip())
        elif isinstance(raw_regions, (list, tuple)):
            for r in raw_regions:
                if r is not None and str(r).strip():
                    items.append(str(r).strip())
        else:
            raise ValueError("regions: ожидается список регионов, например [Minsk, Vitebsk]")
    if raw_single not in (None, ""):
        items.append(str(raw_single).strip())

    resolved: list[tuple[str, str]] = []
    seen_slugs: set[str] = set()
    for item in items:
        slug, display = resolve_region(item)
        if slug not in seen_slugs:
            seen_slugs.add(slug)
            resolved.append((slug, display))
    return resolved


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------
def _decode(raw: bytes) -> tuple[str, list[RulesError]]:
    """Decode rules.yaml. UTF-8 (with or without BOM) first, then Windows-1251."""
    try:
        return raw.decode("utf-8-sig"), []
    except UnicodeDecodeError:
        pass
    try:
        text = raw.decode("cp1251")
    except UnicodeDecodeError:
        raise ValueError(
            "файл не в кодировке UTF-8. Откройте его в Блокноте и сохраните как «UTF-8»"
        ) from None
    warning = RulesError(
        "<file>",
        "rules.yaml сохранён в кодировке Windows-1251; прочитан, но лучше пересохранить "
        "как UTF-8 (Блокнот: Файл - Сохранить как - Кодировка UTF-8)",
        level="warning",
    )
    return text, [warning]


def _yaml_error_message(exc: yaml.YAMLError) -> str:
    mark = getattr(exc, "problem_mark", None)
    where = f" (строка {mark.line + 1}, столбец {mark.column + 1})" if mark is not None else ""
    return (
        f"синтаксическая ошибка YAML{where}. Частые причины: табуляция вместо пробелов, "
        "неверные отступы, ссылка без кавычек"
    )


def load_rules(path: Path) -> tuple[list[Rule], list[RulesError]]:
    """Load rules.yaml. Returns (valid rules, problems)."""
    path = Path(path)
    if not path.exists():
        return [], [RulesError("<file>", f"файл правил не найден: {path}")]
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        return [], [RulesError("<file>", f"не удалось прочитать файл правил: {exc}")]

    try:
        text, problems = _decode(raw_bytes)
    except ValueError as exc:
        return [], [RulesError("<file>", str(exc))]

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return [], problems + [RulesError("<file>", _yaml_error_message(exc))]

    if data is None:
        return [], problems + [RulesError("<file>", "файл rules.yaml пуст")]
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        entries = data.get("rules")
        if entries is None:
            entries = [data] if any(k in data for k in ("url", "search_url", "query", "region", "regions")) else []
        if not isinstance(entries, list):
            return [], problems + [RulesError("<file>", "«rules» должен быть списком правил")]
    else:
        return [], problems + [RulesError("<file>", "rules.yaml должен содержать список правил")]

    rules: list[Rule] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(entries, start=1):
        parsed_rules, rule_problems = _parse_rule(entry, index, seen_ids)
        problems.extend(rule_problems)
        for rule in parsed_rules:
            rules.append(rule)
            seen_ids.add(rule.id)

    if not entries:
        problems.append(RulesError("<file>", "в rules.yaml пока нет ни одного правила", level="warning"))
    return rules, problems


def _parse_rule(entry: Any, index: int, seen_ids: set[str]) -> tuple[list[Rule], list[RulesError]]:
    if not isinstance(entry, dict):
        return [], [RulesError(f"#{index}", "правило должно быть набором полей (id, query/url, ...)")]

    rule_id = str(entry.get("id", "")).strip() or f"rule-{index}"
    problems: list[RulesError] = []

    def fail(message: str) -> tuple[list[Rule], list[RulesError]]:
        return [], problems + [RulesError(rule_id, message)]

    if not _ID_RE.match(rule_id):
        return fail("id может содержать только буквы, цифры, точку, дефис и подчёркивание")
    if rule_id in seen_ids:
        return fail("повторяющийся id: у каждого правила должен быть свой id")

    try:
        regions = _parse_regions(entry)
    except ValueError as exc:
        return fail(str(exc))

    url_raw = entry.get("url")
    if url_raw in (None, ""):
        url_raw = entry.get("search_url")
    query_raw = entry.get("query")
    has_query = query_raw not in (None, "") and bool(str(query_raw).strip())

    # Build target (suffix, search_url, region_display) tuples
    targets: list[tuple[str | None, str, str | None]] = []
    if url_raw not in (None, ""):
        try:
            url, url_warnings = normalize_search_url(str(url_raw))
        except ValueError as exc:
            return fail(f"url: {exc}")
        problems.extend(RulesError(rule_id, f"url: {w}", level="warning") for w in url_warnings)
        if regions:
            problems.append(
                RulesError(
                    rule_id,
                    "указаны одновременно url и region/regions: используется явный url",
                    level="warning",
                )
            )
        targets.append((None, url, region_display_from_url(url)))
    elif has_query or regions:
        query_text = str(query_raw).strip() if has_query else ""
        if regions:
            multi = len(regions) > 1
            for slug, display in regions:
                built_url = build_search_url(query_text, slug)
                targets.append((slug if multi else None, built_url, display))
        else:
            targets.append((None, build_search_url(query_text, None), None))
    else:
        return fail(
            "не задана ссылка на поиск или запрос: добавьте поле query (и при необходимости region) "
            "или поле url (например url: \"https://www.kufar.by/l?query=iphone13\")"
        )

    try:
        interval = _parse_interval(entry.get("interval_minutes"))
        max_price = _parse_price(entry.get("max_price_byn"), "max_price_byn")
        min_price = _parse_price(entry.get("min_price_byn"), "min_price_byn")
        require_words = _parse_words(entry.get("require_words"), "require_words")
        any_words = _parse_words(entry.get("any_words"), "any_words")
        exclude_words = _parse_words(entry.get("exclude_words"), "exclude_words")
        require_regex = _parse_regexes(entry.get("require_regex"), "require_regex")
        exclude_regex = _parse_regexes(entry.get("exclude_regex"), "exclude_regex")
        include_without_price = _parse_bool(
            entry.get("include_without_price"), "include_without_price", True
        )
        enabled = _parse_bool(entry.get("enabled"), "enabled", True)
        include_existing = _parse_bool(
            entry.get("include_existing_on_first_scan"), "include_existing_on_first_scan", False
        )
        match_in_description = _parse_bool(
            entry.get("match_in_description"), "match_in_description", False
        )
        max_pages = _parse_max_pages(entry.get("max_pages"))
    except ValueError as exc:
        return fail(str(exc))

    if max_price is not None and max_price <= 0:
        return fail("max_price_byn: цена должна быть больше 0")
    if min_price is not None and min_price < 0:
        return fail("min_price_byn: цена не может быть отрицательной")
    if min_price is not None and max_price is not None and min_price > max_price:
        return fail("min_price_byn больше max_price_byn")
    if min_price is not None and min_price == 0:
        min_price = None

    for w in (*require_words, *any_words):
        stripped = w.rstrip("*").strip()
        if len(stripped) == 1 and not stripped.isdigit():
            problems.append(
                RulesError(
                    rule_id,
                    f"слишком короткое слово фильтра {w!r}: возможны лишние совпадения",
                    level="warning",
                )
            )

    base_name = str(entry.get("name", "")).strip() or rule_id
    built_rules: list[Rule] = []
    for suffix, target_url, region_display in targets:
        target_id = f"{rule_id}__{suffix}" if suffix else rule_id
        if target_id in seen_ids:
            return fail(f"конфликт сгенерированного id правила: {target_id}")
        target_name = f"{base_name} ({region_display})" if suffix and region_display else base_name
        built_rules.append(
            Rule(
                id=target_id,
                name=target_name,
                search_url=target_url,
                max_price_byn=max_price,
                min_price_byn=min_price,
                require_words=require_words,
                exclude_words=exclude_words,
                include_without_price=include_without_price,
                enabled=enabled,
                interval_minutes=interval,
                include_existing_on_first_scan=include_existing,
                region=region_display,
                source_rule_id=rule_id,
                any_words=any_words,
                require_regex=require_regex,
                exclude_regex=exclude_regex,
                match_in_description=match_in_description,
                max_pages=max_pages,
                owner_chat_id=str(entry.get("owner_chat_id")).strip() if entry.get("owner_chat_id") not in (None, "") else None,
            )
        )
    return built_rules, problems


# --------------------------------------------------------------------------
# Presentation
# --------------------------------------------------------------------------
def format_problems(problems: list[RulesError]) -> str:
    lines = []
    for p in problems:
        label = "Ошибка" if p.is_error else "Внимание"
        where = "" if p.rule_id == "<file>" else f" [{p.rule_id}]"
        lines.append(f"  {label}{where}: {p.message}")
    return "\n".join(lines)


def _money(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text


def describe_rule(rule: Rule) -> list[str]:
    """Human-readable lines (Russian) describing one rule."""
    state = "включено" if rule.enabled else "ВЫКЛЮЧЕНО"
    lines = [f"{rule.id}: «{rule.name}» - {state}, проверка каждые {rule.interval_minutes} мин"]
    if rule.region:
        lines.append(f"    регион: {rule.region}")
    lines.append(f"    ссылка: {rule.search_url}")
    if rule.min_price_byn is not None or rule.max_price_byn is not None:
        low = _money(rule.min_price_byn) if rule.min_price_byn is not None else "0"
        high = _money(rule.max_price_byn) if rule.max_price_byn is not None else "без ограничения"
        extra = "" if rule.include_without_price else " (объявления без цены пропускаются)"
        lines.append(f"    цена: от {low} до {high} BYN{extra}")
    if rule.require_words:
        lines.append("    обязательные слова: " + ", ".join(rule.require_words))
    if rule.any_words:
        lines.append("    хотя бы одно из слов: " + ", ".join(rule.any_words))
    if rule.exclude_words:
        lines.append("    исключить слова: " + ", ".join(rule.exclude_words))
    return lines
