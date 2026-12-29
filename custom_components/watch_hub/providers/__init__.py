"""The streaming services Watch Hub can read.

To add one: subclass Provider, add it to PROVIDERS and give it a step in the
config flow. The sensors and the card pick it up by themselves.
"""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_COUNTRY,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant

from ..const import CONF_COOKIES, CONF_PROFILE_ID, CONF_SERVER_ID, CONF_SERVICE
from . import apple_tv, skyshowtime
from .apple_tv import AppleTvProvider
from .base import Provider
from .netflix import NetflixProvider, create_session
from .plex import PlexProvider
from .skyshowtime import SkyShowtimeProvider


def _apple_tv(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    return AppleTvProvider(
        apple_tv.create_session(hass),
        entry.data[CONF_TOKEN],
        entry.data[CONF_COUNTRY],
        hass.async_add_executor_job,
    )


def _netflix(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    cookies = entry.data[CONF_COOKIES]
    return NetflixProvider(
        create_session(hass, cookies),
        cookies,
        entry.data[CONF_PROFILE_ID],
        hass.async_add_executor_job,
    )


def _skyshowtime(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    return SkyShowtimeProvider(
        skyshowtime.create_session(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_COUNTRY],
        entry.data[CONF_PROFILE_ID],
        hass.async_add_executor_job,
    )


PROVIDERS: dict[str, Callable[[HomeAssistant, ConfigEntry], Provider]] = {
    AppleTvProvider.key: _apple_tv,
    NetflixProvider.key: _netflix,
    SkyShowtimeProvider.key: _skyshowtime,
    PlexProvider.key: lambda hass, entry: PlexProvider(
        hass, entry.data[CONF_SERVER_ID]
    ),
}


def create_provider(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    """Create the provider of a config entry."""
    return PROVIDERS[entry.data[CONF_SERVICE]](hass, entry)
