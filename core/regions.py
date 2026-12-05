"""Kufar.by geographical region mapping and URL builder.

Kufar encodes geographical selection in the URL path as ``/l/r~<slug>``
(for example ``https://www.kufar.by/l/r~vitebsk?query=iphone13``).
Without a region, the search path is ``/l``.
"""
from __future__ import annotations

import re
from urllib.parse import urlencode, urlsplit, urlunsplit

BASE_URL = "https://www.kufar.by"
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_PATH_REGION_RE = re.compile(r"^/l/r~([a-z0-9-]+)(?:/|$)", re.IGNORECASE)

# Canonical slug -> display name (Russian)
CANONICAL_REGIONS: dict[str, str] = {
    "minsk": "Минск",
    "vitebsk": "Витебск",
    "brest": "Брест",
    "gomel": "Гомель",
    "grodno": "Гродно",
    "mogilev": "Могилёв",
    "minskaya-obl": "Минская область",
    "vitebskaya-obl": "Витебская область",
    "brestskaya-obl": "Брестская область",
    "gomelskaya-obl": "Гомельская область",
    "grodnenskaya-obl": "Гродненская область",
    "mogilevskaya-obl": "Могилёвская область",
    "baranovichi": "Барановичи",
    "bobruisk": "Бобруйск",
    "borisov": "Борисов",
    "lida": "Лида",
    "mozyr": "Мозырь",
    "molodechno": "Молодечно",
    "novopolotsk": "Новополоцк",
    "orsha": "Орша",
    "pinsk": "Пинск",
    "polotsk": "Полоцк",
    "rechitsa": "Речица",
    "slutsk": "Слуцк",
    "soligorsk": "Солигорск",
    "zhlobin": "Жлобин",
}

# Normalized alias -> canonical slug
_REGION_ALIASES: dict[str, str] = {
    # Minsk
    "minsk": "minsk",
    "минск": "minsk",
    "мінск": "minsk",
    "г. минск": "minsk",
    # Vitebsk
    "vitebsk": "vitebsk",
    "витебск": "vitebsk",
    "віцебск": "vitebsk",
    "г. витебск": "vitebsk",
    # Brest
    "brest": "brest",
    "брест": "brest",
    "брэст": "brest",
    "г. брест": "brest",
    # Gomel
    "gomel": "gomel",
    "гомель": "gomel",
    "г. гомель": "gomel",
    # Grodno
    "grodno": "grodno",
    "гродно": "grodno",
    "гродна": "grodno",
    "г. гродно": "grodno",
    # Mogilev
    "mogilev": "mogilev",
    "mogilyov": "mogilev",
    "могилев": "mogilev",
    "магілёў": "mogilev",
    "г. могилев": "mogilev",
    # Oblasts
    "minskaya-obl": "minskaya-obl",
    "minsk-oblast": "minskaya-obl",
    "minsk oblast": "minskaya-obl",
    "minskaya oblast": "minskaya-obl",
    "минская область": "minskaya-obl",
    "мінская вобласць": "minskaya-obl",
    "минская обл": "minskaya-obl",
    "vitebskaya-obl": "vitebskaya-obl",
    "vitebsk-oblast": "vitebskaya-obl",
    "vitebsk oblast": "vitebskaya-obl",
    "vitebskaya oblast": "vitebskaya-obl",
    "витебская область": "vitebskaya-obl",
    "віцебская вобласць": "vitebskaya-obl",
    "витебская обл": "vitebskaya-obl",
    "brestskaya-obl": "brestskaya-obl",
    "brest-oblast": "brestskaya-obl",
    "brest oblast": "brestskaya-obl",
    "brestskaya oblast": "brestskaya-obl",
    "брестская область": "brestskaya-obl",
    "брэсцкая вобласць": "brestskaya-obl",
    "брестская обл": "brestskaya-obl",
    "gomelskaya-obl": "gomelskaya-obl",
    "gomel-oblast": "gomelskaya-obl",
    "gomel oblast": "gomelskaya-obl",
    "gomelskaya oblast": "gomelskaya-obl",
    "гомельская область": "gomelskaya-obl",
    "гомельская вобласць": "gomelskaya-obl",
    "гомельская обл": "gomelskaya-obl",
    "grodnenskaya-obl": "grodnenskaya-obl",
    "grodno-oblast": "grodnenskaya-obl",
    "grodno oblast": "grodnenskaya-obl",
    "grodnenskaya oblast": "grodnenskaya-obl",
    "гродненская область": "grodnenskaya-obl",
    "гродзенская вобласць": "grodnenskaya-obl",
    "гродненская обл": "grodnenskaya-obl",
    "mogilevskaya-obl": "mogilevskaya-obl",
    "mogilev-oblast": "mogilevskaya-obl",
    "mogilev oblast": "mogilevskaya-obl",
    "mogilevskaya oblast": "mogilevskaya-obl",
    "могилевская область": "mogilevskaya-obl",
    "магілёўская вобласць": "mogilevskaya-obl",
    "могилевская обл": "mogilevskaya-obl",
    # Major cities
    "baranovichi": "baranovichi",
    "барановичи": "baranovichi",
    "баранавічы": "baranovichi",
    "bobruisk": "bobruisk",
    "bobrujsk": "bobruisk",
    "бобруйск": "bobruisk",
    "бабруйск": "bobruisk",
    "borisov": "borisov",
    "борисов": "borisov",
    "барысаў": "borisov",
    "lida": "lida",
    "лида": "lida",
    "ліда": "lida",
    "mozyr": "mozyr",
    "мозырь": "mozyr",
    "мазыр": "mozyr",
    "molodechno": "molodechno",
    "молодечно": "molodechno",
    "маладзечна": "molodechno",
    "novopolotsk": "novopolotsk",
    "новополоцк": "novopolotsk",
    "наваполацк": "novopolotsk",
    "orsha": "orsha",
    "орша": "orsha",
    "pinsk": "pinsk",
    "пинск": "pinsk",
    "пінск": "pinsk",
    "polotsk": "polotsk",
    "полоцк": "polotsk",
    "полацк": "polotsk",
    "rechitsa": "rechitsa",
    "речица": "rechitsa",
    "рэчыца": "rechitsa",
    "slutsk": "slutsk",
    "слуцк": "slutsk",
    "soligorsk": "soligorsk",
    "солигорск": "soligorsk",
    "салігорск": "soligorsk",
    "zhlobin": "zhlobin",
    "жлобин": "zhlobin",
    "жлобін": "zhlobin",
}


def _norm_region_key(value: str) -> str:
    text = value.strip().lower().replace("ё", "е")
    text = re.sub(r"\s+", " ", text)
    return text


def resolve_region(value: str) -> tuple[str, str]:
    """Resolve a region name, alias, or r~slug into (slug, display_name).

    Raises ValueError with a clear message if the region identifier is invalid
    or unknown.
    """
    raw = str(value or "").strip()
    if not raw:
        raise ValueError("пустое значение региона")

    explicit_prefix = False
    if raw.lower().startswith("r~"):
        raw = raw[2:].strip()
        explicit_prefix = True

    key = _norm_region_key(raw)
    slug = _REGION_ALIASES.get(key)
    if slug is None:
        slug_candidate = key.replace("_", "-").replace(" ", "-")
        if explicit_prefix and _SLUG_RE.match(slug_candidate):
            slug = slug_candidate
        elif _SLUG_RE.match(key) and key in CANONICAL_REGIONS:
            slug = key
        else:
            raise ValueError(
                f"неизвестный регион {value!r}; укажите известный город/область "
                "(например Minsk, Vitebsk, Минск, Витебская область) или явный код вида r~slug"
            )

    display = CANONICAL_REGIONS.get(slug, slug)
    return slug, display


def extract_region_slug(url: str) -> str | None:
    """Return the region slug from a Kufar search URL, or None if no region is present."""
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    match = _PATH_REGION_RE.match(path)
    return match.group(1).lower() if match else None


def region_display_from_url(url: str) -> str | None:
    """Return a human-readable region name if the URL contains /l/r~<slug>."""
    slug = extract_region_slug(url)
    if not slug:
        return None
    return CANONICAL_REGIONS.get(slug, slug)


def build_search_url(
    query: str | None = None,
    region: str | None = None,
    *,
    base_url: str = BASE_URL,
    extra_params: dict[str, str] | None = None,
) -> str:
    """Build a canonical Kufar search URL using proper URL encoding.

    Examples:
      build_search_url("iphone13", "Vitebsk") -> "https://www.kufar.by/l/r~vitebsk?query=iphone13"
      build_search_url("RTX 3060", "Minsk")   -> "https://www.kufar.by/l/r~minsk?query=RTX+3060"
      build_search_url("iPhone 13", None)     -> "https://www.kufar.by/l?query=iPhone+13"
      build_search_url("", "Minsk")           -> "https://www.kufar.by/l/r~minsk"
    """
    parts = urlsplit(base_url.strip() or BASE_URL)
    scheme = parts.scheme or "https"
    netloc = parts.netloc or "www.kufar.by"

    if region is not None and str(region).strip():
        slug, _ = resolve_region(str(region))
        path = f"/l/r~{slug}"
    else:
        path = "/l"

    params: list[tuple[str, str]] = []
    cleaned_query = str(query).strip() if query is not None else ""
    if cleaned_query:
        params.append(("query", cleaned_query))
    if extra_params:
        for k, v in extra_params.items():
            if k and v is not None and str(v).strip():
                params.append((str(k), str(v).strip()))

    query_str = urlencode(params, encoding="utf-8")
    return urlunsplit((scheme, netloc, path, query_str, ""))
