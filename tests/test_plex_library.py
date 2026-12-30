"""Check the assumptions about plexapi and the Plex integration."""

from unittest.mock import MagicMock
from xml.etree import ElementTree

from homeassistant.components.plex.helpers import get_plex_server
from plexapi.myplex import MyPlexAccount
from plexapi.server import PlexServer
from plexapi.video import Episode, Movie, Show

from custom_components.watch_hub.providers.plex import (
    continue_watching_item,
    register_images,
    watchlist_item,
)
from custom_components.watch_hub.seen import FORGET_AFTER


def test_real_episode_object():
    xml = ElementTree.fromstring(
        '<Video type="episode" ratingKey="5" key="/library/metadata/5" title="Two" '
        'grandparentTitle="Show" grandparentRatingKey="4" parentIndex="1" index="2" '
        'grandparentThumb="/t/4" thumb="/t/5" duration="1000000" viewOffset="500000"/>'
    )
    api = MagicMock()
    api.url.side_effect = lambda path, **_: f"http://plex{path}"
    media = Episode(api, xml, initpath="/library/metadata/5")
    item = continue_watching_item(media, "s")
    assert (item.title, item.episode, item.progress) == ("Show", "S1:E2 Two", 50)
    cache = {}
    register_images(media, cache)
    assert cache == {"5": "http://plex/t/5", "4": "http://plex/t/4"}


def test_interfaces_exist():
    assert callable(PlexServer.continueWatching)
    assert callable(MyPlexAccount.watchlist)
    assert callable(get_plex_server)


def watchlist_media(kind, key, title):
    """A title as plex.tv sends it, whose ratingKey isn't a number."""
    xml = ElementTree.fromstring(
        f'<Video type="{kind}" ratingKey="{key}" key="/library/metadata/{key}" '
        f'guid="plex://{kind}/{key}" title="{title}" thumb="https://img.example/1"/>'
    )
    # With its own address as initpath, it doesn't try to reload itself
    return {"movie": Movie, "show": Show}[kind](
        MagicMock(), xml, initpath=f"/library/metadata/{key}"
    )


KEYS = ("5d776b9ad61d1b001f1a0d7e", "65a1b2c3d4e5f60718293a4b")


def test_real_watchlist_ids():
    items = [
        watchlist_item(watchlist_media("movie", KEYS[0], "A Film")),
        watchlist_item(watchlist_media("show", KEYS[1], "A Show")),
    ]
    assert [item.id for item in items] == list(KEYS)
    assert [item.url for item in items] == [
        "https://app.plex.tv/desktop/#!/provider/tv.plex.provider.discover/details"
        f"?key=%2Flibrary%2Fmetadata%2F{key}"
        for key in KEYS
    ]


async def test_marking_one_title_keeps_the_others(hass, entry, server, freezer):
    """When every title had the same id, one mark hid the whole watchlist."""
    server.account.watchlist.return_value = [
        watchlist_media("movie", KEYS[0], "A Film"),
        watchlist_media("movie", KEYS[1], "Another"),
    ]
    coordinator = entry.runtime_data
    # Left behind by a version that gave every title this id
    coordinator.seen._entries[entry.entry_id] = {
        "nan": {
            "marked": 0,
            "episode": None,
            "aired": None,
            "show_id": None,
            "checked": 0,
        }
    }
    await coordinator.async_refresh()
    assert [item.title for item in coordinator.data.watchlist] == ["A Film", "Another"]
    assert coordinator.data.seen == []
    freezer.tick(FORGET_AFTER)
    await coordinator.async_refresh()
    assert "nan" not in coordinator.seen._entries[entry.entry_id]

    coordinator.async_set_seen(KEYS[0], True)
    assert [item.title for item in coordinator.data.watchlist] == ["Another"]
    assert [item.title for item in coordinator.data.seen] == ["A Film"]
