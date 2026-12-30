"""Actions to refresh the lists and to play or mark titles, for automations."""

from __future__ import annotations

import asyncio

import voluptuous as vol
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import async_loaded_services
from .play import async_play
from .tmdb import normalize

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_TITLE = "title"

SERVICE_PLAY = "play"
SERVICE_REFRESH = "refresh"
SERVICE_MARK_SEEN = "mark_seen"
SERVICE_UNMARK_SEEN = "unmark_seen"

SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TITLE): cv.string,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)
REFRESH_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})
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

    async def refresh(call: ServiceCall) -> None:
        entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
        entries = [
            entry
            for entry in async_loaded_services(hass)
            if entry_id in (None, entry.entry_id)
        ]
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="nothing_to_refresh"
            )
        # A request, so that repeated ones don't flood the services
        await asyncio.gather(
            *(entry.runtime_data.async_request_refresh() for entry in entries)
        )
        failed = [
            entry.title
            for entry in entries
            if not entry.runtime_data.last_update_success
        ]
        if failed:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="not_refreshed",
                translation_placeholders={"services": ", ".join(failed)},
            )

    hass.services.async_register(DOMAIN, SERVICE_PLAY, play, PLAY_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_REFRESH, refresh, REFRESH_SCHEMA)
    for service in (SERVICE_MARK_SEEN, SERVICE_UNMARK_SEEN):
        hass.services.async_register(DOMAIN, service, set_seen, SCHEMA)
