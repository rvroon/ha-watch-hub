"""Test the action that refreshes the lists."""

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from requests.exceptions import ConnectionError as RequestsConnectionError


async def _refresh(hass, **data):
    await hass.services.async_call("watch_hub", "refresh", data, blocking=True)


@pytest.mark.parametrize("by_id", [False, True])
async def test_refresh(hass, entry, server, by_id):
    server.plex_server.continueWatching.return_value = []
    await _refresh(hass, **({"config_entry_id": entry.entry_id} if by_id else {}))
    assert hass.states.get("sensor.plex_continue_watching").state == "0"


async def test_repeated_requests_are_combined(hass, entry, server):
    calls = server.plex_server.continueWatching.call_count
    for _ in range(3):
        await _refresh(hass)
    assert server.plex_server.continueWatching.call_count == calls + 1


async def test_failure_names_the_service(hass, entry, server):
    server.plex_server.continueWatching.side_effect = RequestsConnectionError
    with pytest.raises(HomeAssistantError) as error:
        await _refresh(hass)
    assert error.value.translation_key == "not_refreshed"
    assert error.value.translation_placeholders == {"services": "Plex"}


async def test_nothing_to_refresh(hass, entry):
    with pytest.raises(ServiceValidationError):
        await _refresh(hass, config_entry_id="other")
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError):
        await _refresh(hass)
