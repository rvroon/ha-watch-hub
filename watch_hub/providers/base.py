"""What every streaming service has to deliver to Watch Hub."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Any


class ProviderError(Exception):
    """The service could not be read right now."""


class ProviderAuthError(ProviderError):
    """The stored sign-in is no longer accepted."""


@dataclass(frozen=True, kw_only=True, slots=True)
class WatchItem:
    """One film or series, in the same shape for every service."""

    id: str
    title: str
    type: str  # "movie" or "show"
    url: str
    # A public https address, or a path of Home Assistant that starts with /api/
    image: str | None = None  # landscape
    poster: str | None = None  # portrait
    episode: str | None = None
    progress: int | None = None  # percent
    minutes_left: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly version."""
        return asdict(self)


@dataclass(frozen=True, kw_only=True, slots=True)
class WatchData:
    """The two lists of one account."""

    continue_watching: list[WatchItem] = field(default_factory=list)
    watchlist: list[WatchItem] = field(default_factory=list)


class Provider(ABC):
    """A streaming service."""

    key: str
    name: str
    update_interval = timedelta(minutes=15)

    @abstractmethod
    async def async_fetch(self) -> WatchData:
        """Read both lists.

        Raise ProviderAuthError when the user has to sign in again and
        ProviderError for anything that may fix itself.
        """

    def renewed_credentials(self) -> dict[str, Any] | None:
        """Return config entry data to store when the service renewed the sign-in."""
        return None

    def diagnostics(self) -> dict[str, Any]:
        """Return details that help to debug, never credentials."""
        return {}
