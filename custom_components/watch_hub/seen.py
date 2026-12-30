"""Keep titles that were marked as seen off the watchlist.

This is only about what Watch Hub shows: the list at the service stays as it is.
A film stays away until it is put back. A series returns when a new episode has
aired, according to TMDB, or when another episode of it is in Continue Watching.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .providers.base import WatchData, WatchItem
from .tmdb import (
    InvalidKeyError,
    LookupFailed,
    Tmdb,
    normalize,
    search_title,
    season_number,
)

_LOGGER = logging.getLogger(__name__)

CHECK_EVERY = 24 * 60 * 60
# Continue Watching can be this far behind when a title is marked as seen, so a
# change right after it says nothing about new episodes
SETTLE_TIME = 60 * 60
# Services sometimes leave a title out for a while. One that stays away was taken
# off the watchlist, and should show up when it is added again.
FORGET_AFTER = 6 * 60 * 60
PARALLEL_CHECKS = 5
SAVE_DELAY = 1


def _same_title(seen: WatchItem, watching: WatchItem) -> bool:
    """Tell if an entry of Continue Watching belongs to a title on the watchlist."""
    if seen.id == watching.id:
        return True
    if seen.type != watching.type or season_number(seen):
        # A season on its own has the same id on both lists. By title it could
        # be mistaken for another season.
        return False
    if seen.imdb_id and watching.imdb_id:
        return seen.imdb_id == watching.imdb_id
    return normalize(search_title(seen)) == normalize(search_title(watching))


def _episode(item: WatchItem, data: WatchData) -> str | None:
    """Return the episode in Continue Watching, None when the title isn't there."""
    for watching in data.continue_watching:
        if _same_title(item, watching):
            return watching.episode or ""
    return None


class SeenTitles:
    """The titles that were marked as seen, of every service."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.seen")
        # By config entry and by id of the title. Each holds:
        # - marked: when it was marked as seen
        # - episode: the one in Continue Watching at the time, if any
        # - aired: the date of the last episode at the time, once it is known
        # - show_id: the id on TMDB, once it is known
        # - checked: when TMDB was last asked for new episodes
        # - missing: since when it is not on the watchlist, if so
        self._entries: dict[str, dict[str, dict[str, Any]]] = {}

    async def async_load(self) -> None:
        """Load the titles that were marked before."""
        self._entries = await self._store.async_load() or {}

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(lambda: self._entries, SAVE_DELAY)

    @callback
    def mark(self, entry_id: str, item: WatchItem, data: WatchData) -> None:
        """Keep a title off the watchlist from now on."""
        titles = self._entries.setdefault(entry_id, {})
        if item.id not in titles:
            titles[item.id] = {
                "marked": time.time(),
                "episode": _episode(item, data),
                "aired": None,
                "show_id": None,
                "checked": 0,
            }
            self._save()

    @callback
    def unmark(self, entry_id: str, item_id: str) -> None:
        """Put a title back on the watchlist."""
        titles = self._entries.get(entry_id, {})
        if titles.pop(item_id, None):
            self._save()

    @callback
    def forget_entry(self, entry_id: str) -> None:
        """Forget everything about a service that was removed."""
        if self._entries.pop(entry_id, None):
            self._save()

    def apply(self, entry_id: str, data: WatchData) -> WatchData:
        """Return the lists with the seen titles apart."""
        titles = self._entries.get(entry_id)
        if not titles:
            return data
        return replace(
            data,
            watchlist=[item for item in data.watchlist if item.id not in titles],
            seen=[item for item in data.watchlist if item.id in titles],
        )

    @callback
    def async_update_lists(self, entry_id: str, data: WatchData) -> None:
        """Handle new lists of a service."""
        titles = self._entries.get(entry_id)
        # An empty list can also be a hiccup of the service
        if not titles or not data.watchlist:
            return
        items = {item.id: item for item in data.watchlist}
        for item_id, title in list(titles.items()):
            if not (item := items.get(item_id)):
                if "missing" not in title:
                    title["missing"] = time.time()
                    self._save()
                elif time.time() - title["missing"] >= FORGET_AFTER:
                    self.unmark(entry_id, item_id)
                continue
            if title.pop("missing", None):
                self._save()
            episode = _episode(item, data)
            if item.type == "movie" or episode in (None, title["episode"]):
                continue
            if time.time() - title["marked"] < SETTLE_TIME:
                title["episode"] = episode
                self._save()
            else:
                self.unmark(entry_id, item_id)

    async def async_check(self, entry_id: str, data: WatchData, tmdb: Tmdb) -> None:
        """Look for new episodes, once a day for each series.

        Raises InvalidKeyError when TMDB needs another key. Anything else that
        goes wrong is tried again with the next update.
        """
        checks = asyncio.Semaphore(PARALLEL_CHECKS)

        async def check(item: WatchItem, title: dict[str, Any]) -> None:
            async with checks:
                has_new = await self._has_new_episode(item, title, tmdb)
            # It can have been put back in the meantime
            if self._entries.get(entry_id, {}).get(item.id) is not title:
                return
            if has_new:
                self.unmark(entry_id, item.id)
            else:
                title["checked"] = time.time()
                self._save()

        titles = self._entries.get(entry_id, {})
        now = time.time()
        results = await asyncio.gather(
            *(
                check(item, title)
                for item in data.watchlist
                if (title := titles.get(item.id))
                and item.type == "show"
                and item.imdb_id
                and now - title["checked"] >= CHECK_EVERY
            ),
            return_exceptions=True,
        )
        errors = [result for result in results if isinstance(result, BaseException)]
        for error in errors:
            if not isinstance(error, LookupFailed) or isinstance(
                error, InvalidKeyError
            ):
                raise error
        if errors:
            _LOGGER.debug("%s series not checked: %s", len(errors), errors[0])

    @staticmethod
    async def _has_new_episode(
        item: WatchItem, title: dict[str, Any], tmdb: Tmdb
    ) -> bool:
        if not title["show_id"]:
            title["show_id"] = await tmdb.async_show_id(str(item.imdb_id))
        if not title["show_id"]:
            return False
        last = await tmdb.async_last_episode(title["show_id"])
        season = season_number(item)
        # Another season is another title at a service that lists them apart
        if not last or (season and last.season != season):
            return False
        # By date and not by number: when a whole season comes out in one day,
        # TMDB can first call one of its other episodes the last
        if title["aired"]:
            return last.aired > title["aired"]
        # The first time, only what came out since then is new
        marked = dt_util.as_local(dt_util.utc_from_timestamp(title["marked"]))
        if last.aired > marked.date().isoformat():
            return True
        title["aired"] = last.aired
        return False

    def diagnostics(self, entry_id: str, data: WatchData) -> dict[str, Any]:
        """Return how many titles were marked, not which ones.

        Films aren't looked up, and a series without an IMDb id can't be.
        """
        titles = self._entries.get(entry_id, {})
        # A title can have returned since these lists were made
        items = [item for item in data.seen if item.id in titles]
        series = [item for item in items if item.type == "show"]
        known = [titles[item.id] for item in series if item.imdb_id]
        return {
            "titles": len(titles),
            "films": len(items) - len(series),
            "series": len(series),
            "series_without_imdb_id": len(series) - len(known),
            "series_not_checked_yet": sum(1 for title in known if not title["checked"]),
            "series_not_on_tmdb": sum(
                1 for title in known if title["checked"] and not title["show_id"]
            ),
            "series_with_last_episode": sum(1 for title in known if title["aired"]),
        }


DATA_SEEN: HassKey[SeenTitles] = HassKey(f"{DOMAIN}_seen")
