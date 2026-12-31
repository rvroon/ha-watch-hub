"""Watch Hub: what you're watching and still want to watch, in one overview."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_API_KEY, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .const import CARD_FILE, CONF_SERVICE, DOMAIN, URL_BASE
from .coordinator import (
    WatchHubConfigEntry,
    WatchHubCoordinator,
    async_loaded_services,
)
from .imdb import DATA_IMDB, ImdbRatings
from .seen import DATA_SEEN, SeenTitles
from .services import async_register_services
from .tmdb import SERVICE
from .watched import DATA_WATCHED, WatchTimes
from .websocket import async_register

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR]
WWW = Path(__file__).parent / "www"
DATA_CARD_URL: HassKey[str] = HassKey(f"{DOMAIN}_card_url")


def _card_url() -> str:
    """Return an address that changes with the card, so browsers load the new one."""
    content = (WWW / CARD_FILE).read_bytes()
    return f"{URL_BASE}/{CARD_FILE}?v={sha256(content).hexdigest()[:12]}"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve the card and its data."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(URL_BASE, str(WWW), False)]
    )
    # Once, as an update replaces the file before the restart
    hass.data[DATA_CARD_URL] = await hass.async_add_executor_job(_card_url)
    seen = SeenTitles(hass)
    await seen.async_load()
    hass.data[DATA_SEEN] = seen
    watched = WatchTimes(hass)
    await watched.async_load()
    hass.data[DATA_WATCHED] = watched
    async_register(hass)
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: WatchHubConfigEntry) -> bool:
    """Set up one streaming service, or TMDB for all of them."""
    if entry.data[CONF_SERVICE] == SERVICE:
        ratings = ImdbRatings(hass, entry.data[CONF_API_KEY])
        await ratings.async_load()
        hass.data[DATA_IMDB] = ratings
        for service in async_loaded_services(hass):
            service.runtime_data.async_start_rating()
        return True

    # Before the lists, which take a while. A page that is opened while Home Assistant
    # starts would otherwise have no card until it is reloaded.
    add_extra_js_url(hass, hass.data[DATA_CARD_URL])
    coordinator = WatchHubCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    entry.async_on_unload(
        coordinator.async_add_listener(coordinator.async_notify_cards)
    )
    # Cards add the service once it is loaded and drop it when it unloads
    entry.async_on_unload(entry.async_on_state_change(coordinator.async_notify_cards))
    entry.async_on_unload(coordinator.async_notify_cards)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: WatchHubConfigEntry) -> bool:
    """Unload a streaming service, or TMDB."""
    if entry.data[CONF_SERVICE] == SERVICE:
        hass.data.pop(DATA_IMDB, None)
        for service in async_loaded_services(hass):
            service.runtime_data.async_show()
        return True

    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    others = async_loaded_services(hass)
    if not any(other.entry_id != entry.entry_id for other in others):
        remove_extra_js_url(hass, hass.data[DATA_CARD_URL])
    return True


async def async_remove_entry(hass: HomeAssistant, entry: WatchHubConfigEntry) -> None:
    """Forget which titles of a service were seen, and when."""
    if seen := hass.data.get(DATA_SEEN):
        seen.forget_entry(entry.entry_id)
    if watched := hass.data.get(DATA_WATCHED):
        watched.forget_entry(entry.entry_id)
