"""Logging: concise console output + detailed rotating log file."""
from __future__ import annotations

import copy
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "jcufar"
LOG_FILE_NAME = "jcufar.log"


class _ConsoleFormatter(logging.Formatter):
    """Console shows only the message; tracebacks go to the log file."""

    def format(self, record: logging.LogRecord) -> str:
        record = copy.copy(record)
        record.exc_info = None
        record.exc_text = None
        return super().format(record)


def make_console_safe() -> None:
    """Never crash on characters the console encoding cannot represent."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def setup_logging(log_dir: Path, to_file: bool = True) -> logging.Logger:
    """Configure the 'jcufar' logger. Safe to call repeatedly."""
    make_console_safe()
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    # pythonw.exe (autostart without a window) has no console: sys.stdout is None.
    if sys.stdout is not None:
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.INFO)
        console.setFormatter(_ConsoleFormatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        logger.addHandler(console)

    if to_file:
        try:
            log_dir = Path(log_dir)
            log_dir.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                log_dir / LOG_FILE_NAME, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
            )
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
            logger.addHandler(file_handler)
        except OSError as exc:  # logging must never prevent the program from working
            logger.warning("Не удалось открыть файл лога (%s) - пишу только в консоль", exc)
    return logger
