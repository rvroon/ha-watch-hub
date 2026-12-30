"""Actions to mark titles as seen from automations and scripts."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import async_loaded_services
from .tmdb import normalize

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_TITLE = "title"

SERVICE_MARK_SEEN = "mark_seen"
SERVICE_UNMARK_SEEN = "unmark_seen"

SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_TITLE): cv.string,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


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

    for service in (SERVICE_MARK_SEEN, SERVICE_UNMARK_SEEN):
        hass.services.async_register(DOMAIN, service, set_seen, SCHEMA)
