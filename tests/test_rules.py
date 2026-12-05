"""rules.yaml loading and link normalization."""
from decimal import Decimal

import pytest

from core.rules import (
    describe_rule,
    format_problems,
    has_errors,
    load_rules,
    normalize_search_url,
    url_from_query,
)

FULL = """
rules:
  - id: test-1
    name: Test 1
    url: "https://www.kufar.by/l/r~minsk?query=rtx+3060&cnd=1"
    max_price_byn: 550
    min_price_byn: "100,5"
    require_words: [3060]
    exclude_words: [Ti, "чехл*"]
    include_without_price: no
    interval_minutes: 15
    enabled: true
    include_existing_on_first_scan: true
  - id: test-2
    query: rtx 3060
    enabled: false
"""


def _write(tmp_path, text, name="rules.yaml", encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return path


def _errors(problems):
    return [p for p in problems if p.is_error]


def test_full_rule_is_loaded_with_all_fields(tmp_path):
    rules, problems = load_rules(_write(tmp_path, FULL))
    assert problems == []
    first, second = rules
    assert first.id == "test-1" and first.name == "Test 1"
    assert first.search_url == "https://www.kufar.by/l/r~minsk?query=rtx+3060&cnd=1"
    assert first.max_price_byn == Decimal("550")
    assert first.min_price_byn == Decimal("100.5")
    assert first.require_words == ("3060",)
    assert first.exclude_words == ("Ti", "чехл*")
    assert first.include_without_price is False
    assert first.interval_minutes == 15
    assert first.include_existing_on_first_scan is True
    # the second rule uses the query shorthand and defaults
    assert second.search_url == "https://www.kufar.by/l?query=rtx+3060"
    assert second.enabled is False
    assert second.interval_minutes == 10
    assert second.name == "test-2"


def test_url_takes_priority_over_query_and_search_url_alias(tmp_path):
    text = """
rules:
  - id: a
    url: "https://www.kufar.by/l?query=one"
    query: two
  - id: b
    search_url: "https://www.kufar.by/l?query=three"
"""
    rules, problems = load_rules(_write(tmp_path, text))
    assert problems == []
    assert [r.search_url for r in rules] == [
        "https://www.kufar.by/l?query=one",
        "https://www.kufar.by/l?query=three",
    ]


def test_rule_without_source_is_an_error(tmp_path):
    rules, problems = load_rules(_write(tmp_path, "rules:\n  - id: x\n    name: X\n"))
    assert rules == []
    assert "url" in _errors(problems)[0].message


@pytest.mark.parametrize(
    "field, value, fragment",
    [
        ("interval_minutes", "2", "не меньше 5"),
        ("interval_minutes", "true", "целое число"),
        ("interval_minutes", "1.5", "целое число"),
        ("interval_minutes", "abc", "целое число"),
        ("max_price_byn", "0", "больше 0"),
        ("max_price_byn", "-5", "больше 0"),
        ("max_price_byn", "дорого", "число"),
        ("min_price_byn", "-1", "отрицательной"),
        ("exclude_words", "{a: b}", "список слов"),
        ("enabled", "maybe", "true или false"),
    ],
)
def test_invalid_field_rejects_only_that_rule(tmp_path, field, value, fragment):
    text = f"""
rules:
  - id: bad
    url: "https://www.kufar.by/l?query=x"
    {field}: {value}
  - id: good
    url: "https://www.kufar.by/l?query=y"
"""
    rules, problems = load_rules(_write(tmp_path, text))
    assert [r.id for r in rules] == ["good"]
    errors = _errors(problems)
    assert len(errors) == 1 and errors[0].rule_id == "bad"
    assert fragment in errors[0].message


def test_min_price_greater_than_max_is_an_error(tmp_path):
    text = "rules:\n  - id: r\n    query: x\n    min_price_byn: 500\n    max_price_byn: 100\n"
    rules, problems = load_rules(_write(tmp_path, text))
    assert rules == [] and "больше max_price_byn" in _errors(problems)[0].message


def test_duplicate_and_invalid_ids(tmp_path):
    text = """
rules:
  - id: same
    query: a
  - id: same
    query: b
  - id: "bad id!"
    query: c
"""
    rules, problems = load_rules(_write(tmp_path, text))
    assert [r.id for r in rules] == ["same"]
    messages = " ".join(p.message for p in _errors(problems))
    assert "повторяющийся" in messages and "id может содержать" in messages


def test_non_dict_entry_does_not_crash(tmp_path):
    rules, problems = load_rules(_write(tmp_path, "rules:\n  - just a string\n  - 42\n  - {id: ok, query: x}\n"))
    assert [r.id for r in rules] == ["ok"]
    assert len(_errors(problems)) == 2


def test_missing_id_gets_a_generated_one(tmp_path):
    rules, _ = load_rules(_write(tmp_path, "rules:\n  - query: iphone\n  - query: rtx\n"))
    assert [r.id for r in rules] == ["rule-1", "rule-2"]


def test_region_field_builds_region_aware_url_without_warning(tmp_path):
    rules, problems = load_rules(_write(tmp_path, "rules:\n  - id: r1\n    query: x\n    region: Minsk\n"))
    assert len(rules) == 1
    assert not problems
    assert rules[0].search_url == "https://www.kufar.by/l/r~minsk?query=x"
    assert rules[0].region == "Минск"


def test_file_level_problems(tmp_path):
    rules, problems = load_rules(tmp_path / "missing.yaml")
    assert rules == [] and has_errors(problems)

    rules, problems = load_rules(_write(tmp_path, "", "empty.yaml"))
    assert rules == [] and "пуст" in problems[0].message

    rules, problems = load_rules(_write(tmp_path, "rules: [\n  - id: x", "broken.yaml"))
    assert rules == [] and "YAML" in problems[0].message and "строка" in problems[0].message

    rules, problems = load_rules(_write(tmp_path, "rules: []\n", "norules.yaml"))
    assert rules == [] and not has_errors(problems)  # just a warning: nothing to do yet

    rules, problems = load_rules(_write(tmp_path, "rules: 5\n", "scalar.yaml"))
    assert rules == [] and has_errors(problems)


def test_top_level_list_and_single_rule_forms(tmp_path):
    rules, _ = load_rules(_write(tmp_path, "- id: a\n  query: x\n- id: b\n  query: y\n", "list.yaml"))
    assert [r.id for r in rules] == ["a", "b"]
    rules, _ = load_rules(_write(tmp_path, "id: solo\nquery: x\n", "single.yaml"))
    assert [r.id for r in rules] == ["solo"]


def test_utf8_with_bom_is_accepted(tmp_path):
    path = tmp_path / "bom.yaml"
    path.write_bytes("﻿rules:\n  - id: a\n    query: x\n    exclude_words: [чехол]\n".encode("utf-8"))
    rules, problems = load_rules(path)
    assert problems == [] and rules[0].exclude_words == ("чехол",)


def test_windows_1251_file_is_read_with_a_warning(tmp_path):
    text = 'rules:\n  - id: a\n    name: "Видеокарта"\n    query: x\n    exclude_words: ["чехол"]\n'
    rules, problems = load_rules(_write(tmp_path, text, "ansi.yaml", encoding="cp1251"))
    assert rules[0].name == "Видеокарта" and rules[0].exclude_words == ("чехол",)
    assert not has_errors(problems) and "Windows-1251" in problems[0].message


def test_undecodable_file_gives_a_clear_error(tmp_path):
    path = tmp_path / "bin.yaml"
    path.write_bytes(b"\x98\x81\x8d\x8f\x90")  # invalid in both UTF-8 and cp1251
    rules, problems = load_rules(path)
    assert rules == [] and "UTF-8" in problems[0].message


# ----- link normalization -------------------------------------------------
@pytest.mark.parametrize(
    "raw, expected",
    [
        ("https://www.kufar.by/l?query=iphone13", "https://www.kufar.by/l?query=iphone13"),
        ("https://www.kufar.by/l?query=rtx+3060", "https://www.kufar.by/l?query=rtx+3060"),
        ("https://www.kufar.by/l?query=rtx 3060", "https://www.kufar.by/l?query=rtx+3060"),
        ("  kufar.by/l?query=a b  ", "https://www.kufar.by/l?query=a+b"),
        ("http://kufar.by/l?query=x#frag", "https://www.kufar.by/l?query=x"),
        ("https://WWW.KUFAR.BY/l?query=X", "https://www.kufar.by/l?query=X"),
        ("https://www.kufar.by/l", "https://www.kufar.by/l"),
        # the user's own filters are kept byte for byte
        (
            "https://www.kufar.by/l/r~minsk/mobilnye-telefony?query=iphone13&cnd=1&prc=r%3A0%2C900",
            "https://www.kufar.by/l/r~minsk/mobilnye-telefony?query=iphone13&cnd=1&prc=r%3A0%2C900",
        ),
    ],
)
def test_normalize_search_url_accepts(raw, expected):
    url, warnings = normalize_search_url(raw)
    assert url == expected and warnings == []


def test_cursor_is_removed_with_a_warning():
    url, warnings = normalize_search_url("https://www.kufar.by/l?query=x&cursor=abc123&cnd=1")
    assert url == "https://www.kufar.by/l?query=x&cnd=1"
    assert len(warnings) == 1 and "cursor" in warnings[0]


def test_sort_other_than_newest_first_warns_but_newest_first_does_not():
    _, warnings = normalize_search_url("https://www.kufar.by/l?query=x&sort=prc.a")
    assert len(warnings) == 1 and "sort=prc.a" in warnings[0]
    url, warnings = normalize_search_url("https://www.kufar.by/l?query=x&sort=lst.d")
    assert url.endswith("sort=lst.d") and warnings == []


@pytest.mark.parametrize(
    "raw, fragment",
    [
        ("", "пуст"),
        ("   ", "пуст"),
        ("https://example.com/l?query=x", "kufar.by"),
        ("https://kufar.by.evil.example/l?query=x", "kufar.by"),
        ("https://www.kufar.by/item/1097124438", "одно объявление"),
        ("https://www.kufar.by/", "список объявлений"),
        ("https://www.kufar.by/search?query=x", "список объявлений"),
        ("ftp://www.kufar.by/l?query=x", "https"),
    ],
)
def test_normalize_search_url_rejects(raw, fragment):
    with pytest.raises(ValueError) as info:
        normalize_search_url(raw)
    assert fragment in str(info.value)


def test_url_from_query_quotes_special_characters():
    assert url_from_query(" rtx 3060 ") == "https://www.kufar.by/l?query=rtx+3060"
    assert url_from_query("кофемашина") == "https://www.kufar.by/l?query=%D0%BA%D0%BE%D1%84%D0%B5%D0%BC%D0%B0%D1%88%D0%B8%D0%BD%D0%B0"
    assert url_from_query("a&b=c") == "https://www.kufar.by/l?query=a%26b%3Dc"


def test_format_and_describe(tmp_path):
    rules, problems = load_rules(_write(tmp_path, FULL))
    lines = "\n".join(describe_rule(rules[0]))
    assert "Test 1" in lines and "550" in lines and "100.5" in lines and "Ti" in lines
    bad_rules, bad_problems = load_rules(_write(tmp_path, "rules:\n  - id: x\n", "bad.yaml"))
    text = format_problems(bad_problems)
    assert "Ошибка [x]" in text
