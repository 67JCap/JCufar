"""Output interface."""
from __future__ import annotations

from abc import ABC, abstractmethod


class Exporter(ABC):
    """Writes the list of reported ads somewhere (a text file, later maybe a messenger)."""

    @abstractmethod
    def write(self, entries: list[dict]) -> None:
        """Write the whole list of reported ads (newest first, no duplicates).

        entries: dicts with the keys
          ad_id, title, price_minor, currency, region, url, details, description,
          published_at (ISO, UTC), found_at (ISO, UTC), rules (list of rule names)
        Raises an OSError subclass when the output cannot be written.
        """
