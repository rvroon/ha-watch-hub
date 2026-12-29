"""Keep the lists of one service up to date."""

from __future__ import annotations

import logging
from typing import Any, override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, SIGNAL_UPDATED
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

    @override
    async def _async_update_data(self) -> WatchData:
        try:
            return await self.provider.async_fetch()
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
