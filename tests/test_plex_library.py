"""Check the assumptions about plexapi and the Plex integration."""

from unittest.mock import MagicMock
from xml.etree import ElementTree

from homeassistant.components.plex.helpers import get_plex_server
from plexapi.myplex import MyPlexAccount
from plexapi.server import PlexServer
from plexapi.video import Episode

from custom_components.watch_hub.providers.plex import (
    continue_watching_item,
    register_images,
)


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
