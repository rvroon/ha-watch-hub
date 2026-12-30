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
from .coordinator import async_loaded_services


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the websocket commands."""
    websocket_api.async_register_command(hass, ws_subscribe)
    websocket_api.async_register_command(hass, ws_set_seen)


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
            entry.runtime_data.as_dict() for entry in async_loaded_services(hass)
        ]
        connection.send_message(
            websocket_api.event_message(msg["id"], {"services": services})
        )

    connection.subscriptions[msg["id"]] = async_dispatcher_connect(
        hass, SIGNAL_UPDATED, send
    )
    connection.send_result(msg["id"])
    send()


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/set_seen",
        vol.Required("entry_id"): str,
        vol.Required("item_id"): str,
        vol.Required("seen"): bool,
    }
)
@callback
def ws_set_seen(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Mark a title on the watchlist as seen, or put it back."""
    services = {entry.entry_id: entry for entry in async_loaded_services(hass)}
    try:
        services[msg["entry_id"]].runtime_data.async_set_seen(
            msg["item_id"], msg["seen"]
        )
    except KeyError:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_FOUND, "Not on the watchlist"
        )
        return
    connection.send_result(msg["id"])
