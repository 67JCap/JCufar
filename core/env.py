"""Environment / .env loader and secret redaction helpers."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable

_BOT_URL_TOKEN_RE = re.compile(r"(https?://api\.telegram\.org/bot)([^/\s]+)")


def load_dotenv(path: Path, *, override: bool = False) -> dict[str, str]:
    """Parse a simple .env file and populate os.environ (without overwriting by default)."""
    loaded: dict[str, str] = {}
    env_path = Path(path)
    if not env_path.is_file():
        return loaded
    try:
        text = env_path.read_text(encoding="utf-8-sig")
    except OSError:
        return loaded

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        loaded[key] = value
        if override or key not in os.environ:
            os.environ[key] = value
    return loaded


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Mask Telegram bot URLs and any known secret strings in log/error text."""
    if not text:
        return text
    masked = _BOT_URL_TOKEN_RE.sub(r"\1<REDACTED>", text)
    for secret in secrets:
        if secret and len(secret) >= 6 and secret in masked:
            masked = masked.replace(secret, "<REDACTED>")
    return masked
