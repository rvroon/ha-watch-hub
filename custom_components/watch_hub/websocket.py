"""Send the lists to the card.

The lists go over the websocket and not into state attributes, because those
are limited in size and end up in the database.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import DOMAIN, SIGNAL_UPDATED


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the websocket command."""
    websocket_api.async_register_command(hass, ws_subscribe)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/subscribe"})
@callback
def ws_subscribe(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Send the lists of every service, now and after each change."""

    @callback
    def send() -> None:
        services = [
            entry.runtime_data.as_dict()
            for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        ]
        connection.send_message(
            websocket_api.event_message(msg["id"], {"services": services})
        )

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(
        hass, SIGNAL_UPDATED, send
    )
    connection.send_result(msg["id"])
    send()
