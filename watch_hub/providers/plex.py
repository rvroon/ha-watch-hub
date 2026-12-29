"""Read Continue Watching and the watchlist from Plex.

Uses the server that Home Assistant's own Plex integration is connected to, so
there is no second sign-in and no token to store.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from homeassistant.core import HomeAssistant

from .base import Provider, ProviderError, WatchData, WatchItem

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
        url=f"{APP_URL}/server/{server_id}/details?key={key}",
        image=proxied(media.ratingKey) if is_episode else None,
        poster=proxied(media.grandparentRatingKey if is_episode else media.ratingKey),
        episode=(
            f"S{media.parentIndex}:E{media.index} {media.title}" if is_episode else None
        ),
        progress=progress,
        minutes_left=minutes_left,
    )


def register_images(media: Any, cache: dict[str, str]) -> None:
    """Make images known to the image proxy, which serves no others."""
    cache[str(media.ratingKey)] = media.thumbUrl
    if media.type == "episode" and media.grandparentThumb:
        cache[str(media.grandparentRatingKey)] = media.url(media.grandparentThumb)


def watchlist_item(media: Any) -> WatchItem:
    """Turn a title of the watchlist, which lives on plex.tv, into an item."""
    thumb = str(media.thumb or "")
    key = quote(f"/library/metadata/{media.ratingKey}", safe="")
    return WatchItem(
        id=str(media.ratingKey),
        title=media.title,
        type=media.type,
        url=f"{APP_URL}/provider/tv.plex.provider.discover/details?key={key}",
        poster=thumb if thumb.startswith("https://") else None,
    )


class PlexProvider(Provider):
    """Plex, read through Home Assistant's Plex integration."""

    key = "plex"
    name = "Plex"

    def __init__(self, hass: HomeAssistant, server_id: str) -> None:
        """Initialize the provider."""
        self._hass = hass
        self._server_id = server_id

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
                    for media in account.watchlist(sort="watchlistedAt:desc")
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
