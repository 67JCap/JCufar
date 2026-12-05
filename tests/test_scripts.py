"""Static checks of the Windows scripts and project files.

These guard the problems found in the original project: Cyrillic garbled in .bat files
(UTF-8 without BOM + LF read by cmd.exe in an OEM code page), the wrong Register-ScheduledTask
parameter, the "%~dp0" quote trap, scripts that call commands which do not exist.
"""
import re
import shlex
from pathlib import Path

import pytest

import main as cli

ROOT = Path(__file__).resolve().parents[1]
BAT_FILES = sorted(ROOT.glob("*.bat"))
PS1_FILES = sorted(ROOT.glob("*.ps1"))
SCRIPTS = BAT_FILES + PS1_FILES


def read_bytes(path):
    return path.read_bytes()


def test_scripts_exist():
    names = {p.name for p in SCRIPTS}
    assert {
        "install.bat", "start.bat", "stop.bat", "status.bat", "check.bat", "try_rules.bat",
        "install_autostart.bat", "uninstall_autostart.bat",
        "autostart_install.ps1", "autostart_uninstall.ps1",
    } <= names


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_script_is_plain_ascii_with_crlf_and_no_bom(path):
    raw = read_bytes(path)
    assert not raw.startswith(b"\xef\xbb\xbf"), "BOM at the start"
    raw.decode("ascii")                                         # raises on any non-ASCII byte
    assert raw.endswith(b"\r\n")
    assert b"\n" not in raw.replace(b"\r\n", b""), "bare LF found (cmd.exe mis-parses labels with LF)"
    assert b"\r" not in raw.replace(b"\r\n", b""), "bare CR found"


@pytest.mark.parametrize("path", BAT_FILES, ids=lambda p: p.name)
def test_bat_basics(path):
    lines = path.read_text(encoding="ascii").splitlines()
    assert lines[0] == "@echo off"
    assert 'cd /d "%~dp0"' in lines                             # works from any folder, any drive


@pytest.mark.parametrize("path", BAT_FILES, ids=lambda p: p.name)
def test_dp0_is_never_the_last_thing_inside_quotes(path):
    """"%~dp0" ends with a backslash, and a backslash before the closing quote escapes it
    for most programs. Only `cd /d` tolerates that."""
    for line in path.read_text(encoding="ascii").splitlines():
        if '%~dp0"' in line:
            assert line.strip() == 'cd /d "%~dp0"', line


@pytest.mark.parametrize("path", BAT_FILES, ids=lambda p: p.name)
def test_goto_targets_exist_and_labels_are_unique(path):
    text = path.read_text(encoding="ascii")
    labels = re.findall(r"^:(\w+)\s*$", text, flags=re.M)
    assert len(labels) == len(set(labels)), "duplicate label"
    for target in re.findall(r"\bgoto\s+:?(\w+)", text, flags=re.I):
        if target.lower() != "eof":
            assert target in labels, f"goto {target} has no label"


@pytest.mark.parametrize("path", BAT_FILES, ids=lambda p: p.name)
def test_no_parenthesized_blocks_and_no_special_characters_in_echo(path):
    """Blocks with ( ) break on a ')' inside echo text; the scripts avoid them entirely."""
    for number, line in enumerate(path.read_text(encoding="ascii").splitlines(), start=1):
        stripped = line.strip()
        assert not stripped.endswith("("), f"{path.name}:{number} opens a block"
        assert not stripped.startswith(")"), f"{path.name}:{number} closes a block"
        if stripped.lower().startswith("echo "):
            assert not re.search(r"[&|<>^()]", stripped[5:]), f"{path.name}:{number} special character in echo"


@pytest.mark.parametrize(
    "name",
    ["start.bat", "stop.bat", "status.bat", "check.bat", "try_rules.bat"],
)
def test_bat_checks_that_the_program_is_installed(name):
    text = (ROOT / name).read_text(encoding="ascii")
    assert 'if not exist ".venv\\Scripts\\python.exe"' in text
    assert "Run install.bat first" in text


def test_every_bat_command_is_a_real_cli_command():
    """The batch files and main.py must stay in sync."""
    parser = cli.build_parser()
    found = 0
    for path in BAT_FILES:
        for line in path.read_text(encoding="ascii").splitlines():
            match = re.search(r'python\.exe" main\.py (.+)$', line)
            if not match:
                continue
            args = shlex.split(match.group(1).replace("%*", "--force"))
            parser.parse_args(args)                             # SystemExit on an unknown command
            found += 1
    assert found >= 6


def test_bat_files_call_existing_scripts():
    for path in BAT_FILES:
        for name in re.findall(r"%~dp0(\w+\.ps1)", path.read_text(encoding="ascii")):
            assert (ROOT / name).exists(), f"{path.name} calls missing {name}"


def test_install_bat_handles_the_known_failure_modes():
    text = (ROOT / "install.bat").read_text(encoding="ascii")
    assert "py -3" in text and "python -c" in text              # launcher first, then PATH
    assert "sys.version_info >= (3, 10)" in text
    assert "App execution aliases" in text                      # the Microsoft Store python stub
    assert "-m venv" in text and "-m pip install" in text and "requirements.txt" in text
    assert "main.py setup" in text and "main.py check" in text
    assert "selectolax" not in text


# ----- PowerShell ---------------------------------------------------------------
def test_autostart_install_uses_correct_cmdlet_parameters():
    text = (ROOT / "autostart_install.ps1").read_text(encoding="ascii")
    assert "Register-ScheduledTask" in text
    assert "TaskName" in text                                   # the old script used a non-existent -Name
    assert not re.search(r"Register-ScheduledTask[^\n]*\s-Name\b", text)
    assert "ExecutionTimeLimit" in text and "New-TimeSpan -Seconds 0" in text   # no 3-day limit
    assert "-LogonType Interactive" in text
    assert "MultipleInstances" in text and "IgnoreNew" in text
    assert "pythonw.exe" in text                                # no console window
    assert "$PSScriptRoot" in text
    assert "`" not in text                                      # no back-tick continuations
    assert "Startup" in text                                    # fallback that needs no special rights


def test_autostart_uninstall_removes_both_kinds_of_autostart():
    text = (ROOT / "autostart_uninstall.ps1").read_text(encoding="ascii")
    assert "Unregister-ScheduledTask" in text and "-Confirm:$false" in text
    assert "JCufar.lnk" in text


def test_task_name_is_consistent_everywhere():
    from core.report import TASK_NAME

    for name in ("autostart_install.ps1", "autostart_uninstall.ps1"):
        assert f"'{TASK_NAME}'" in (ROOT / name).read_text(encoding="ascii")


def test_ps1_braces_and_parentheses_are_balanced():
    for path in PS1_FILES:
        text = re.sub(r"'[^'\n]*'", "''", path.read_text(encoding="ascii"))     # drop string contents
        text = re.sub(r'"[^"\n]*"', '""', text)
        text = re.sub(r"#[^\n]*", "", text)
        for open_char, close_char in ("{}", "()", "[]"):
            assert text.count(open_char) == text.count(close_char), f"{path.name}: {open_char}{close_char}"


# ----- project files ------------------------------------------------------------
def test_python_files_compile():
    for path in ROOT.rglob("*.py"):
        if ".venv" in path.parts or "__pycache__" in path.parts:
            continue
        compile(path.read_text(encoding="utf-8"), str(path), "exec")   # syntax check, writes nothing


def test_requirements_are_minimal_and_not_over_pinned():
    lines = [l.strip() for l in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")]
    names = {re.split(r"[<>=!~\[ ]", l, maxsplit=1)[0].lower() for l in lines}
    assert names == {"httpx", "pyyaml"}
    # selectolax==0.3.21 had no wheel for Python 3.13 and broke install.bat; it was never used.
    assert all("==" not in l for l in lines), "exact pins break installation on newer Python versions"


def test_dev_requirements_are_separate():
    text = (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    assert "-r requirements.txt" in text and "pytest" in text


def test_gitignore_keeps_private_data_out():
    text = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (".venv", "data/*.db", "logs", "new_listings.txt", "data/run.lock", "data/stop.flag"):
        assert pattern in text, pattern


def test_no_seller_data_or_research_dump_is_shipped():
    assert not (ROOT / "research").exists()
    for path in (ROOT / "tests" / "fixtures").iterdir():
        text = path.read_text(encoding="utf-8")
        assert "account_parameters" not in text or "TEST SELLER NAME" in text
        assert not re.search(r"\+?375[\d\s()-]{8,}", text)


def test_readme_mentions_every_script():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for path in BAT_FILES:
        assert path.name in readme, f"README does not mention {path.name}"
