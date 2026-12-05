"""new_listings.txt: encoding, line endings, ordering, atomic replace."""
import os
import time
from datetime import datetime, timezone

import pytest

import output.text_file as text_file
from output.text_file import MAX_ENTRIES, ExportError, TextFileExporter, format_local, format_price

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def entry(n, title="iPhone 13", **kw):
    data = dict(
        ad_id=n, title=title, price_minor=65000, region="Минск, Ленинский",
        url=f"https://www.kufar.by/item/{n}", details="Б/у · 128 ГБ", description=None,
        published_at="2026-11-28T09:53:20+00:00", found_at=f"2026-11-28T10:{n % 60:02d}:00+00:00",
        rules=["iPhone 13"],
    )
    data.update(kw)
    return data


@pytest.fixture
def exporter(tmp_path):
    return TextFileExporter(tmp_path, sleep=lambda _s: None, now=lambda: NOW)


def test_file_is_utf8_with_bom_and_crlf(exporter):
    exporter.write([entry(1, "Телефон iPhone 13"), entry(2)])
    raw = exporter.target.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                    # BOM: old Notepad detects UTF-8
    assert b"\n" not in raw.replace(b"\r\n", b"")             # CRLF only, no bare LF
    text = raw.decode("utf-8-sig")
    assert "Телефон iPhone 13" in text and "Минск, Ленинский" in text
    assert "https://www.kufar.by/item/1" in text


def test_entry_layout(exporter):
    exporter.write([entry(1, description="Хорошее состояние")])
    text = exporter.target.read_text(encoding="utf-8-sig")
    for expected in (
        "Новые объявления Куфар (JCufar)",
        "[1] iPhone 13",
        "Цена:          650 BYN",
        "Регион:        Минск, Ленинский",
        "Детали:        Б/у · 128 ГБ",
        "Ссылка:        https://www.kufar.by/item/1",
        "Правила:       iPhone 13",
        "Описание:      Хорошее состояние",
    ):
        assert expected in text, expected


def test_newest_first_by_found_time_then_publication_time(exporter):
    a = entry(1, "A", found_at="2026-11-28T10:00:00+00:00", published_at="2026-11-28T08:00:00+00:00")
    b = entry(2, "B", found_at="2026-11-28T11:00:00+00:00", published_at="2026-11-28T07:00:00+00:00")
    c = entry(3, "C", found_at="2026-11-28T11:00:00+00:00", published_at="2026-11-28T09:00:00+00:00")
    exporter.write([a, b, c])
    text = exporter.target.read_text(encoding="utf-8-sig")
    assert text.index("[1] C") < text.index("[2] B") < text.index("[3] A")


def test_empty_list_is_explained(exporter):
    exporter.write([])
    assert "Пока нет новых объявлений." in exporter.target.read_text(encoding="utf-8-sig")


def test_missing_values_are_shown_as_not_specified(exporter):
    exporter.write([entry(1, region=None, details=None, price_minor=None, published_at=None, rules=[])])
    text = exporter.target.read_text(encoding="utf-8-sig")
    assert "Цена:          не указана (договорная)" in text
    assert "Регион:        не указано" in text
    assert "Детали" not in text
    assert "Опубликовано:  не указано" in text and "Правила:       не указано" in text


def test_only_the_newest_entries_are_listed(exporter):
    many = [entry(n, f"Ad {n}", found_at=f"2026-11-28T10:00:{n % 60:02d}+00:00") for n in range(MAX_ENTRIES + 20)]
    exporter.write(many)
    text = exporter.target.read_text(encoding="utf-8-sig")
    assert f"в списке: {MAX_ENTRIES}" in text
    assert text.count("Ссылка:") == MAX_ENTRIES


def test_several_rules_are_listed_together(exporter):
    exporter.write([entry(1, rules=["iPhone 13", "Все айфоны"])])
    assert "Правила:       iPhone 13, Все айфоны" in exporter.target.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize(
    "minor, expected",
    [
        (65000, "650 BYN"), (200, "2 BYN"), (150, "1,50 BYN"), (120050, "1 200,50 BYN"),
        (100, "1 BYN"), (123456789, "1 234 567,89 BYN"),
        (None, "не указана (договорная)"), (0, "не указана (договорная)"),
    ],
)
def test_format_price(minor, expected):
    assert format_price(minor) == expected


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs tzset (POSIX)")
def test_times_are_shown_in_local_time(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Minsk")
    time.tzset()
    try:
        assert format_local("2026-11-28T09:53:20Z") == "28.11.2026 12:53"
        assert format_local("2026-11-28T09:53:20+00:00") == "28.11.2026 12:53"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_format_local_edge_cases():
    assert format_local(None) == "не указано"
    assert format_local("") == "не указано"
    assert format_local("not a date") == "not a date"


def test_replace_is_retried_while_the_file_is_busy(exporter, monkeypatch):
    real_replace, calls = os.replace, {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("file is in use")   # what Windows says while an AV scanner holds it
        return real_replace(src, dst)

    monkeypatch.setattr(text_file.os, "replace", flaky_replace)
    exporter.write([entry(1)])
    assert calls["n"] == 3 and exporter.target.exists() and not exporter.tmp.exists()


def test_busy_file_gives_a_clear_error_and_keeps_the_old_content(exporter, monkeypatch):
    exporter.write([entry(1, "OLD CONTENT")])

    def always_busy(src, dst):
        raise PermissionError("file is in use")

    monkeypatch.setattr(text_file.os, "replace", always_busy)
    with pytest.raises(ExportError, match="занят"):
        exporter.write([entry(2, "NEW CONTENT")])
    monkeypatch.undo()
    assert "OLD CONTENT" in exporter.target.read_text(encoding="utf-8-sig")
    assert not exporter.tmp.exists()


def test_unwritable_location_gives_export_error(tmp_path):
    blocked = TextFileExporter(tmp_path / "does-not-exist")
    with pytest.raises(ExportError):
        blocked.write([entry(1)])
