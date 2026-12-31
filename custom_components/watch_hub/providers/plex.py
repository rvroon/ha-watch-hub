"""Read Continue Watching and the watchlist from Plex.

Uses the server that Home Assistant's own Plex integration is connected to, so
there is no second sign-in and no token to store.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Self, override
from urllib.parse import quote

from homeassistant.core import HomeAssistant

from ..const import CONF_SERVER_ID
from .base import Provider, ProviderError, WatchData, WatchItem, release_year
from .web import timestamp

APP_URL = "https://app.plex.tv/desktop/#!"


def _progress(media: Any) -> tuple[int | None, int | None]:
    """Return the percentage watched and the minutes left."""
    if not media.duration:
        return None, None
    position = min(media.viewOffset or 0, media.duration)
    return (
        round(100 * position / media.duration),
        round((media.duration - position) / 60000),
    )


def _attribute(media: Any, name: str) -> str:
    """Read what Plex sent. Asking media itself for a missing value reloads it."""
    data = getattr(media, "_data", None)
    return str(data.get(name) or "") if data is not None else ""


def _catalog_id(guid: str) -> str | None:
    """Return the last part of an id like plex://show/5d9c086c46115600200aa2fe."""
    return guid.rsplit("/", 1)[1] if guid.startswith("plex://") else None


def _imdb_id(media: Any) -> str | None:
    """Return the IMDb id, when Plex sent the ids of other sites along."""
    data = getattr(media, "_data", None)
    for guid in data.findall("Guid") if data is not None else []:
        site, _, value = str(guid.get("id") or "").partition("://")
        if site == "imdb" and value:
            return value
    return None


def continue_watching_item(media: Any, server_id: str) -> WatchItem | None:
    """Turn a film or episode on the server into an item."""
    if media.type not in ("movie", "episode"):
        return None

    def proxied(rating_key: Any) -> str:
        # Home Assistant fetches the image, so the Plex token stays private
        return f"/api/plex_image_proxy/{server_id}/{rating_key}"

    is_episode = media.type == "episode"
    progress, minutes_left = _progress(media)
    key = quote(f"/library/metadata/{media.ratingKey}", safe="")
    return WatchItem(
        id=str(media.ratingKey),
        title=media.grandparentTitle if is_episode else media.title,
        type="show" if is_episode else "movie",
        # The year and IMDb id of an episode aren't those of the series
        year=None if is_episode else release_year(_attribute(media, "year")),
        catalog_id=_catalog_id(
            _attribute(media, "grandparentGuid" if is_episode else "guid")
        ),
        imdb_id=None if is_episode else _imdb_id(media),
        url=f"{APP_URL}/server/{server_id}/details?key={key}",
        image=proxied(media.ratingKey) if is_episode else None,
        poster=proxied(media.grandparentRatingKey if is_episode else media.ratingKey),
        episode=(
            f"S{media.parentIndex}:E{media.index} {media.title}" if is_episode else None
        ),
        progress=progress,
        minutes_left=minutes_left,
        last_watched=timestamp(_attribute(media, "lastViewedAt")),
    )


def register_images(media: Any, cache: dict[str, str]) -> None:
    """Make images known to the image proxy, which serves no others."""
    cache[str(media.ratingKey)] = media.thumbUrl
    if media.type == "episode" and media.grandparentThumb:
        cache[str(media.grandparentRatingKey)] = media.url(media.grandparentThumb)


def watchlist_item(media: Any) -> WatchItem:
    """Turn a title of the watchlist, which lives on plex.tv, into an item."""
    thumb = str(media.thumb or "")
    # On plex.tv it isn't a number, and plexapi makes nan of every key like that
    rating_key = _attribute(media, "ratingKey") or str(media.ratingKey)
    key = quote(f"/library/metadata/{rating_key}", safe="")
    return WatchItem(
        id=rating_key,
        title=media.title,
        type=media.type,
        year=release_year(_attribute(media, "year")),
        catalog_id=_catalog_id(_attribute(media, "guid")),
        imdb_id=_imdb_id(media),
        url=f"{APP_URL}/provider/tv.plex.provider.discover/details?key={key}",
        poster=thumb if thumb.startswith("https://") else None,
    )


class PlexProvider(Provider):
    """Plex, read through Home Assistant's Plex integration."""

    key = "plex"
    name = "Plex"
    wikidata_properties: ClassVar = {"movie": "P11460", "show": "P11460"}

    def __init__(self, hass: HomeAssistant, server_id: str) -> None:
        """Initialize the provider."""
        self._hass = hass
        self._server_id = server_id

    @override
    @classmethod
    def create(cls, hass: HomeAssistant, data: Mapping[str, Any]) -> Self:
        """Create the provider with the data of a config entry."""
        return cls(hass, data[CONF_SERVER_ID])

    @override
    def tv_url(self, item: WatchItem) -> str | None:
        """Return the link of a title on the server.

        Since 2026 the app ignores the older plex://play and plex://preplay links.
        For titles of the watchlist, which are on plex.tv, no link is known.
        """
        if not item.url.startswith(f"{APP_URL}/server/{self._server_id}/"):
            return None
        key = quote(f"/library/metadata/{item.id}", safe="")
        return f"plex://libraries/{self._server_id}/unmatched/{key}"

    async def async_fetch(self) -> WatchData:
        """Read both lists."""
        # Only importable once the Plex integration has been set up
        from homeassistant.components.plex.helpers import (
            get_plex_server,
        )

        try:
            server = get_plex_server(self._hass, self._server_id)
        except KeyError as err:
            raise ProviderError("The Plex integration is not ready") from err
        return await self._hass.async_add_executor_job(self._fetch, server)

    def _fetch(self, server: Any) -> WatchData:
        from plexapi.exceptions import PlexApiException
        from requests.exceptions import RequestException

        try:
            watching = []
            for media in server.plex_server.continueWatching():
                if item := continue_watching_item(media, self._server_id):
                    register_images(media, server.thumbnail_cache)
                    watching.append(item)
            # Without a plex.tv account there is a server, but no watchlist
            account = server.account
            watchlist = (
                [
                    watchlist_item(media)
                    for media in account.watchlist(
                        sort="watchlistedAt:desc", includeGuids=1
                    )
                ]
                if account
                else []
            )
        except (PlexApiException, RequestException) as err:
            # The message can hold an address with the token
            raise ProviderError(
                f"Plex could not be read ({type(err).__name__})"
            ) from err
        return WatchData(continue_watching=watching, watchlist=watchlist)
