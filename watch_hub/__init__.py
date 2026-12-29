"""Watch Hub: what you're watching and still want to watch, in one overview."""

from __future__ import annotations

from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .const import CARD_FILE, DOMAIN, URL_BASE
from .coordinator import WatchHubConfigEntry, WatchHubCoordinator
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
    """Set up one streaming service."""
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
    """Unload a streaming service."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    others = hass.config_entries.async_loaded_entries(DOMAIN)
    if not any(other.entry_id != entry.entry_id for other in others):
        remove_extra_js_url(hass, await _card_url(hass))
    return True
