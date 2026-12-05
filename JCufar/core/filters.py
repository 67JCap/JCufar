"""Local listing filters.

Matching is done on whole tokens of the title (and optionally description):
  * Unicode-aware (NFKC), case-insensitive, "ё" is treated as "е";
  * Latin, Cyrillic (Russian and Belarusian including "і", "ў") and digits are kept;
  * Belarusian/Ukrainian apostrophes between letters ("камп'ютар") are normalized;
  * letters and digits are split apart, so "iphone13" == "iPhone 13" == "IPHONE-13",
    "RTX3060" == "RTX 3060" == "rtx-3060" and "3060Ti" == "3060 Ti";
  * common cross-script equivalents (e.g. "айфон" <-> "iphone") are supported;
  * a trailing "*" in a rule word means "any ending": "чехл*" matches
    "чехлы", "чехла", "чехлов" (the star applies to the last token);
  * supports require_words (AND), any_words (OR), exclude_words (NOT),
    and optional require_regex / exclude_regex.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable

from core.models import Listing, Rule

_APOSTROPHE_BETWEEN_LETTERS_RE = re.compile(r"(?<=[^\W\d_])['’ʼ`](?=[^\W\d_])")
_TOKEN_RE = re.compile(r"[^\W\d_]+|\d+")

# Safe cross-script equivalents for popular electronics terms (canonical -> aliases)
_EQUIVALENT_GROUPS: tuple[tuple[str, ...], ...] = (
    ("iphone", "айфон", "айфона", "айфоны"),
    ("ipad", "айпад"),
    ("macbook", "макбук"),
    ("samsung", "самсунг"),
    ("xiaomi", "сяоми", "ксиаоми"),
    ("rtx", "ртх"),
    ("gtx", "гтх"),
)
_ALIAS_TO_CANONICAL: dict[str, str] = {
    alias: group[0]
    for group in _EQUIVALENT_GROUPS
    for alias in group
}


def normalize_text(text: str) -> str:
    """Unicode NFKC, lowercase, trim, ё->е, strip apostrophes inside words."""
    norm = unicodedata.normalize("NFKC", str(text or "")).strip().lower().replace("ё", "е")
    return _APOSTROPHE_BETWEEN_LETTERS_RE.sub("", norm)


def tokenize(text: str) -> list[str]:
    """Split text into letter-runs and digit-runs."""
    return _TOKEN_RE.findall(normalize_text(text))


def _canonical_token(token: str) -> str:
    return _ALIAS_TO_CANONICAL.get(token, token)


@dataclass(frozen=True)
class WordPattern:
    tokens: tuple[str, ...]
    prefix: bool = False  # last token matches as a prefix ("чехл*")


@lru_cache(maxsize=2048)
def compile_pattern(text: str) -> WordPattern | None:
    raw = text.strip()
    prefix = raw.endswith("*")
    tokens = tokenize(raw.rstrip("*"))
    if not tokens:
        return None
    return WordPattern(tuple(tokens), prefix)


@lru_cache(maxsize=512)
def compile_regex(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE | re.UNICODE)


def pattern_matches(pattern: WordPattern, title_tokens: list[str], title_set: set[str]) -> bool:
    """True when all pattern tokens occur in the text (order is not important)."""
    canon_set = {_canonical_token(t) for t in title_set}
    for token in pattern.tokens[:-1]:
        if token not in title_set and _canonical_token(token) not in canon_set:
            return False
    last = pattern.tokens[-1]
    if last in title_set:
        return True
    if not pattern.prefix and _canonical_token(last) in canon_set:
        return True
    if pattern.prefix:
        return any(tok.startswith(last) for tok in title_tokens)
    return False


def matches_rule(listing: Listing, rule: Rule) -> bool:
    """Apply the rule's local filters (price, required/any/excluded words, regexes)."""
    if not rule.enabled:
        return False

    # Price. "No price" (0 / missing) usually means "negotiable".
    price = listing.price_minor
    has_price_limits = rule.max_price_byn is not None or rule.min_price_byn is not None
    if price is None or price <= 0:
        if has_price_limits and not rule.include_without_price:
            return False
    else:
        if rule.max_price_byn is not None and price > int(rule.max_price_byn * 100):
            return False
        if rule.min_price_byn is not None and price < int(rule.min_price_byn * 100):
            return False

    text = listing.title
    if rule.match_in_description and listing.description:
        text = f"{listing.title}\n{listing.description}"

    tokens = tokenize(text)
    token_set = set(tokens)

    for word in rule.require_words:
        pattern = compile_pattern(word)
        if pattern is not None and not pattern_matches(pattern, tokens, token_set):
            return False

    if rule.any_words:
        compiled = [compile_pattern(w) for w in rule.any_words]
        valid = [p for p in compiled if p is not None]
        if valid and not any(pattern_matches(p, tokens, token_set) for p in valid):
            return False

    for word in rule.exclude_words:
        pattern = compile_pattern(word)
        if pattern is not None and pattern_matches(pattern, tokens, token_set):
            return False

    norm_text = normalize_text(text)
    for rx in rule.require_regex:
        if not compile_regex(rx).search(norm_text):
            return False

    for rx in rule.exclude_regex:
        if compile_regex(rx).search(norm_text):
            return False

    return True


def filter_listings(listings: Iterable[Listing], rule: Rule) -> list[Listing]:
    """Keep listings that match the rule."""
    return [item for item in listings if matches_rule(item, rule)]
