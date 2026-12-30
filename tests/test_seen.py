"""Test titles that are marked as seen, against a simulated Plex and TMDB."""

import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.imdb import DATA_IMDB
from custom_components.watch_hub.providers.base import WatchData, WatchItem
from custom_components.watch_hub.seen import DATA_SEEN, FORGET_AFTER, SeenTitles
from custom_components.watch_hub.tmdb import InvalidKeyError, LookupFailed, Tmdb

from .conftest import episode, movie

TODAY = "2026-06-15"


@pytest.fixture(autouse=True)
def _today(freezer):
    freezer.move_to(f"{TODAY}T12:00:00+00:00")


def show(title="A Show", key="1", **kwargs):
    return WatchItem(
        **{
            "id": key,
            "title": title,
            "type": "show",
            "url": "https://x",
            "imdb_id": "tt0000001",
        }
        | kwargs
    )


def lists(*watchlist, watching=()):
    return WatchData(watchlist=list(watchlist), continue_watching=list(watching))


def shown(seen, data):
    data = seen.apply("e", data)
    return [item.id for item in data.watchlist], [item.id for item in data.seen]


class FakeTmdb:
    def __init__(self, season=1, aired="2026-06-01"):
        self.show_id = 7
        self.last = SimpleNamespace(season=season, aired=aired)
        self.error = None
        self.calls = 0

    async def async_show_id(self, imdb_id):
        return self.show_id

    async def async_last_episode(self, show_id):
        self.calls += 1
        if self.error:
            raise self.error
        return self.last


# --- New episodes ------------------------------------------------------------


async def test_series_returns_with_a_new_episode(hass, freezer):
    seen, tmdb, data = SeenTitles(hass), FakeTmdb(), lists(show(), show("B", "2"))
    seen.mark("e", data.watchlist[0], data)
    await seen.async_check("e", data, tmdb)
    assert shown(seen, data) == (["2"], ["1"])

    # Once a day is enough
    await seen.async_check("e", data, tmdb)
    assert tmdb.calls == 1
    freezer.tick(timedelta(days=1))
    await seen.async_check("e", data, tmdb)
    assert tmdb.calls == 2
    assert shown(seen, data) == (["2"], ["1"])

    # Out on the day it was marked, but not yet at the time
    tmdb.last.aired = TODAY
    freezer.tick(timedelta(days=1))
    await seen.async_check("e", data, tmdb)
    assert shown(seen, data) == (["1", "2"], [])


@pytest.mark.parametrize(
    ("aired", "returns"), [("2026-06-01", False), (TODAY, False), ("2026-06-16", True)]
)
async def test_tmdb_was_away_at_first(hass, freezer, aired, returns):
    """What came out before the first answer is new as well."""
    seen, tmdb, data = SeenTitles(hass), FakeTmdb(aired=aired), lists(show())
    seen.mark("e", data.watchlist[0], data)
    tmdb.error = LookupFailed("away")
    await seen.async_check("e", data, tmdb)
    tmdb.error = None
    freezer.tick(timedelta(days=3))
    await seen.async_check("e", data, tmdb)
    assert bool(shown(seen, data)[0]) is returns


@pytest.mark.parametrize(
    ("season", "aired", "returns"),
    [(2, "2026-06-20", False), (1, "2026-06-20", True), (1, "2026-06-01", False)],
)
async def test_season_on_its_own(hass, freezer, season, aired, returns):
    """The next season doesn't bring back the one that was seen."""
    seen, tmdb, data = SeenTitles(hass), FakeTmdb(), lists(show("Elle - Seizoen 1"))
    seen.mark("e", data.watchlist[0], data)
    await seen.async_check("e", data, tmdb)
    tmdb.last = SimpleNamespace(season=season, aired=aired)
    freezer.tick(timedelta(days=7))
    await seen.async_check("e", data, tmdb)
    assert bool(shown(seen, data)[0]) is returns


async def test_nothing_to_look_up(hass):
    """Films and titles without an IMDb id aren't sent to TMDB."""
    seen, tmdb = SeenTitles(hass), FakeTmdb()
    data = lists(show(type="movie"), show(key="2", imdb_id=None))
    for item in data.watchlist:
        seen.mark("e", item, data)
    await seen.async_check("e", data, tmdb)
    assert tmdb.calls == 0


@pytest.mark.parametrize("missing", ["show_id", "last"])
async def test_unknown_to_tmdb(hass, missing):
    seen, tmdb, data = SeenTitles(hass), FakeTmdb(), lists(show())
    setattr(tmdb, missing, None)
    seen.mark("e", data.watchlist[0], data)
    await seen.async_check("e", data, tmdb)
    assert shown(seen, data) == ([], ["1"])


async def test_refused_key(hass):
    seen, tmdb, data = SeenTitles(hass), FakeTmdb(), lists(show())
    seen.mark("e", data.watchlist[0], data)
    tmdb.error = InvalidKeyError("no")
    with pytest.raises(InvalidKeyError):
        await seen.async_check("e", data, tmdb)


async def test_diagnostics(hass):
    """Every reason not to follow a title has its own count."""
    film, unmatched = show(key="film", type="movie"), show(key="no-id", imdb_id=None)
    unknown, followed, new = show(key="unknown"), show(key="ok"), show(key="new")
    seen, tmdb = SeenTitles(hass), FakeTmdb()
    data = lists(film, unmatched, unknown, followed, new)

    async def check(item):
        seen.mark("e", item, data)
        await seen.async_check("e", lists(item), tmdb)

    for item in (film, unmatched, followed):
        await check(item)
    tmdb.show_id = None
    await check(unknown)
    seen.mark("e", new, data)
    assert seen.diagnostics("e", seen.apply("e", data)) == {
        "titles": 5,
        "films": 1,
        "series": 4,
        "series_without_imdb_id": 1,
        "series_not_checked_yet": 1,
        "series_not_on_tmdb": 1,
        "series_with_last_episode": 1,
    }
    # One that returned while the lists still have it
    before = seen.apply("e", data)
    seen.unmark("e", "ok")
    assert seen.diagnostics("e", before)["series"] == 3


async def test_put_back_during_a_check(hass):
    seen, tmdb, data = SeenTitles(hass), FakeTmdb(), lists(show())
    seen.mark("e", data.watchlist[0], data)

    async def last(show_id):
        seen.unmark("e", "1")
        return tmdb.last

    tmdb.async_last_episode = last
    await seen.async_check("e", data, tmdb)
    assert shown(seen, data) == (["1"], [])


# --- Continue watching -------------------------------------------------------


def watching(label, title="A Show", **kwargs):
    return show(title, "ep", episode=label, imdb_id=None, **kwargs)


@pytest.mark.parametrize(
    ("before", "after", "returns"),
    [
        ([], [watching("S2:E1")], True),
        ([watching("S1:E8")], [watching("S2:E1")], True),
        ([watching("S1:E8")], [watching("S1:E8")], False),
        ([watching("S1:E8")], [], False),
        ([], [watching("S2:E1", "Other")], False),
        ([], [watching(None, type="movie")], False),
        ([], [show("A Show", "ep", episode="S1:E1", imdb_id="tt0000009")], False),
        ([], [show("Een serie", "ep", episode="S1:E1")], True),
    ],
)
async def test_returns_by_continue_watching(hass, freezer, before, after, returns):
    seen, data = SeenTitles(hass), lists(show(), watching=before)
    seen.mark("e", data.watchlist[0], data)
    freezer.tick(timedelta(hours=2))
    data = lists(show(), watching=after)
    seen.async_update_lists("e", data)
    assert bool(shown(seen, data)[0]) is returns


async def test_continue_watching_catches_up(hass, freezer):
    """The service can tell about the last episode after it was marked."""
    seen, data = SeenTitles(hass), lists(show(), watching=[watching("S1:E7")])
    seen.mark("e", data.watchlist[0], data)
    data = lists(show(), watching=[watching("S1:E8")])
    for _ in range(4):
        freezer.tick(timedelta(minutes=30))
        seen.async_update_lists("e", data)
    assert shown(seen, data) == ([], ["1"])


async def test_other_season_in_continue_watching(hass, freezer):
    first, second = show("Elle - Seizoen 1", "s1"), show("Elle", "s2", episode="S 2")
    seen, data = SeenTitles(hass), lists(first)
    seen.mark("e", first, data)
    freezer.tick(timedelta(hours=2))
    data = lists(first, watching=[second])
    seen.async_update_lists("e", data)
    assert shown(seen, data) == ([], ["s1"])


async def test_removed_at_the_service(hass, freezer):
    """Added again, a title shows up. A short absence may be a hiccup."""
    seen, data = SeenTitles(hass), lists(show(), show("B", "2"))
    seen.mark("e", data.watchlist[0], data)
    seen.async_update_lists("e", lists())
    assert shown(seen, data) == (["2"], ["1"])
    without = lists(show("B", "2"))
    seen.async_update_lists("e", without)
    freezer.tick(FORGET_AFTER - 60)
    seen.async_update_lists("e", without)
    assert shown(seen, data) == (["2"], ["1"])
    # Back in time, so the next time it is missing counts from the start
    seen.async_update_lists("e", data)
    freezer.tick(3600)
    seen.async_update_lists("e", without)
    assert shown(seen, data) == (["2"], ["1"])
    freezer.tick(FORGET_AFTER)
    # An empty list says nothing, however long it lasts
    seen.async_update_lists("e", lists())
    assert shown(seen, data) == (["2"], ["1"])
    seen.async_update_lists("e", without)
    assert shown(seen, data) == (["1", "2"], [])


# --- TMDB --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"last_episode_to_air": {"season_number": 2, "air_date": "2026-01-02"}}, 2),
        ({"last_episode_to_air": {"season_number": 0, "air_date": "2026-01-02"}}, None),
        ({"last_episode_to_air": {"season_number": 2, "air_date": None}}, None),
        ({"last_episode_to_air": None}, None),
    ],
)
async def test_last_episode(hass, aioclient_mock, answer, expected):
    aioclient_mock.get(re.compile("/3/tv/7"), json=answer)
    tmdb = Tmdb(seen_session(hass), "key")
    last = await tmdb.async_last_episode(7)
    assert (last and last.season) == expected


def seen_session(hass):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    return async_get_clientsession(hass)


async def test_show_id_and_strange_answers(hass, aioclient_mock):
    aioclient_mock.get(re.compile("/find/tt1"), json={"tv_results": [{"id": 7}]})
    aioclient_mock.get(re.compile("/find/tt2"), json={"tv_results": []})
    aioclient_mock.get(re.compile("/find/tt3"), json=["?"])
    aioclient_mock.get(re.compile("/tv/"), json={})
    tmdb = Tmdb(seen_session(hass), "key")
    assert await tmdb.async_show_id("tt1") == 7
    assert await tmdb.async_show_id("tt2") is None
    with pytest.raises(LookupFailed):
        await tmdb.async_show_id("tt3")
    with pytest.raises(LookupFailed):
        await tmdb.async_last_episode(7)


# --- The whole way -----------------------------------------------------------


async def test_card(hass, entry, server, hass_ws_client):
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "watch_hub/subscribe"})
    await client.receive_json()
    await client.receive_json()

    async def set_seen(seen, item_id="abc", entry_id=entry.entry_id):
        await client.send_json_auto_id(
            {
                "type": "watch_hub/set_seen",
                "entry_id": entry_id,
                "item_id": item_id,
                "seen": seen,
            }
        )
        return await client.receive_json()

    def titles(message, key):
        return [i["title"] for i in message["event"]["services"][0][key]]

    message = await set_seen(True)
    assert (titles(message, "watchlist"), titles(message, "seen")) == ([], ["Later"])
    assert (await client.receive_json())["success"]
    state = hass.states.get("sensor.plex_watchlist")
    assert (state.state, state.attributes["titles"]) == ("0", [])
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["seen"]["titles"] == 1
    assert "Later" not in str(diagnostics)

    # A refresh doesn't bring it back
    await entry.runtime_data.async_refresh()
    assert hass.states.get("sensor.plex_watchlist").state == "0"

    message = await set_seen(False)
    assert (titles(message, "watchlist"), titles(message, "seen")) == (["Later"], [])
    assert (await client.receive_json())["success"]

    for wrong in ({"item_id": "nope"}, {"entry_id": "nope"}):
        assert (await set_seen(True, **wrong))["error"]["code"] == "not_found"


async def test_actions(hass, entry):
    async def call(action, **data):
        await hass.services.async_call("watch_hub", action, data, blocking=True)
        return hass.states.get("sensor.plex_watchlist").state

    assert await call("mark_seen", title="later") == "0"
    with pytest.raises(ServiceValidationError):
        await call("mark_seen", title="later")
    assert await call("unmark_seen", title="Later") == "1"
    with pytest.raises(ServiceValidationError):
        await call("unmark_seen", title="Later")
    with pytest.raises(ServiceValidationError):
        await call("mark_seen", title="Later", config_entry_id="other")
    assert await call("mark_seen", title="Later", config_entry_id=entry.entry_id) == "0"


async def test_kept_and_forgotten(hass, entry, hass_storage, freezer):
    entry.runtime_data.async_set_seen("abc", True)
    await hass.config_entries.async_reload(entry.entry_id)
    assert hass.states.get("sensor.plex_watchlist").state == "0"

    again = SeenTitles(hass)
    await hass.data[DATA_SEEN]._store.async_save(hass.data[DATA_SEEN]._entries)
    await again.async_load()
    assert again.diagnostics(entry.entry_id, WatchData())["titles"] == 1

    await hass.config_entries.async_remove(entry.entry_id)
    forgotten = hass.data[DATA_SEEN].diagnostics(entry.entry_id, WatchData())
    assert forgotten["titles"] == 0


async def test_with_tmdb(hass, entry, server, freezer, monkeypatch):
    """From the button to the return, through the ratings that find the title."""
    server.account.watchlist.return_value = [
        movie("abc", "Later"),
        movie("def", "Series", type="show"),
    ]
    await entry.runtime_data.async_refresh()
    aired = "2026-06-01"

    async def answer(self, path, **params):
        if path.startswith("search/tv"):
            name = params["query"]
            return {"results": [{"id": 7, "name": name, "vote_count": 5000}]}
        if path == "tv/7":
            return {
                "external_ids": {"imdb_id": "tt0000007"},
                "last_episode_to_air": {"season_number": 1, "air_date": aired},
            }
        if path == "find/tt0000007":
            return {"tv_results": [{"id": 7}]}
        return {}

    async def nothing(*args):
        return {}

    monkeypatch.setattr(Tmdb, "_get", answer)
    monkeypatch.setattr("custom_components.watch_hub.imdb.async_wikidata_ids", nothing)
    monkeypatch.setattr(
        "custom_components.watch_hub.imdb.ImdbRatings._update_ratings", nothing
    )
    ratings = MockConfigEntry(
        domain="watch_hub", data={"service": "tmdb", "api_key": "key"}
    )
    ratings.add_to_hass(hass)
    assert await hass.config_entries.async_setup(ratings.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert DATA_IMDB in hass.data

    async def later(**time_passed):
        freezer.tick(timedelta(**time_passed))
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done(wait_background_tasks=True)
        return hass.states.get("sensor.plex_watchlist").attributes["titles"]

    entry.runtime_data.async_set_seen("def", True)
    await hass.async_block_till_done(wait_background_tasks=True)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["seen"] == {
        "titles": 1,
        "films": 0,
        "series": 1,
        "series_without_imdb_id": 0,
        "series_not_checked_yet": 0,
        "series_not_on_tmdb": 0,
        "series_with_last_episode": 1,
    }
    assert await later(days=2) == ["Later"]
    aired = "2026-06-18"
    assert await later(days=2) == ["Later", "Series"]


async def test_continue_watching_of_a_service(hass, entry, server, freezer):
    server.account.watchlist.return_value = [movie("def", "A Show", type="show")]
    await entry.runtime_data.async_refresh()
    entry.runtime_data.async_set_seen("def", True)
    freezer.tick(timedelta(hours=2))
    await entry.runtime_data.async_refresh()
    assert hass.states.get("sensor.plex_watchlist").state == "0"
    server.plex_server.continueWatching.return_value = [
        episode(5, "A Show", parentIndex=3, index=1)
    ]
    await entry.runtime_data.async_refresh()
    assert hass.states.get("sensor.plex_watchlist").state == "1"
