"""Source interface: fetch advertisements for a rule."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.models import Listing, Rule


class SourceError(Exception):
    """A source could not produce a usable answer (network problem, bad status...).

    The message is Russian and user-facing.
    """


class BlockedError(SourceError):
    """The site refuses to serve us (HTTP 403/429, captcha...). Back off for a long time."""


class ParserError(SourceError):
    """The answer was received but it does not look like the expected page."""


class Source(ABC):
    """Base interface for advertisement sources."""

    @abstractmethod
    def fetch(self, rule: "Rule") -> list["Listing"]:
        """Return the ads of the rule's page, in the order of the page.

        Plain Listing objects only - never seller personal data.
        Raises SourceError (or a subclass) on failure.
        """

    def fetch_description(self, url: str) -> str | None:
        """Full description of one ad page - an optional capability.

        The listing page does not carry descriptions, so sources that can read
        them do so here, one page per call, no retries. Default: unsupported
        (returns None). Raises SourceError (or a subclass) on failure.
        """
        return None
