"""The streaming services Watch Hub can read.

To add one: subclass Provider, add it to PROVIDERS and give it a step in the
config flow. The sensors and the card pick it up by themselves.
"""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_COUNTRY, CONF_TOKEN
from homeassistant.core import HomeAssistant

from ..const import (
    CONF_COOKIES,
    CONF_DEVICE_ID,
    CONF_PROFILE_ID,
    CONF_SERVER_ID,
    CONF_SERVICE,
)
from . import apple_tv, prime_video, skyshowtime, videoland
from . import max as max_provider
from .apple_tv import AppleTvProvider
from .base import Provider
from .max import MaxProvider
from .netflix import NetflixProvider, create_session
from .plex import PlexProvider
from .prime_video import PrimeVideoProvider
from .skyshowtime import SkyShowtimeProvider
from .videoland import VideolandProvider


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


def _hbo_max(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    return MaxProvider(
        max_provider.create_session(hass),
        entry.data[CONF_TOKEN],
        entry.data[CONF_DEVICE_ID],
        entry.data[CONF_PROFILE_ID],
        hass.async_add_executor_job,
    )


def _prime_video(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    cookies = entry.data[CONF_COOKIES]
    return PrimeVideoProvider(
        prime_video.create_session(hass, cookies),
        cookies,
        entry.data[CONF_PROFILE_ID],
        hass.async_add_executor_job,
    )


def _skyshowtime(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    return SkyShowtimeProvider(
        skyshowtime.create_session(hass),
        entry.data[CONF_COOKIES],
        entry.data[CONF_COUNTRY],
        entry.data[CONF_PROFILE_ID],
        hass.async_add_executor_job,
    )


def _videoland(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    return VideolandProvider(
        videoland.create_session(hass),
        entry.data[CONF_COOKIES],
        entry.data[CONF_DEVICE_ID],
        entry.data[CONF_PROFILE_ID],
    )


PROVIDERS: dict[str, Callable[[HomeAssistant, ConfigEntry], Provider]] = {
    AppleTvProvider.key: _apple_tv,
    MaxProvider.key: _hbo_max,
    NetflixProvider.key: _netflix,
    PrimeVideoProvider.key: _prime_video,
    SkyShowtimeProvider.key: _skyshowtime,
    VideolandProvider.key: _videoland,
    PlexProvider.key: lambda hass, entry: PlexProvider(
        hass, entry.data[CONF_SERVER_ID]
    ),
}


def create_provider(hass: HomeAssistant, entry: ConfigEntry) -> Provider:
    """Create the provider of a config entry."""
    return PROVIDERS[entry.data[CONF_SERVICE]](hass, entry)
