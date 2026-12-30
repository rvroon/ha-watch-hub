"""Actions to play titles and mark them as seen, for automations and scripts."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import async_loaded_services
from .play import async_play
from .tmdb import normalize

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_TITLE = "title"

SERVICE_PLAY = "play"
SERVICE_MARK_SEEN = "mark_seen"
SERVICE_UNMARK_SEEN = "unmark_seen"

SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TITLE): cv.string,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)
PLAY_SCHEMA = SCHEMA.extend({vol.Required(ATTR_ENTITY_ID): cv.entity_id})


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register the actions."""

    @callback
    def set_seen(call: ServiceCall) -> None:
        seen = call.service == SERVICE_MARK_SEEN
        title: str = call.data[ATTR_TITLE]
        entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
        found = [
            (entry.runtime_data, item.id)
            for entry in async_loaded_services(hass)
            if entry_id in (None, entry.entry_id)
            for item in (
                entry.runtime_data.data.watchlist
                if seen
                else entry.runtime_data.data.seen
            )
            if normalize(item.title) == normalize(title)
        ]
        if not found:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_on_watchlist" if seen else "not_seen",
                translation_placeholders={"title": title},
            )
        for coordinator, item_id in found:
            coordinator.async_set_seen(item_id, seen)

    async def play(call: ServiceCall) -> None:
        title: str = call.data[ATTR_TITLE]
        entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
        found = [
            (entry.runtime_data.provider, item, watching)
            for entry in async_loaded_services(hass)
            if entry_id in (None, entry.entry_id)
            for item, watching in entry.runtime_data.items()
            if normalize(item.title) == normalize(title)
        ]
        if not found:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="not_on_lists",
                translation_placeholders={"title": title},
            )
        # Rather a service that can open the title, and then where it's being watched
        provider, item, watching = max(
            found, key=lambda match: (match[0].tv_url(match[1]) is not None, match[2])
        )
        await async_play(
            hass,
            call.data[ATTR_ENTITY_ID],
            provider,
            item,
            watching=watching,
            context=call.context,
        )

    hass.services.async_register(DOMAIN, SERVICE_PLAY, play, PLAY_SCHEMA)
    for service in (SERVICE_MARK_SEEN, SERVICE_UNMARK_SEEN):
        hass.services.async_register(DOMAIN, service, set_seen, SCHEMA)
