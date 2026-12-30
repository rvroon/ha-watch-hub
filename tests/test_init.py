"""Test setup, sensors and the data for the card."""

import re
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry
from requests.exceptions import ConnectionError as RequestsConnectionError

from custom_components import watch_hub
from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics

from .conftest import episode


async def test_sensors(hass, entry):
    assert entry.state is ConfigEntryState.LOADED
    watching = hass.states.get("sensor.plex_continue_watching")
    assert watching.state == "2"
    assert watching.attributes["titles"] == ["A Show", "A Film"]
    assert hass.states.get("sensor.plex_watchlist").state == "1"


async def test_card_data(hass, entry, server, hass_ws_client):
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "watch_hub/subscribe"})
    assert (await client.receive_json())["success"]
    message = await client.receive_json()
    assert "secret" not in str(message)
    [service] = message["event"]["services"]
    show, film = service["continue_watching"]
    assert (show["title"], show["episode"], show["progress"]) == (
        "A Show",
        "S2:E3 Pilot",
        0,
    )
    assert show["poster"] == "/api/plex_image_proxy/server-1/900"
    assert (film["progress"], film["minutes_left"]) == (25, 75)
    assert service["watchlist"][0]["poster"] == "https://img.example/abc.jpg"
    # Every proxied image is one the proxy knows
    for path in (show["image"], show["poster"], film["poster"]):
        assert path.rsplit("/", 1)[1] in server.thumbnail_cache

    # A change reaches the open card
    server.plex_server.continueWatching.return_value = []
    await entry.runtime_data.async_refresh()
    message = await client.receive_json()
    assert message["event"]["services"][0]["continue_watching"] == []

    # A failure keeps the last lists and says so
    server.plex_server.continueWatching.side_effect = RequestsConnectionError
    await entry.runtime_data.async_refresh()
    [service] = (await client.receive_json())["event"]["services"]
    assert service["available"] is False
    assert len(service["watchlist"]) == 1

    # An unloaded service disappears
    await hass.config_entries.async_unload(entry.entry_id)
    assert (await client.receive_json())["event"]["services"] == []


async def test_reload_and_unload(hass, entry, plex):
    url = plex.add_js.call_args.args[1]
    assert re.fullmatch(r"/watch_hub/watch-hub-card\.js\?v=[0-9a-f]{12}", url)
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert plex.remove_js.call_args.args[1] == plex.add_js.call_args.args[1]


def test_card_url_follows_content(tmp_path):
    """Browsers keep the card until its address changes."""
    card = tmp_path / "watch-hub-card.js"
    with patch.object(watch_hub, "WWW", tmp_path):
        card.write_text("old")
        old = watch_hub._card_url()
        assert watch_hub._card_url() == old
        card.write_text("new")
        assert watch_hub._card_url() != old


async def test_no_account(hass, entry, server):
    server.account = None
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success
    assert hass.states.get("sensor.plex_watchlist").state == "0"


async def test_retries_until_plex_is_ready(hass, entry):
    hass.data["plex"]["servers"].clear()
    await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_card_is_served(hass, entry, hass_client_no_auth):
    client = await hass_client_no_auth()
    response = await client.get("/watch_hub/watch-hub-card.js")
    assert response.status == 200
    assert "watch-hub-card" in await response.text()


async def test_diagnostics_when_a_service_did_not_load(hass, entry):
    hass.data["plex"]["servers"].clear()
    await hass.config_entries.async_reload(entry.entry_id)
    details = await async_get_config_entry_diagnostics(hass, entry)
    assert details["service"] == "plex"
    assert details["state"] == "setup_retry"
    assert details["reason"]


async def test_diagnostics_of_tmdb_when_it_did_not_load(hass):
    entry = MockConfigEntry(domain="watch_hub", data={"service": "tmdb"})
    entry.add_to_hass(hass)
    details = await async_get_config_entry_diagnostics(hass, entry)
    assert details == {"service": "tmdb", "state": "not_loaded", "reason": None}


async def test_series_that_were_not_started_are_left_out(hass, entry, server):
    server.plex_server.continueWatching.return_value = [
        episode("1", "New", parentIndex=1, index=1),
        episode("2", "Busy", parentIndex=1, index=2),
    ]
    await entry.runtime_data.async_refresh()
    items = entry.runtime_data.data.continue_watching
    assert [item.title for item in items] == ["Busy"]
    details = await async_get_config_entry_diagnostics(hass, entry)
    assert details["not_started"] == 1
