"""The streaming services Watch Hub can read.

To add one: subclass Provider, or WebProvider when it needs a session of the user,
add it to PROVIDERS and give it a step in the config flow. The sensors and the card
pick it up by themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from ..const import CONF_SERVICE
from .apple_tv import AppleTvProvider
from .base import Provider
from .max import MaxProvider
from .netflix import NetflixProvider
from .plex import PlexProvider
from .prime_video import PrimeVideoProvider
from .skyshowtime import SkyShowtimeProvider
from .videoland import VideolandProvider

PROVIDERS: dict[str, type[Provider]] = {
    provider.key: provider
    for provider in (
        AppleTvProvider,
        MaxProvider,
        NetflixProvider,
        PlexProvider,
        PrimeVideoProvider,
        SkyShowtimeProvider,
        VideolandProvider,
    )
}


def create_provider(hass: HomeAssistant, data: Mapping[str, Any]) -> Provider:
    """Create the provider for the data of a config entry."""
    return PROVIDERS[data[CONF_SERVICE]].create(hass, data)
