"""Keep the lists of one service up to date."""

from __future__ import annotations

import logging
from typing import Any, override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_SERVICE, DOMAIN, SIGNAL_UPDATED
from .imdb import DATA_IMDB, SERVICE, InvalidKeyError
from .providers import create_provider
from .providers.base import ProviderAuthError, ProviderError, WatchData

_LOGGER = logging.getLogger(__name__)

type WatchHubConfigEntry = ConfigEntry[WatchHubCoordinator]


class WatchHubCoordinator(DataUpdateCoordinator[WatchData]):
    """Reads one streaming service."""

    config_entry: WatchHubConfigEntry

    def __init__(self, hass: HomeAssistant, entry: WatchHubConfigEntry) -> None:
        """Initialize the coordinator."""
        self.provider = create_provider(hass, entry)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=self.provider.update_interval,
            always_update=False,
        )
        # The lists as the service sent them, without ratings
        self._lists = WatchData()
        self._rating = False

    @override
    async def _async_update_data(self) -> WatchData:
        try:
            self._lists = await self.provider.async_fetch()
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

        # Looking up new titles takes a while, so the lists don't wait for it
        self.async_start_rating()
        return self._with_ratings()

    def _with_ratings(self) -> WatchData:
        imdb = self.hass.data.get(DATA_IMDB)
        return imdb.apply(self._lists, self.provider) if imdb else self._lists

    @callback
    def async_show_ratings(self) -> None:
        """Show the ratings that are known, or none when they are turned off."""
        data = self._with_ratings()
        if data != self.data:
            self.data = data
            self.async_update_listeners()

    @callback
    def async_start_rating(self) -> None:
        """Look up the titles on IMDb in the background."""
        if DATA_IMDB in self.hass.data and not self._rating:
            self._rating = True
            self.config_entry.async_create_background_task(
                self.hass, self._async_rate(), f"{self.name} ratings"
            )

    async def _async_rate(self) -> None:
        try:
            if imdb := self.hass.data.get(DATA_IMDB):
                await imdb.async_update(self._lists, self.provider)
        except InvalidKeyError:
            for entry in self.hass.config_entries.async_loaded_entries(DOMAIN):
                if entry.data[CONF_SERVICE] == SERVICE:
                    entry.async_start_reauth(self.hass)
        finally:
            self._rating = False
        self.async_show_ratings()

    @callback
    def async_notify_cards(self) -> None:
        """Tell open dashboards that something changed."""
        async_dispatcher_send(self.hass, SIGNAL_UPDATED)

    def as_dict(self) -> dict[str, Any]:
        """Return what the card shows. After a failure, that is the last good data."""
        data = self.data or WatchData()
        return {
            "entry_id": self.config_entry.entry_id,
            "service": self.provider.key,
            "name": self.config_entry.title,
            "available": self.last_update_success,
            "continue_watching": [item.as_dict() for item in data.continue_watching],
            "watchlist": [item.as_dict() for item in data.watchlist],
        }


@callback
def async_loaded_services(hass: HomeAssistant) -> list[WatchHubConfigEntry]:
    """Return the entries of streaming services, so not the one for ratings."""
    return [
        entry
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if entry.data[CONF_SERVICE] != SERVICE
    ]
