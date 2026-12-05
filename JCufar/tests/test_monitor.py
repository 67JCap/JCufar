"""Monitor loop with a fake source and a fake clock: no real sleeping, no network."""
import logging
import os
import random
import signal
import sys
from datetime import datetime, timedelta, timezone

import pytest

from core.control import lock_path, stop_flag_path
from core.database import Database
from core.instance_lock import InstanceLock, is_locked
from core.monitor import (
    BLOCKED_MIN_BACKOFF_MINUTES,
    EXIT_ALREADY_RUNNING,
    EXIT_CONFIG,
    EXIT_FAILURE,
    EXIT_OK,
    MAX_DESCRIPTIONS_PER_SCAN,
    PAUSE_BETWEEN_FETCHES,
    Monitor,
)
from helpers import RULES_YAML, make_listing
from output.base import Exporter
from output.text_file import ExportError, TextFileExporter
from sources.base import BlockedError, Source, SourceError

T0 = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
START = 1000.0

TWO_RULES = RULES_YAML + """\
  - id: rtx3060
    name: "RTX 3060"
    url: "https://www.kufar.by/l?query=rtx+3060"
    interval_minutes: 10
"""


class FakeClock:
    def __init__(self):
        self.t = START
        self.hooks = []  # called after every sleep

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        assert seconds >= 0
        self.t += seconds
        for hook in list(self.hooks):
            hook(self)

    def now(self):
        return T0 + timedelta(seconds=self.t - START)


class FakeSource(Source):
    """Answers from a script (the last answer repeats) and records (rule id, time) of every call.

    Also plays the role of a source that can read ad descriptions: `descriptions`
    maps an item URL to its full text; `description_error` (if given) makes every
    description request fail with it.
    """

    def __init__(self, clock, responses, on_call=None, descriptions=None, description_error=None):
        self.clock = clock
        self.responses = list(responses)
        self.calls = []
        self.on_call = on_call
        self.descriptions = dict(descriptions or {})
        self.description_error = description_error
        self.description_calls = []  # (url, time) of every fetch_description

    def fetch(self, rule):
        self.calls.append((rule.id, self.clock.t))
        n = len(self.calls)
        if self.on_call:
            self.on_call(n)
        response = self.responses[min(n - 1, len(self.responses) - 1)]
        if isinstance(response, Exception):
            raise response
        return list(response)

    def fetch_description(self, url):
        self.description_calls.append((url, self.clock.t))
        if self.description_error is not None:
            raise self.description_error
        return self.descriptions.get(url)

    @property
    def times(self):
        return [t for _, t in self.calls]


class Env:
    def __init__(self, root, rules_text=RULES_YAML):
        self.root = root
        self.clock = FakeClock()
        self.rules_path = root / "rules.yaml"
        self.rules_path.write_text(rules_text, encoding="utf-8")
        self.output = []
        self.monitor = None
        self.source = None

    def build(self, responses, on_call=None, exporter=None, descriptions=None, description_error=None):
        self.source = FakeSource(self.clock, responses, on_call, descriptions, description_error)
        exporter = exporter or TextFileExporter(self.root, sleep=self.clock.sleep, now=self.clock.now)
        self.monitor = Monitor(
            self.root,
            rules_path=self.rules_path,
            source=self.source,
            exporter=exporter,
            sleep=self.clock.sleep,
            monotonic=self.clock.monotonic,
            now=self.clock.now,
            rng=random.Random(7),
            out=self.output.append,
        )
        return self.monitor

    def stop_after(self, n):
        return lambda call_number: self.monitor.request_stop() if call_number >= n else None

    def db(self):
        return Database(self.root / "data" / "jcufar.db")

    def listing_file(self):
        return (self.root / "new_listings.txt").read_text(encoding="utf-8-sig")


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


BASE = [make_listing(1, "iPhone 13 128gb"), make_listing(2, "iPhone 13 Pro")]


# ----- the main promise: find NEW ads ---------------------------------------
def test_baseline_then_new_matching_ad_is_reported(env):
    new = make_listing(3, "iPhone 13 срочно", 52000, "Минск, Ленинский")
    case = make_listing(4, "Чехол на iPhone 13", 500)          # excluded word
    too_dear = make_listing(5, "iPhone 13 Pro Max", 250000)    # above max_price_byn 1000
    pages = [BASE, BASE, [case, too_dear, new] + BASE]
    mon = env.build(pages, on_call=lambda n: env.monitor.request_stop() if n == 3 else None)

    assert mon.run() == EXIT_OK
    assert len(env.source.calls) == 3

    db = env.db()
    try:
        assert [row["ad_id"] for row in db.get_new_ads()] == [3]
        assert db.count_seen("iphone13") == 5       # everything on the page is remembered
    finally:
        db.close()

    text = env.listing_file()
    assert "iPhone 13 срочно" in text and "https://www.kufar.by/item/3" in text
    assert "520 BYN" in text and "Минск, Ленинский" in text
    assert "Чехол на" not in text and "Pro Max" not in text
    assert "Правила:       iPhone 13" in text


def test_first_scan_reports_nothing_but_creates_the_file(env, caplog):
    caplog.set_level(logging.INFO, logger="jcufar")
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop())
    assert mon.run() == EXIT_OK
    assert "Пока нет новых объявлений." in env.listing_file()
    assert "первая проверка" in caplog.text


def test_new_ads_are_logged_with_their_link(env, caplog):
    caplog.set_level(logging.INFO, logger="jcufar")
    mon = env.build([BASE, BASE + [make_listing(8, "iPhone 13 новый", 90000)]],
                    on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    assert "НОВОЕ: iPhone 13 новый | 900 BYN" in caplog.text
    assert "https://www.kufar.by/item/8" in caplog.text


def test_include_existing_on_first_scan(env):
    env.rules_path.write_text(RULES_YAML + "    include_existing_on_first_scan: true\n", encoding="utf-8")
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop())
    mon.run()
    assert "iPhone 13 128gb" in env.listing_file()


def test_restart_does_not_repeat_old_ads(env):
    page2 = BASE + [make_listing(3, "iPhone 13 третий", 40000)]
    env.build([BASE, page2], on_call=lambda n: env.monitor.request_stop() if n == 2 else None).run()
    env.clock.t += 3600
    env.build([page2], on_call=lambda n: env.monitor.request_stop()).run()   # a new process, same database
    db = env.db()
    try:
        assert [row["ad_id"] for row in db.get_new_ads()] == [3]            # still exactly one
    finally:
        db.close()


def test_url_change_in_rules_starts_a_fresh_baseline(env):
    def edit_url(clock):
        if clock.t >= START + 100 and "query=iphone13" in env.rules_path.read_text(encoding="utf-8"):
            env.rules_path.write_text(
                RULES_YAML.replace("query=iphone13", "query=iphone+13+pro"), encoding="utf-8"
            )

    env.clock.hooks.append(edit_url)
    other_search = [make_listing(50, "iPhone 13 Pro 256"), make_listing(51, "iPhone 13 Pro 128")]
    pages = [BASE, other_search, other_search + [make_listing(52, "iPhone 13 Pro новый", 70000)]]
    mon = env.build(pages, on_call=lambda n: env.monitor.request_stop() if n == 3 else None)
    mon.run()
    assert len(env.source.calls) == 3
    assert env.source.times[1] < START + 200            # the edited rule was checked right away
    db = env.db()
    try:
        assert [row["ad_id"] for row in db.get_new_ads()] == [52]   # the other search was NOT dumped as new
    finally:
        db.close()


# ----- politeness, scheduling ------------------------------------------------
def test_interval_is_respected_with_jitter(env):
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop() if n == 4 else None)
    mon.run()
    gaps = [b - a for a, b in zip(env.source.times, env.source.times[1:])]
    assert len(gaps) == 3
    assert all(600 * 0.9 <= gap <= 600 * 1.1 + 1.5 for gap in gaps), gaps
    assert len({round(g) for g in gaps}) > 1             # jitter: the gaps are not all equal


def test_pause_between_requests_of_different_rules(env):
    env.rules_path.write_text(TWO_RULES, encoding="utf-8")
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    ids = [rid for rid, _ in env.source.calls]
    assert sorted(ids) == ["iphone13", "rtx3060"]
    gap = env.source.times[1] - env.source.times[0]
    low, high = PAUSE_BETWEEN_FETCHES
    assert low >= 5 and low <= gap <= high + 1.0


def test_politeness_constants_are_not_reckless():
    assert PAUSE_BETWEEN_FETCHES[0] >= 5.0
    assert BLOCKED_MIN_BACKOFF_MINUTES >= 30


def test_disabled_rules_are_not_requested(env):
    env.rules_path.write_text(TWO_RULES + "    enabled: false\n", encoding="utf-8")   # disables rtx3060
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    assert {rid for rid, _ in env.source.calls} == {"iphone13"}
    assert len(env.source.calls) == 2


# ----- failures --------------------------------------------------------------
def test_errors_back_off_and_recover(env, caplog):
    caplog.set_level(logging.INFO, logger="jcufar")
    boom = SourceError("Ошибка сети: ConnectError")
    mon = env.build([boom, boom, boom, BASE, BASE], on_call=lambda n: env.monitor.request_stop() if n == 5 else None)
    assert mon.run() == EXIT_OK
    gaps = [b - a for a, b in zip(env.source.times, env.source.times[1:])]
    assert 60 <= gaps[0] <= 62 and 120 <= gaps[1] <= 122 and 240 <= gaps[2] <= 242, gaps   # 1, 2, 4 minutes
    assert 540 <= gaps[3] <= 662                                                              # back to normal
    assert "Повторю через 1 мин" in caplog.text and "Повторю через 4 мин" in caplog.text


def test_blocked_waits_at_least_thirty_minutes(env):
    mon = env.build([BlockedError("HTTP 429"), BASE], on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    assert env.source.times[1] - env.source.times[0] >= 30 * 60


def test_one_failing_rule_does_not_stop_the_others(env):
    env.rules_path.write_text(TWO_RULES, encoding="utf-8")

    class Mixed(FakeSource):
        def fetch(self, rule):
            if rule.id == "iphone13":
                self.calls.append((rule.id, self.clock.t))
                raise SourceError("сайт недоступен")
            return super().fetch(rule)

    mon = env.build([BASE])
    env.source = Mixed(env.clock, [BASE], on_call=lambda n: env.monitor.request_stop())
    mon.source = env.source
    assert mon.run() == EXIT_OK
    assert {rid for rid, _ in env.source.calls} == {"iphone13", "rtx3060"}


def test_unexpected_exception_does_not_kill_the_loop(env):
    bug = ValueError("parser bug")
    mon = env.build([bug, bug, BASE], on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    assert mon.run() == EXIT_OK
    assert len(env.source.calls) == 2                     # it came back for another try after the first bug
    db = env.db()
    try:
        assert "ValueError" in db.rule_states()["iphone13"]["last_error"]
    finally:
        db.close()


def test_last_error_is_saved_for_status_and_cleared_on_success(env):
    mon = env.build([SourceError("Таймаут"), BASE], on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    db = env.db()
    try:
        state = db.rule_states()["iphone13"]
        assert state["last_error"] is None and state["last_ok_at"]
    finally:
        db.close()


def test_almost_all_new_page_warns_about_possible_overflow(env, caplog):
    caplog.set_level(logging.INFO, logger="jcufar")
    page1 = [make_listing(n, f"iPhone 13 #{n}") for n in range(1, 13)]
    page2 = [make_listing(n, f"iPhone 13 #{n}") for n in range(100, 112)]
    mon = env.build([page1, page2], on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    assert "почти вся страница новая" in caplog.text


# ----- stopping ----------------------------------------------------------------
def test_stop_flag_stops_the_loop_within_a_second(env):
    def drop_flag(clock):
        if clock.t >= START + 5:
            stop_flag_path(env.root).write_text("stop")

    env.clock.hooks.append(drop_flag)
    mon = env.build([BASE])
    assert mon.run() == EXIT_OK
    assert len(env.source.calls) == 1
    assert env.clock.t < START + 8                       # noticed on the next 1-second slice
    assert not stop_flag_path(env.root).exists()         # cleaned up
    assert not is_locked(lock_path(env.root))            # lock released


def test_stale_stop_flag_from_an_earlier_run_is_ignored(env):
    stop_flag_path(env.root).parent.mkdir(parents=True, exist_ok=True)
    stop_flag_path(env.root).write_text("stop")
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop())
    assert mon.run() == EXIT_OK
    assert len(env.source.calls) == 1                    # it did run


@pytest.mark.skipif(sys.platform == "win32", reason="uses os.kill(SIGINT)")
def test_ctrl_c_stops_the_loop_and_restores_the_handler(env):
    before = signal.getsignal(signal.SIGINT)
    mon = env.build([BASE], on_call=lambda n: os.kill(os.getpid(), signal.SIGINT) if n == 1 else None)
    assert mon.run() == EXIT_OK
    assert signal.getsignal(signal.SIGINT) == before
    assert not is_locked(lock_path(env.root))


def test_stop_during_the_pause_prevents_the_next_request(env):
    env.rules_path.write_text(TWO_RULES, encoding="utf-8")

    def drop_flag(clock):
        if clock.t >= START + 2:
            stop_flag_path(env.root).write_text("stop")

    env.clock.hooks.append(drop_flag)
    mon = env.build([BASE])
    mon.run()
    assert len(env.source.calls) == 1                    # the second rule was not requested after the stop


# ----- single instance --------------------------------------------------------
def test_second_instance_is_refused(env, caplog):
    holder = InstanceLock(lock_path(env.root), attempts=1)
    assert holder.acquire()
    try:
        mon = env.build([BASE])
        assert mon.run() == EXIT_ALREADY_RUNNING
    finally:
        holder.release()
    assert env.source.calls == []
    assert "уже запущен" in caplog.text
    assert not (env.root / "data" / "jcufar.db").exists()


def test_lock_is_released_after_the_run(env):
    env.build([BASE], on_call=lambda n: env.monitor.request_stop()).run()
    assert not is_locked(lock_path(env.root))
    env.build([BASE], on_call=lambda n: env.monitor.request_stop()).run()   # can be started again


# ----- configuration ------------------------------------------------------------
def test_no_enabled_rules_is_a_configuration_error(env, caplog):
    env.rules_path.write_text(RULES_YAML + "    enabled: false\n", encoding="utf-8")
    mon = env.build([BASE])
    assert mon.run() == EXIT_CONFIG
    assert "Нет ни одного включённого правила" in caplog.text
    assert not is_locked(lock_path(env.root))


def test_missing_rules_file_is_a_configuration_error(env):
    env.rules_path.unlink()
    assert env.build([BASE]).run() == EXIT_CONFIG


def test_rules_are_reloaded_when_the_file_changes(env, caplog):
    caplog.set_level(logging.INFO, logger="jcufar")

    def add_rule(clock):
        if clock.t >= START + 100 and "rtx3060" not in env.rules_path.read_text(encoding="utf-8"):
            env.rules_path.write_text(TWO_RULES, encoding="utf-8")

    env.clock.hooks.append(add_rule)
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    assert [rid for rid, _ in env.source.calls] == ["iphone13", "rtx3060"]
    assert env.source.times[1] < START + 200             # the new rule was picked up at once
    assert "перечитываю правила" in caplog.text


def test_broken_edit_keeps_the_previous_rules(env, caplog):
    caplog.set_level(logging.INFO, logger="jcufar")

    def break_file(clock):
        if clock.t >= START + 100 and "rules: [" not in env.rules_path.read_text(encoding="utf-8"):
            env.rules_path.write_text("rules: [\n  - id: x", encoding="utf-8")

    env.clock.hooks.append(break_file)
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    assert [rid for rid, _ in env.source.calls] == ["iphone13", "iphone13"]   # kept working
    assert "прежним правилам" in caplog.text


def test_rule_removed_from_the_file_is_no_longer_requested(env):
    env.rules_path.write_text(TWO_RULES, encoding="utf-8")

    def drop_second(clock):
        if clock.t >= START + 100 and "rtx3060" in env.rules_path.read_text(encoding="utf-8"):
            env.rules_path.write_text(RULES_YAML, encoding="utf-8")

    env.clock.hooks.append(drop_second)
    mon = env.build([BASE], on_call=lambda n: env.monitor.request_stop() if n == 4 else None)
    mon.run()
    assert [rid for rid, _ in env.source.calls] == ["iphone13", "rtx3060", "iphone13", "iphone13"]


# ----- output file problems ------------------------------------------------------
class FlakyExporter(Exporter):
    """The first write works (startup), the second one fails (file busy), later ones work."""

    def __init__(self):
        self.attempts = 0
        self.written = []

    def write(self, entries):
        self.attempts += 1
        if self.attempts == 2:
            raise ExportError("не удалось обновить new_listings.txt (файл занят?)")
        self.written.append([entry["ad_id"] for entry in entries])


def test_busy_output_file_is_retried_and_nothing_is_lost(env, caplog):
    exporter = FlakyExporter()
    pages = [BASE, BASE + [make_listing(3, "iPhone 13 новый", 40000)]]
    mon = env.build(pages, exporter=exporter, on_call=lambda n: env.monitor.request_stop() if n == 3 else None)
    assert mon.run() == EXIT_OK
    assert exporter.attempts >= 3
    assert exporter.written[-1] == [3]                   # the ad reached the file after the retry
    assert "файл занят" in caplog.text


def test_final_export_attempt_on_shutdown(env):
    """The write after the scan fails and the monitor stops before the in-loop retry: the
    shutdown path must try once more, so the ad is in the file when the program exits."""
    exporter = FlakyExporter()
    mon = env.build([BASE, BASE + [make_listing(3, "iPhone 13 новый", 40000)]], exporter=exporter,
                    on_call=lambda n: env.monitor.request_stop() if n == 2 else None)
    mon.run()
    assert exporter.attempts == 3 and exporter.written[-1] == [3]


# ----- --once and --dry-run ------------------------------------------------------
def test_once_makes_a_single_pass(env):
    env.rules_path.write_text(TWO_RULES, encoding="utf-8")
    assert env.build([BASE]).run(once=True) == EXIT_OK
    assert sorted(rid for rid, _ in env.source.calls) == ["iphone13", "rtx3060"]
    assert not is_locked(lock_path(env.root))


def test_once_reports_failures_in_the_exit_code(env):
    assert env.build([SourceError("нет сети")]).run(once=True) == EXIT_FAILURE


def test_dry_run_requests_but_saves_nothing(env):
    page = BASE + [make_listing(7, "Чехол iPhone 13", 500), make_listing(8, "iPhone 13 Pro", 99000)]
    mon = env.build([page])
    assert mon.dry_run() == EXIT_OK
    text = "\n".join(env.output)
    assert "iPhone 13 128gb" in text and "iPhone 13 Pro" in text
    assert "Чехол" not in text                           # filtered by the rule
    assert "подходят под фильтры: 3" in text
    assert not (env.root / "data" / "jcufar.db").exists()
    assert not (env.root / "new_listings.txt").exists()
    assert not is_locked(lock_path(env.root))


def test_dry_run_shows_errors_and_exit_code(env):
    mon = env.build([SourceError("Куфар отказал в доступе (HTTP 403)")])
    assert mon.dry_run() == EXIT_FAILURE
    assert "ОШИБКА: Куфар отказал" in "\n".join(env.output)


def test_dry_run_without_rules(env):
    env.rules_path.write_text("rules: []\n", encoding="utf-8")
    assert env.build([BASE]).dry_run() == EXIT_CONFIG


def test_dry_run_pauses_between_rules(env):
    env.rules_path.write_text(TWO_RULES, encoding="utf-8")
    mon = env.build([BASE])
    mon.dry_run()
    assert env.source.times[1] - env.source.times[0] >= 5


# ----- full descriptions of new ads ------------------------------------------
# The stop is requested on the THIRD fetch, never on the one that reports the new
# ad: the monitor honours a stop between description downloads (like Ctrl+C), so
# enrichment must be allowed to finish first.
DESC3 = "Продаю iPhone 13, состояние хорошее, аккумулятор 87%, без царапин."
URL3 = "https://www.kufar.by/item/3"


def test_new_ads_get_full_descriptions_in_the_file(env):
    new = make_listing(3, "iPhone 13 срочно", 52000)
    mon = env.build(
        [BASE, BASE + [new], BASE + [new]],
        on_call=lambda n: env.monitor.request_stop() if n == 3 else None,
        descriptions={URL3: DESC3},
    )
    assert mon.run() == EXIT_OK
    db = env.db()
    try:
        rows = db.get_new_ads()
        assert [row["ad_id"] for row in rows] == [3]
        assert rows[0]["description"] == DESC3
    finally:
        db.close()
    text = env.listing_file()
    assert "Описание:" in text and DESC3 in text
    assert [url for url, _ in env.source.description_calls] == [URL3]   # only the NEW ad was fetched


def test_description_requests_keep_the_polite_pause(env):
    new = make_listing(3, "iPhone 13 срочно", 52000)
    mon = env.build(
        [BASE, BASE + [new], BASE + [new]],
        on_call=lambda n: env.monitor.request_stop() if n == 3 else None,
        descriptions={URL3: DESC3},
    )
    mon.run()
    low, high = PAUSE_BETWEEN_FETCHES
    # times[1] = the scan that reported the ad; the item page came 5-9 s later
    gap = env.source.description_calls[0][1] - env.source.times[1]
    assert low <= gap <= high + 1.0, gap


def test_description_limit_per_scan(env):
    twelve_new = [make_listing(n, f"iPhone 13 #{n}", 40000) for n in range(100, 100 + MAX_DESCRIPTIONS_PER_SCAN + 3)]
    descriptions = {f"https://www.kufar.by/item/{n}": f"Полное описание {n}." for n in range(100, 113)}
    mon = env.build(
        [BASE, BASE + twelve_new, BASE + twelve_new],
        on_call=lambda n: env.monitor.request_stop() if n == 3 else None,
        descriptions=descriptions,
    )
    assert mon.run() == EXIT_OK
    assert len(env.source.description_calls) == MAX_DESCRIPTIONS_PER_SCAN
    db = env.db()
    try:
        rows = db.get_new_ads()
        assert len(rows) == len(twelve_new)                 # every ad is reported...
        assert sum(1 for row in rows if row["description"]) == MAX_DESCRIPTIONS_PER_SCAN
    finally:
        db.close()
    text = env.listing_file()
    assert "Полное описание 100." in text and "Полное описание 112." not in text


def test_description_failure_does_not_break_the_report(env):
    new = make_listing(3, "iPhone 13 срочно", 52000)
    mon = env.build(
        [BASE, BASE + [new], BASE + [new]],
        on_call=lambda n: env.monitor.request_stop() if n == 3 else None,
        description_error=SourceError("Куфар отказал в доступе (HTTP 403)"),
    )
    assert mon.run() == EXIT_OK
    text = env.listing_file()
    assert "iPhone 13 срочно" in text and "Описание:" not in text   # ad reported, just without description
    db = env.db()
    try:
        assert db.get_new_ads()[0]["description"] is None
    finally:
        db.close()


def test_description_missing_for_an_ad_is_tolerated(env):
    new = make_listing(3, "iPhone 13 срочно", 52000)
    mon = env.build(
        [BASE, BASE + [new], BASE + [new]],
        on_call=lambda n: env.monitor.request_stop() if n == 3 else None,
        descriptions={},                                     # the page has no description field
    )
    assert mon.run() == EXIT_OK
    assert "iPhone 13 срочно" in env.listing_file()


def test_listing_description_is_not_refetched(env):
    new = make_listing(3, "iPhone 13 срочно", 52000, description="короткое из списка")
    mon = env.build(
        [BASE, BASE + [new]],
        on_call=lambda n: env.monitor.request_stop() if n == 2 else None,
        descriptions={URL3: DESC3},
    )
    assert mon.run() == EXIT_OK
    assert env.source.description_calls == []               # the item page was not touched
    assert "короткое из списка" in env.listing_file()


def test_dry_run_shows_descriptions(env):
    descriptions = {"https://www.kufar.by/item/1": "Первое описание.", "https://www.kufar.by/item/2": "Второе описание."}
    mon = env.build([BASE], descriptions=descriptions)
    assert mon.dry_run() == EXIT_OK
    text = "\n".join(env.output)
    assert "Описание: Первое описание." in text
    assert "Описание: Второе описание." in text
