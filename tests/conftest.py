"""Fixtures: a fake Plex server behind a loaded Plex entry."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

SERVER_ID = "server-1"


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    """Load the integration from this repository."""


def movie(key, title, **kwargs):
    return SimpleNamespace(
        **{
            "type": "movie",
            "ratingKey": key,
            "title": title,
            "duration": 6_000_000,
            "viewOffset": 1_500_000,
            "thumb": f"https://img.example/{key}.jpg",
            "thumbUrl": f"http://plex/{key}?X-Plex-Token=secret",
        }
        | kwargs
    )


def episode(key, show, **kwargs):
    return SimpleNamespace(
        **{
            "type": "episode",
            "ratingKey": key,
            "title": "Pilot",
            "duration": 3_000_000,
            "viewOffset": 0,
            "grandparentTitle": show,
            "grandparentRatingKey": 900,
            "grandparentThumb": "/thumb/900",
            "parentIndex": 2,
            "index": 3,
            "thumbUrl": f"http://plex/{key}?X-Plex-Token=secret",
            "url": lambda path: f"http://plex{path}?X-Plex-Token=secret",
        }
        | kwargs
    )


@pytest.fixture
def server():
    server = MagicMock()
    server.thumbnail_cache = {}
    server.plex_server.continueWatching.return_value = [
        episode(1, "A Show"),
        movie(2, "A Film"),
        SimpleNamespace(type="track", ratingKey=3),
    ]
    server.account.watchlist.return_value = [movie("abc", "Later")]
    return server


@pytest.fixture
async def plex(hass, server):
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(
        domain="plex", unique_id=SERVER_ID, data={"server": "Living room NAS"}
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    hass.data["plex"] = {"servers": {SERVER_ID: server}}
    # Don't start the real integrations
    hass.config.components |= {"plex", "frontend"}
    hass.data.setdefault("frontend_extra_module_url", MagicMock())
    with (
        patch("custom_components.watch_hub.add_extra_js_url") as add,
        patch("custom_components.watch_hub.remove_extra_js_url") as remove,
    ):
        yield SimpleNamespace(entry=entry, add_js=add, remove_js=remove)


@pytest.fixture
async def entry(hass, plex):
    entry = MockConfigEntry(
        domain="watch_hub",
        title="Plex",
        unique_id=f"plex_{SERVER_ID}",
        data={"service": "plex", "server_id": SERVER_ID},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
