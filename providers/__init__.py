"""The streaming services Watch Hub can read.

To add one: subclass Provider, add it to PROVIDERS and give it a step in the
config flow. The sensors and the card pick it up by themselves.
"""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from ..const import CONF_COOKIES, CONF_PROFILE_ID, CONF_SERVER_ID, CONF_SERVICE
from .base import Provider
from .netflix import NetflixProvider, create_session
from .plex import PlexProvider


def _netflix(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    cookies = entry.data[CONF_COOKIES]
    return NetflixProvider(
        create_session(hass, cookies),
        cookies,
        entry.data[CONF_PROFILE_ID],
        hass.async_add_executor_job,
    )


PROVIDERS: dict[str, Callable[[HomeAssistant, ConfigEntry], Provider]] = {
    NetflixProvider.key: _netflix,
    PlexProvider.key: lambda hass, entry: PlexProvider(
        hass, entry.data[CONF_SERVER_ID]
    ),
}


def create_provider(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    """Create the provider of a config entry."""
    return PROVIDERS[entry.data[CONF_SERVICE]](hass, entry)
