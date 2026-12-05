"""Filter tests: tokenizer (the old one silently dropped Cyrillic), prices, words."""
from decimal import Decimal

from core.filters import compile_pattern, filter_listings, matches_rule, normalize_text, tokenize
from helpers import make_listing, make_rule


def test_tokenize_keeps_cyrillic_latin_and_digits():
    assert tokenize("Видеокарта RTX3060 Ti 12ГБ") == ["видеокарта", "rtx", "3060", "ti", "12", "гб"]


def test_tokenize_yo_is_e_and_case_is_ignored():
    assert normalize_text("  ЁЛКА ") == "елка"
    assert tokenize("Ёлка") == tokenize("елка")


def test_tokenize_empty_and_punctuation():
    assert tokenize("") == []
    assert tokenize(" ... --- ") == []


def test_compact_and_spaced_names_are_equal():
    assert tokenize("iphone13") == tokenize("iPhone 13")
    assert tokenize("RTX3060") == tokenize("rtx 3060")


def test_require_words_all_must_match():
    rule = make_rule(require_words=("iphone", "13"))
    assert matches_rule(make_listing(title="IPhone13 128gb"), rule)
    assert matches_rule(make_listing(title="iPhone 13 Pro"), rule)
    assert not matches_rule(make_listing(title="iPhone 12"), rule)


def test_require_multiword_phrase_matches_in_any_order():
    rule = make_rule(require_words=("rtx 3060",))
    assert matches_rule(make_listing(title="Видеокарта RTX3060 12GB"), rule)
    assert matches_rule(make_listing(title="3060 RTX"), rule)
    assert not matches_rule(make_listing(title="RTX 3070"), rule)


def test_exclude_words_any_match_rejects():
    rule = make_rule(exclude_words=("ti", "ноутбук"))
    assert matches_rule(make_listing(title="RTX 3060 12GB"), rule)
    assert not matches_rule(make_listing(title="RTX 3060Ti"), rule)
    assert not matches_rule(make_listing(title="Ноутбук с RTX 3060"), rule)


def test_exclude_is_whole_token_not_substring():
    rule = make_rule(exclude_words=("ti",))
    # "ti" appears inside "Edition" and "Limited", but never as a separate word
    assert matches_rule(make_listing(title="RTX 3060 Gaming OC Edition Limited"), rule)


def test_prefix_star_covers_all_endings():
    rule = make_rule(exclude_words=("чехл*",))
    for title in ("Чехлы на iPhone 13", "чехла для iphone", "Чехлов набор"):
        assert not matches_rule(make_listing(title=title), rule), title
    assert matches_rule(make_listing(title="iPhone 13 128gb"), rule)


def test_prefix_star_is_exact_about_the_stem():
    # "чехол*" does not match "чехлы" (different stem) - both words are needed in rules
    rule = make_rule(exclude_words=("чехол*",))
    assert not matches_rule(make_listing(title="Чехол на iPhone"), rule)
    assert matches_rule(make_listing(title="Чехлы на iPhone"), rule)


def test_max_price_boundary():
    rule = make_rule(max_price_byn=Decimal("550"))
    assert matches_rule(make_listing(price_minor=55000), rule)
    assert not matches_rule(make_listing(price_minor=55001), rule)


def test_min_price_boundary():
    rule = make_rule(min_price_byn=Decimal("100"))
    assert matches_rule(make_listing(price_minor=10000), rule)
    assert not matches_rule(make_listing(price_minor=9999), rule)


def test_fractional_limit():
    rule = make_rule(max_price_byn=Decimal("99.50"))
    assert matches_rule(make_listing(price_minor=9950), rule)
    assert not matches_rule(make_listing(price_minor=9951), rule)


def test_missing_price_included_by_default_and_skippable():
    no_price = make_listing(price_minor=None)
    assert matches_rule(no_price, make_rule(max_price_byn=Decimal("500")))
    assert not matches_rule(no_price, make_rule(max_price_byn=Decimal("500"), include_without_price=False))
    # without any price limit the flag is irrelevant
    assert matches_rule(no_price, make_rule(include_without_price=False))


def test_disabled_rule_matches_nothing():
    assert not matches_rule(make_listing(), make_rule(enabled=False))


def test_filter_listings_keeps_order():
    rule = make_rule(exclude_words=("чехол*",))
    items = [
        make_listing(1, "iPhone 13"),
        make_listing(2, "Чехол iPhone 13"),
        make_listing(3, "iPhone 13 Pro"),
    ]
    assert [i.ad_id for i in filter_listings(items, rule)] == [1, 3]


def test_blank_words_are_ignored():
    assert compile_pattern("   ") is None
    assert compile_pattern("***") is None
    assert matches_rule(make_listing(), make_rule(require_words=("  ",), exclude_words=("*",)))
