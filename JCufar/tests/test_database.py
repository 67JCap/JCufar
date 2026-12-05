"""Database: baseline, dedup, atomicity, maintenance, schema upgrades."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from core.database import SCHEMA_VERSION, Database, DatabaseError
from helpers import make_listing

T0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "data" / "k.db")
    yield database
    database.close()


def scan(db, listings, matched=None, when=T0, rule="r1", fingerprint="fp1", report_existing=False):
    matched_ids = {item.ad_id for item in listings} if matched is None else set(matched)
    return db.process_scan(rule, fingerprint, listings, matched_ids, when, report_existing)


def ids(listings):
    return [item.ad_id for item in listings]


def test_first_scan_is_a_baseline_and_remembers_every_ad(db):
    page = [make_listing(1), make_listing(2), make_listing(3, "Чехол")]
    reported, first, unseen = scan(db, page, matched={1, 2})
    assert reported == [] and first is True and unseen == 3
    assert db.count_seen("r1") == 3          # also the one that does not match the filters
    assert db.count_new_ads() == 0


def test_only_new_matching_ads_are_reported_once(db):
    page = [make_listing(1), make_listing(2), make_listing(3, "Чехол")]
    scan(db, page, matched={1, 2})

    page2 = [make_listing(10, "new good"), make_listing(11, "new bad")] + page
    reported, first, unseen = scan(db, page2, matched={1, 2, 10})
    assert ids(reported) == [10] and first is False and unseen == 2

    assert scan(db, page2, matched={1, 2, 10})[0] == []                 # nothing twice
    # a loosened filter must not dump the old ad that did not match before
    assert scan(db, page2, matched={1, 2, 10, 11, 3})[0] == []
    assert db.count_new_ads() == 1


def test_include_existing_on_first_scan_reports_matching_ads_only(db):
    page = [make_listing(1), make_listing(2, "Чехол")]
    reported, first, _ = scan(db, page, matched={1}, report_existing=True)
    assert first and ids(reported) == [1]
    assert db.count_new_ads() == 1


def test_changing_the_rule_url_starts_a_new_baseline_without_flooding(db):
    scan(db, [make_listing(1), make_listing(2)], fingerprint="url-A")
    scan(db, [make_listing(1), make_listing(5)], fingerprint="url-A")
    assert db.count_new_ads() == 1

    # the user pointed the rule at another search: its ads are NOT "new"
    reported, first, _ = scan(db, [make_listing(70), make_listing(71)], fingerprint="url-B")
    assert first is True and reported == []
    assert db.count_seen("r1") == 2          # the old baseline is forgotten
    assert db.count_new_ads() == 1           # what was already found stays
    assert ids(scan(db, [make_listing(72), make_listing(70)], fingerprint="url-B")[0]) == [72]


def test_rules_are_independent(db):
    scan(db, [make_listing(1)], rule="r1")
    scan(db, [make_listing(1)], rule="r2")
    a = scan(db, [make_listing(9), make_listing(1)], rule="r1")[0]
    b = scan(db, [make_listing(9), make_listing(1)], rule="r2")[0]
    assert ids(a) == ids(b) == [9]
    assert sorted(row["rule_id"] for row in db.get_new_ads()) == ["r1", "r2"]
    assert db.count_found("r1") == 1 and db.count_found("r2") == 1


def test_duplicates_inside_one_page_are_collapsed(db):
    scan(db, [make_listing(1)])
    reported, _, unseen = scan(db, [make_listing(1), make_listing(2), make_listing(2)])
    assert ids(reported) == [2] and unseen == 1


def test_a_failed_scan_changes_nothing(db):
    scan(db, [make_listing(1), make_listing(2)])
    broken = make_listing(3)
    object.__setattr__(broken, "title", None)   # violates NOT NULL -> the transaction must roll back
    with pytest.raises(sqlite3.IntegrityError):
        scan(db, [make_listing(1), make_listing(2), make_listing(4), broken])
    assert db.count_seen("r1") == 2             # ad 4 was NOT remembered without being reported
    assert db.count_new_ads() == 0
    # the next good scan reports ad 4 - nothing was lost
    assert ids(scan(db, [make_listing(1), make_listing(2), make_listing(4)])[0]) == [4]


def test_error_state_is_recorded_and_cleared_by_success(db):
    db.record_error("r1", "Куфар отказал в доступе", T0)
    state = db.rule_states()["r1"]
    assert state["last_error"] == "Куфар отказал в доступе" and state["last_ok_at"] is None

    # a rule that only ever failed has no baseline yet: the first success is the baseline
    _, first, _ = scan(db, [make_listing(1)])
    assert first is True
    state = db.rule_states()["r1"]
    assert state["last_error"] is None and state["last_ok_at"] and state["baseline_at"]


def test_error_recording_keeps_the_baseline(db):
    scan(db, [make_listing(1)], when=T0)
    db.record_error("r1", "timeout", T0 + timedelta(minutes=5))
    state = db.rule_states()["r1"]
    assert state["last_error"] == "timeout" and state["fingerprint"] == "fp1"
    assert scan(db, [make_listing(1)])[1] is False   # still not a first scan


def test_long_error_messages_are_cut(db):
    db.record_error("r1", "x" * 5000, T0)
    assert len(db.rule_states()["r1"]["last_error"]) == 500


def test_new_ads_are_returned_newest_first(db):
    scan(db, [make_listing(1)], when=T0)
    a = make_listing(2, published_at=datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc))
    scan(db, [make_listing(1), a], when=T0 + timedelta(hours=1))
    b = make_listing(3, published_at=datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc))
    c = make_listing(4, published_at=datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc))
    scan(db, [make_listing(1), a, b, c], when=T0 + timedelta(hours=2))
    assert [row["ad_id"] for row in db.get_new_ads()] == [4, 3, 2]
    assert [row["ad_id"] for row in db.get_new_ads(limit=2)] == [4, 3]


def test_ad_fields_are_stored_completely(db):
    scan(db, [make_listing(1)])
    item = make_listing(2, "iPhone 13 Pro", 79000, "Минск, Ленинский", details="Б/у · 128 ГБ", description="d")
    scan(db, [make_listing(1), item], when=T0 + timedelta(minutes=10))
    row = db.get_new_ads()[0]
    assert row["title"] == "iPhone 13 Pro" and row["price_minor"] == 79000
    assert row["region"] == "Минск, Ленинский" and row["details"] == "Б/у · 128 ГБ"
    assert row["url"] == "https://www.kufar.by/item/2" and row["description"] == "d"
    assert row["published_at"].startswith("2026-11-28T10:00:00")
    assert row["found_at"].startswith("2026-11-28T12:10:00")


def test_prune_forgets_old_records_only(db):
    scan(db, [make_listing(1)], when=T0 - timedelta(days=61))        # last seen long ago
    scan(db, [make_listing(1), make_listing(2)], when=T0 - timedelta(days=130))  # reported 130 days ago
    scan(db, [make_listing(5)], rule="r2", when=T0)                  # fresh
    seen, found = db.prune(T0)
    assert seen >= 1 and found == 1
    assert db.count_seen("r2") == 1


def test_ads_that_stay_on_the_page_are_never_pruned(db):
    scan(db, [make_listing(1)], when=T0 - timedelta(days=200))
    scan(db, [make_listing(1)], when=T0 - timedelta(days=1))          # still on the page yesterday
    assert db.prune(T0)[0] == 0
    assert db.count_seen("r1") == 1


def test_reset_wipes_records_but_keeps_schema(db):
    scan(db, [make_listing(1)])
    scan(db, [make_listing(1), make_listing(2)])
    db.reset()
    assert db.count_new_ads() == 0 and db.count_seen("r1") == 0 and db.rule_states() == {}
    scan(db, [make_listing(1)])


def test_database_survives_reopening(tmp_path):
    path = tmp_path / "k.db"
    first = Database(path)
    scan(first, [make_listing(1)])
    first.close()
    second = Database(path)
    try:
        assert second.count_seen("r1") == 1
        assert scan(second, [make_listing(1), make_listing(2)])[1] is False
    finally:
        second.close()


def test_old_schema_is_archived_and_replaced(tmp_path):
    path = tmp_path / "data" / "k.db"
    path.parent.mkdir()
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
    old.execute("INSERT INTO schema_version VALUES (1)")
    old.execute("CREATE TABLE seen_ads (rule_id TEXT, ad_id INTEGER, first_seen_at TEXT)")
    old.execute("INSERT INTO seen_ads VALUES ('r1', 1, 'x')")
    old.commit()
    old.close()

    database = Database(path)
    try:
        assert (tmp_path / "data" / "k.v1.bak").exists()
        assert database.count_seen("r1") == 0 and database.count_new_ads() == 0
        version = database._conn.execute("SELECT version FROM schema_version").fetchone()[0]
        assert version == SCHEMA_VERSION
    finally:
        database.close()


def test_newer_schema_is_refused(tmp_path):
    path = tmp_path / "k.db"
    newer = sqlite3.connect(path)
    newer.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
    newer.execute("INSERT INTO schema_version VALUES (99)")
    newer.commit()
    newer.close()
    with pytest.raises(DatabaseError, match="более новой"):
        Database(path)
