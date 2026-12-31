"""What every streaming service has to deliver to Watch Hub."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any, ClassVar, Self

from homeassistant.core import HomeAssistant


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
    # What helps to find the title on IMDb. Of the series, not of the episode.
    year: int | None = None
    catalog_id: str | None = None  # see Provider.wikidata_properties
    imdb_id: str | None = None
    # Seconds since the epoch, only in Continue Watching. Watch Hub fills it in when
    # the service doesn't tell, see watched.py.
    last_watched: float | None = None
    # Filled in by Watch Hub, not by the service
    imdb_rating: float | None = None
    imdb_votes: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly version."""
        return asdict(self)


@dataclass(frozen=True, kw_only=True, slots=True)
class WatchData:
    """The two lists of one account."""

    continue_watching: list[WatchItem] = field(default_factory=list)
    watchlist: list[WatchItem] = field(default_factory=list)
    # Split off from the watchlist by Watch Hub, not by the service
    seen: list[WatchItem] = field(default_factory=list)


def release_year(value: Any) -> int | None:
    """Read the year from a year, an ISO date or a time in milliseconds."""
    if isinstance(value, str) and value[:4].isdecimal():
        value = int(value[:4])
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value > 10_000:
        try:
            value = datetime.fromtimestamp(value / 1000, UTC).year
        except OverflowError, OSError, ValueError:
            return None
    return int(value) if 1870 < value < 2200 else None


def not_started(item: WatchItem) -> bool:
    """Tell if nothing was watched yet of a series in Continue Watching.

    The first episode of a later season is the next one to watch, so that isn't one.
    """
    return item.progress == 0 and (item.episode or "").split(" ")[0] == "S1:E1"


class Provider(ABC):
    """A streaming service."""

    key: str
    name: str
    update_interval = timedelta(minutes=15)
    # The Wikidata properties that hold WatchItem.catalog_id, by item type
    wikidata_properties: ClassVar[dict[str, str]] = {}
    # What TMDB calls the service, to tell titles with the same name apart
    tmdb_names: ClassVar[tuple[str, ...]] = ()
    # The app on an Apple TV box, when it isn't called the same as the service
    tv_app: ClassVar[str | None] = None
    # Whether the page it opens starts to play with a press on select. Leave it off
    # for apps that may ask who is watching, or the press picks a profile.
    tv_select: ClassVar[bool] = False
    # What time_fields() found in Continue Watching with the last update
    time_fields: Mapping[str, Any] = MappingProxyType({})

    @classmethod
    @abstractmethod
    def create(cls, hass: HomeAssistant, data: Mapping[str, Any]) -> Self:
        """Create the provider with the data of a config entry.

        While a service is being added, the profile isn't in there yet.
        """

    @abstractmethod
    async def async_fetch(self) -> WatchData:
        """Read both lists.

        Raise ProviderAuthError when the user has to sign in again and
        ProviderError for anything that may fix itself.
        """

    def renewed_credentials(self) -> dict[str, Any] | None:
        """Return config entry data to store when the service renewed the sign-in."""
        return None

    def tv_url(self, item: WatchItem) -> str | None:
        """Return the link that opens a title in the app on an Apple TV box.

        Without one, Watch Hub only opens the app.
        """
        return None

    def diagnostics(self) -> dict[str, Any]:
        """Return details that help to debug, never credentials."""
        return {}
