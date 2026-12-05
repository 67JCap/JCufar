"""Region mapping and region-aware URL builder tests."""
from pathlib import Path

import pytest

from core.regions import build_search_url, extract_region_slug, resolve_region
from core.rules import has_errors, load_rules


def test_required_examples_url_generation():
    assert build_search_url("iphone13", "Vitebsk") == "https://www.kufar.by/l/r~vitebsk?query=iphone13"
    assert build_search_url("iPhone 13", "Vitebsk") == "https://www.kufar.by/l/r~vitebsk?query=iPhone+13"
    assert build_search_url("RTX 3060", "Minsk") == "https://www.kufar.by/l/r~minsk?query=RTX+3060"
    assert build_search_url("iPhone 13", None) == "https://www.kufar.by/l?query=iPhone+13"
    assert build_search_url("iPhone 13", "") == "https://www.kufar.by/l?query=iPhone+13"


def test_url_encoding_special_characters_and_cyrillic():
    # Plus sign must be %2B, spaces become +, hyphens kept
    assert build_search_url("C++ & Python-3", "Минск") == (
        "https://www.kufar.by/l/r~minsk?query=C%2B%2B+%26+Python-3"
    )
    cyr = build_search_url("айфон 13 про", "Витебск")
    assert cyr.startswith("https://www.kufar.by/l/r~vitebsk?query=")
    assert "%D0%B0%D0%B9%D1%84%D0%BE%D0%BD" in cyr


def test_empty_query_with_and_without_region():
    assert build_search_url("", "Vitebsk") == "https://www.kufar.by/l/r~vitebsk"
    assert build_search_url(None, "Minsk") == "https://www.kufar.by/l/r~minsk"
    assert build_search_url("", None) == "https://www.kufar.by/l"


def test_region_aliases_and_oblasts():
    assert resolve_region("Мінск") == ("minsk", "Минск")
    assert resolve_region("Віцебск") == ("vitebsk", "Витебск")
    assert resolve_region("Минская область") == ("minskaya-obl", "Минская область")
    assert resolve_region("Віцебская вобласць") == ("vitebskaya-obl", "Витебская область")
    assert resolve_region("r~baranovichi") == ("baranovichi", "Барановичи")


def test_unknown_region_raises_value_error():
    with pytest.raises(ValueError, match="неизвестный регион"):
        resolve_region("Atlantis")


def test_extract_region_slug_from_url():
    assert extract_region_slug("https://www.kufar.by/l/r~vitebsk?query=iphone13") == "vitebsk"
    assert extract_region_slug("https://www.kufar.by/l?query=iphone13") is None


def test_multi_region_rule_expands_into_separate_region_targets(tmp_path: Path):
    rules_file = tmp_path / "rules.yaml"
    rules_file.write_text(
        """
rules:
  - id: iphone13
    name: "iPhone 13"
    query: "iPhone 13"
    regions: ["Minsk", "Vitebsk"]
    max_price_byn: 900
""",
        encoding="utf-8",
    )
    rules, problems = load_rules(rules_file)
    assert not has_errors(problems)
    assert len(rules) == 2
    assert [(r.id, r.region, r.search_url) for r in rules] == [
        ("iphone13__minsk", "Минск", "https://www.kufar.by/l/r~minsk?query=iPhone+13"),
        ("iphone13__vitebsk", "Витебск", "https://www.kufar.by/l/r~vitebsk?query=iPhone+13"),
    ]
    assert rules[0].fingerprint != rules[1].fingerprint
