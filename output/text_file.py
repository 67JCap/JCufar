"""new_listings.txt writer: UTF-8 with BOM + CRLF, so that even an old Windows
Notepad opens Cyrillic text correctly. The file is replaced atomically."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from output.base import Exporter

NOT_SPECIFIED = "не указано"
MAX_ENTRIES = 300
REPLACE_ATTEMPTS = 6


class ExportError(OSError):
    """new_listings.txt could not be written (for example it is locked by another program)."""


class TextFileExporter(Exporter):
    """Writes new_listings.txt in the project root."""

    def __init__(
        self,
        project_root: Path,
        file_name: str = "new_listings.txt",
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] | None = None,
    ):
        self.project_root = Path(project_root)
        self.target = self.project_root / file_name
        self.tmp = self.project_root / (file_name + ".tmp")
        self._sleep = sleep
        self._now = now or (lambda: datetime.now(timezone.utc))

    def write(self, entries: list[dict]) -> None:
        text = self.render(entries)
        payload = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8-sig")
        try:
            with open(self.tmp, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise ExportError(f"не удалось записать {self.tmp.name}: {exc}") from exc
        self._replace_with_retries()

    def _replace_with_retries(self) -> None:
        """os.replace fails on Windows while another program holds the target open
        (antivirus, indexer, an editor): retry for a moment before giving up."""
        last: OSError | None = None
        for attempt in range(REPLACE_ATTEMPTS):
            try:
                os.replace(self.tmp, self.target)
                return
            except PermissionError as exc:
                last = exc
                self._sleep(0.25 * (attempt + 1))
            except OSError as exc:
                last = exc
                break
        try:
            self.tmp.unlink()
        except OSError:
            pass
        raise ExportError(f"не удалось обновить {self.target.name} (файл занят?): {last}") from last

    # ------------------------------------------------------------------
    def render(self, entries: list[dict]) -> str:
        ordered = sorted(
            entries,
            key=lambda e: (e.get("found_at") or "", e.get("published_at") or ""),
            reverse=True,
        )[:MAX_ENTRIES]
        stamp = format_local(self._now().isoformat())
        lines = [
            "Новые объявления Куфар (JCufar)",
            f"Обновлено: {stamp} | в списке: {len(ordered)} (самые новые - сверху)",
            "",
        ]
        if not ordered:
            lines.append("Пока нет новых объявлений.")
            lines.append("")
            return "\n".join(lines)

        for number, entry in enumerate(ordered, start=1):
            rules = entry.get("rules") or []
            lines.extend(
                [
                    f"[{number}] {entry.get('title') or NOT_SPECIFIED}",
                    f"    Цена:          {format_price(entry.get('price_minor'))}",
                    f"    Регион:        {entry.get('region') or NOT_SPECIFIED}",
                ]
            )
            if entry.get("details"):
                lines.append(f"    Детали:        {entry['details']}")
            lines.extend(
                [
                    f"    Ссылка:        {entry.get('url') or NOT_SPECIFIED}",
                    f"    Опубликовано:  {format_local(entry.get('published_at'))}",
                    f"    Найдено:       {format_local(entry.get('found_at'))}",
                    f"    Правила:       {', '.join(str(r) for r in rules) if rules else NOT_SPECIFIED}",
                ]
            )
            if entry.get("description"):
                one_line = " ".join(str(entry["description"]).splitlines())
                lines.append(f"    Описание:      {one_line}")
            lines.append("")
        return "\n".join(lines)


def format_price(price_minor: int | None) -> str:
    """650.00 BYN -> "650 BYN", 1 200.50 BYN -> "1 200,50 BYN"; missing -> "не указана"."""
    if price_minor is None or price_minor <= 0:
        return "не указана (договорная)"
    whole, frac = divmod(int(price_minor), 100)
    text = f"{whole:,}".replace(",", " ")
    if frac:
        text += f",{frac:02d}"
    return f"{text} BYN"


def format_local(value: str | None) -> str:
    """ISO timestamp (UTC) -> local time "28.11.2026 12:53"."""
    if not value:
        return NOT_SPECIFIED
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().strftime("%d.%m.%Y %H:%M")
