"""Keep the lists of one service up to date."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import replace
from typing import Any, override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_SERVICE, DOMAIN, SIGNAL_UPDATED
from .imdb import DATA_IMDB
from .providers import create_provider
from .providers.base import (
    ProviderAuthError,
    ProviderError,
    WatchData,
    WatchItem,
    not_started,
)
from .seen import DATA_SEEN
from .tmdb import SERVICE, InvalidKeyError
from .watched import DATA_WATCHED

_LOGGER = logging.getLogger(__name__)

type WatchHubConfigEntry = ConfigEntry[WatchHubCoordinator]


class WatchHubCoordinator(DataUpdateCoordinator[WatchData]):
    """Reads one streaming service."""

    config_entry: WatchHubConfigEntry

    def __init__(self, hass: HomeAssistant, entry: WatchHubConfigEntry) -> None:
        """Initialize the coordinator."""
        self.provider = create_provider(hass, entry.data)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=self.provider.update_interval,
            always_update=False,
        )
        self.seen = hass.data[DATA_SEEN]
        self.watched = hass.data[DATA_WATCHED]
        # The lists of the service, without ratings
        self._lists = WatchData()
        # How many series were left out, as nothing of them was watched yet
        self.not_started = 0
        self._rating = False

    @override
    async def _async_update_data(self) -> WatchData:
        try:
            lists = await self.provider.async_fetch()
        except ProviderAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except ProviderError as err:
            raise UpdateFailed(str(err)) from err
        finally:
            # Also after a failure: the old credentials may no longer work
            if renewed := self.provider.renewed_credentials():
                self.hass.config_entries.async_update_entry(
                    self.config_entry, data={**self.config_entry.data, **renewed}
                )

        watching = [i for i in lists.continue_watching if not not_started(i)]
        self.not_started = len(lists.continue_watching) - len(watching)
        self._lists = replace(
            lists,
            continue_watching=self.watched.async_update(
                self.config_entry.entry_id, watching
            ),
        )

        # Looking up new titles takes a while, so the lists don't wait for it
        self.async_start_rating()
        self.seen.async_update_lists(self.config_entry.entry_id, self._with_ratings())
        return self._to_show()

    def _with_ratings(self) -> WatchData:
        imdb = self.hass.data.get(DATA_IMDB)
        return imdb.apply(self._lists, self.provider) if imdb else self._lists

    def _to_show(self) -> WatchData:
        return self.seen.apply(self.config_entry.entry_id, self._with_ratings())

    def items(self) -> Iterator[tuple[WatchItem, bool]]:
        """Return every title on the lists, and whether it is being watched."""
        data = self.data or WatchData()
        yield from ((item, True) for item in data.continue_watching)
        yield from ((item, False) for item in (*data.watchlist, *data.seen))

    @callback
    def async_set_seen(self, item_id: str, seen: bool) -> None:
        """Mark a title on the watchlist as seen, or put it back.

        Raises KeyError when the title isn't on the watchlist.
        """
        data = self._with_ratings()
        item = {item.id: item for item in data.watchlist}[item_id]
        entry_id = self.config_entry.entry_id
        if seen:
            self.seen.mark(entry_id, item, data)
            # Notes the last episode, to know later which ones are new
            self.async_start_rating()
        else:
            self.seen.unmark(entry_id, item_id)
        self.async_show()

    @callback
    def async_show(self) -> None:
        """Show what is known by now about ratings and seen titles."""
        data = self._to_show()
        if data != self.data:
            self.data = data
            self.async_update_listeners()

    @callback
    def async_start_rating(self) -> None:
        """Look up ratings and new episodes in the background."""
        if DATA_IMDB in self.hass.data and not self._rating:
            self._rating = True
            self.config_entry.async_create_background_task(
                self.hass, self._async_rate(), f"{self.name} ratings"
            )

    async def _async_rate(self) -> None:
        try:
            if imdb := self.hass.data.get(DATA_IMDB):
                await imdb.async_update(self._lists, self.provider)
                await self.seen.async_check(
                    self.config_entry.entry_id, self._with_ratings(), imdb.tmdb
                )
        except InvalidKeyError:
            for entry in self.hass.config_entries.async_loaded_entries(DOMAIN):
                if entry.data[CONF_SERVICE] == SERVICE:
                    entry.async_start_reauth(self.hass)
        finally:
            self._rating = False
        self.async_show()

    @callback
    def async_notify_cards(self) -> None:
        """Tell open dashboards that something changed."""
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    def as_dict(self) -> dict[str, Any]:
        """Return what the card shows. After a failure, that is the last good data."""
        data = self.data or WatchData()

        def as_dicts(items: list[WatchItem]) -> list[dict[str, Any]]:
            return [
                {**item.as_dict(), "opens_on_tv": bool(self.provider.tv_url(item))}
                for item in items
            ]

        return {
            "entry_id": self.config_entry.entry_id,
            "service": self.provider.key,
            "name": self.config_entry.title,
            "available": self.last_update_success,
            "continue_watching": as_dicts(data.continue_watching),
            "watchlist": as_dicts(data.watchlist),
            "seen": as_dicts(data.seen),
        }


@callback
def async_loaded_services(hass: HomeAssistant) -> list[WatchHubConfigEntry]:
    """Return the entries of streaming services, so not the one for TMDB."""
    return [
        entry
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if entry.data[CONF_SERVICE] != SERVICE
    ]
