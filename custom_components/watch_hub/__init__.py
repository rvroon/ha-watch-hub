"""Watch Hub: what you're watching and still want to watch, in one overview."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .const import CARD_FILE, CONF_SERVICE, DOMAIN, URL_BASE
from .coordinator import (
    WatchHubConfigEntry,
    WatchHubCoordinator,
    async_loaded_services,
)
from .imdb import DATA_IMDB, SERVICE, ImdbRatings
from .websocket import async_register

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR]


async def _card_url(hass: HomeAssistant) -> str:
    # The version makes browsers load the new card after an update
    integration = await async_get_integration(hass, DOMAIN)
    return f"{URL_BASE}/{CARD_FILE}?v={integration.version}"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the card and its data."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(URL_BASE, str(Path(__file__).parent / "www"), False)]
    )
    async_register(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: WatchHubConfigEntry) -> bool:
    """Set up one streaming service, or the ratings for all of them."""
    if entry.data[CONF_SERVICE] == SERVICE:
        ratings = ImdbRatings(hass, entry.data[CONF_API_KEY])
        await ratings.async_load()
        hass.data[DATA_IMDB] = ratings
        for service in async_loaded_services(hass):
            service.runtime_data.async_start_rating()
        return True

    coordinator = WatchHubCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    entry.async_on_unload(
        coordinator.async_add_listener(coordinator.async_notify_cards)
    )
    # Cards add the service once it is loaded and drop it when it unloads
    entry.async_on_unload(entry.async_on_state_change(coordinator.async_notify_cards))
    entry.async_on_unload(coordinator.async_notify_cards)

    add_extra_js_url(hass, await _card_url(hass))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WatchHubConfigEntry) -> bool:
    """Unload a streaming service, or the ratings."""
    if entry.data[CONF_SERVICE] == SERVICE:
        hass.data.pop(DATA_IMDB, None)
        for service in async_loaded_services(hass):
            service.runtime_data.async_show_ratings()
        return True

    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    others = async_loaded_services(hass)
    if not any(other.entry_id != entry.entry_id for other in others):
        remove_extra_js_url(hass, await _card_url(hass))
    return True
