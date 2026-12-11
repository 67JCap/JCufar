"""Command line: setup, validate, check, parse, status, stop, run (with a fake source)."""
import pytest

import main as cli
from core.rules import has_errors, load_rules, normalize_search_url
from helpers import fixture_html, make_listing
from sources.base import Source, SourceError
from sources.kufar import parse_listings


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(cli, "RULES_PATH", tmp_path / "rules.yaml")
    return tmp_path


class OfflineSource(Source):
    """Replaces the real HTTP source so that no test ever touches the network."""

    pages = None

    def fetch(self, rule):
        page = type(self).pages
        if isinstance(page, Exception):
            raise page
        return list(page)


@pytest.fixture
def offline(monkeypatch):
    OfflineSource.pages = parse_listings(fixture_html())
    monkeypatch.setattr("core.monitor.KufarSource", OfflineSource)
    monkeypatch.setattr("core.monitor.PAUSE_BETWEEN_FETCHES", (0.0, 0.0))   # do not really wait 5-9 s
    return OfflineSource


SAMPLE_RULES = """rules:\n  - id: iphone13\n    name: "iPhone 13"\n    query: "iphone13"\n    max_price_byn: 1000\n    enabled: true\n"""

def run(argv, capsys):
    code = cli.main(argv)
    return code, capsys.readouterr().out


def test_template_is_valid_and_loads_cleanly(tmp_path):
    path = tmp_path / "rules.yaml"
    path.write_text(cli.RULES_TEMPLATE, encoding="utf-8-sig")
    rules, problems = load_rules(path)
    assert rules == []
    assert not any(p.is_error for p in problems)


def test_setup_creates_folders_and_rules_without_overwriting(project, capsys):
    code, out = run(["setup"], capsys)
    assert code == 0 and "Создан rules.yaml" in out
    assert (project / "data").is_dir() and (project / "logs").is_dir()
    raw = (project / "rules.yaml").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                      # BOM: Notepad shows Cyrillic correctly
    (project / "rules.yaml").write_text("rules: []  # my own edit\n", encoding="utf-8")

    code, out = run(["setup"], capsys)
    assert code == 0 and "уже существует" in out
    assert "my own edit" in (project / "rules.yaml").read_text(encoding="utf-8")


def test_rules_validate(project, capsys):
    (project / "rules.yaml").write_text(SAMPLE_RULES, encoding="utf-8")
    code, out = run(["rules", "validate"], capsys)
    assert code == 0 and "Правил загружено: 1" in out and "iphone13" in out
    (project / "rules.yaml").write_text("rules:\n  - id: bad\n    name: x\n", encoding="utf-8")
    code, out = run(["rules", "validate"], capsys)
    assert code == 1 and "Ошибка [bad]" in out


def test_rules_without_subcommand_is_a_usage_error(project, capsys):
    code, out = run(["rules"], capsys)
    assert code == 2 and "rules validate" in out


def test_check_passes_on_a_fresh_setup(project, capsys):
    run(["setup"], capsys)
    code, out = run(["check"], capsys)
    assert code == 0, out
    assert "Итог: всё в порядке" in out and "robots.txt" in out
    assert "[ ОШИБКА ]" not in out


def test_check_reports_a_broken_rules_file(project, capsys):
    (project / "rules.yaml").write_text("rules: [\n", encoding="utf-8")
    code, out = run(["check"], capsys)
    assert code == 1 and "[ ОШИБКА ]" in out


def test_status_and_stop_when_nothing_runs(project, capsys):
    run(["setup"], capsys)
    code, out = run(["status"], capsys)
    assert code == 0 and "не запущен" in out and "База данных ещё не создана" in out
    code, out = run(["stop"], capsys)
    assert code == 0 and "не запущен" in out


def test_parse_saved_page(project, capsys):
    (project / "rules.yaml").write_text(SAMPLE_RULES, encoding="utf-8")
    page = project / "saved.htm"
    page.write_text(fixture_html(), encoding="utf-8")
    code, out = run(["parse", str(page)], capsys)
    assert code == 0 and "Объявлений на странице: 26" in out and "https://www.kufar.by/item/1097124438" in out

    code, out = run(["parse", str(page), "--rule", "iphone13"], capsys)
    assert code == 0 and "Подходят под правило «iPhone 13»" in out

    code, out = run(["parse", str(page), "--rule", "nope"], capsys)
    assert code == 1 and "не найдено" in out


def test_parse_reports_bad_input(project, capsys):
    code, out = run(["parse", str(project / "missing.htm")], capsys)
    assert code == 1 and "Не удалось прочитать" in out
    other = project / "other.htm"
    other.write_text("<html>hello</html>", encoding="utf-8")
    code, out = run(["parse", str(other)], capsys)
    assert code == 1 and "не распознана" in out


def test_run_dry_run_end_to_end(project, capsys, offline):
    (project / "rules.yaml").write_text(SAMPLE_RULES, encoding="utf-8")
    code, out = run(["run", "--dry-run"], capsys)
    assert code == 0, out
    assert "ПРОБНЫЙ ЗАПУСК" in out and "«iPhone 13»" in out and "https://www.kufar.by/item/" in out
    assert not (project / "data" / "jcufar.db").exists()


def test_run_dry_run_shows_source_errors(project, capsys, offline):
    (project / "rules.yaml").write_text(SAMPLE_RULES, encoding="utf-8")
    offline.pages = SourceError("Куфар отказал в доступе (HTTP 403)")
    code, out = run(["run", "--dry-run"], capsys)
    assert code == 1 and "ОШИБКА: Куфар отказал" in out


def test_run_once_creates_the_database_log_and_output_file(project, capsys, offline):
    (project / "rules.yaml").write_text(SAMPLE_RULES, encoding="utf-8")
    code, out = run(["run", "--once"], capsys)
    assert code == 0, out
    assert (project / "data" / "jcufar.db").exists()
    assert (project / "new_listings.txt").exists()
    log_text = (project / "logs" / "jcufar.log").read_text(encoding="utf-8")
    assert "первая проверка" in log_text and "iPhone 13" in log_text


def test_run_once_refuses_without_rules(project, capsys, offline):
    (project / "rules.yaml").write_text("rules: []\n", encoding="utf-8")
    code, out = run(["run", "--once"], capsys)
    assert code == 2


def test_no_command_prints_help(project, capsys):
    code, out = run([], capsys)
    assert code == 2 and "usage" in out.lower()


def test_version(capsys):
    with pytest.raises(SystemExit) as info:
        cli.main(["--version"])
    assert info.value.code == 0
    assert "JCufar" in capsys.readouterr().out


def test_missing_dependency_is_explained(project, capsys, monkeypatch):
    def boom():
        raise ImportError("No module named 'httpx'")

    monkeypatch.setattr(cli, "cmd_check", boom)
    code, out = run(["check"], capsys)
    assert code == 1 and "install.bat" in out
