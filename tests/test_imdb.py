"""Test the IMDb ratings against simulated websites. The key is made up."""

import gzip
import json
import os
import re
import time
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.watch_hub import imdb
from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.providers import apple_tv, netflix, skyshowtime
from custom_components.watch_hub.providers.base import WatchItem, release_year
from custom_components.watch_hub.providers.plex import (
    continue_watching_item,
    watchlist_item,
)

KEY = "FAKE-SECRET-key"
SHOW_GUID = "5d9c086c46115600200aa2fe"


def item(title="Dune", kind="movie", **kwargs):
    return WatchItem(id="1", title=title, type=kind, url="https://x", **kwargs)


def result(key, title="Dune", date="2021-09-15", votes=10_000, **kwargs):
    return {
        "id": key,
        "title": title,
        "release_date": date,
        "vote_count": votes,
    } | kwargs


# --- Matching ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("wanted", "results", "expected"),
    [
        (item(), [result(1)], 1),
        (item(), [], None),
        (item(), [result(1, "Dune: Part Two")], None),
        # Two well-known films: only the year can tell
        (item(), [result(1), result(2, date="1984-12-14", votes=3000)], None),
        (item(year=1984), [result(1), result(2, date="1984-12-14", votes=9)], 2),
        (item(year=2020), [result(1)], 1),
        (item(year=1999), [result(1)], None),
        # An old film that nobody knows doesn't count, a new one does
        (item(), [result(1), result(2, date="1950-01-01", votes=3)], 1),
        (item(), [result(1), result(2, date="", votes=0)], 1),
        (item(), [result(1), result(2, date="2026-12-01", votes=3)], None),
        # The year of a series may be that of its newest season
        (item(kind="show", year=2025), [result(1)], 1),
        # The title can be the original one
        (item("Shōgun"), [result(1, "Shogun")], 1),
        (
            item("La casa de papel"),
            [result(1, "X", original_name="La Casa de Papel")],
            1,
        ),
        (item("Law & Order"), [result(1, "Law and Order")], 1),
        (item("Ocean's Eleven"), [result(1, "Ocean\u2019s Eleven")], 1),
        (item("!!!"), [result(1, "???")], None),
    ],
)
def test_pick_match(wanted, results, expected):
    assert imdb.pick_match(wanted, results, 2026) == expected


def test_release_year():
    assert release_year(2021) == 2021
    assert release_year("2022-02-18T00:00:00Z") == 2022
    assert release_year(1_645_142_400_000) == 2022
    for value in (None, "", "soon", True, 0, 5, 1e300, float("nan"), {}):
        assert release_year(value) is None


# --- What the services tell --------------------------------------------------


def _plex(xml):
    data = ElementTree.fromstring(xml)
    return SimpleNamespace(
        **{
            "_data": data,
            "type": data.get("type"),
            "ratingKey": 5,
            "title": "T",
            "duration": None,
            "thumb": "",
            "grandparentTitle": "Show",
            "grandparentRatingKey": 4,
            "parentIndex": 1,
            "index": 2,
        }
    )


def test_plex_ids():
    movie = watchlist_item(
        _plex(
            '<Video type="movie" guid="plex://movie/abc" year="2021">'
            '<Guid id="tmdb://1"/><Guid id="imdb://tt1160419"/></Video>'
        )
    )
    assert (movie.year, movie.catalog_id, movie.imdb_id) == (2021, "abc", "tt1160419")
    # The ids and the year of an episode are not those of the series
    show = continue_watching_item(
        _plex(
            '<Video type="episode" guid="plex://episode/e" year="2024" '
            f'grandparentGuid="plex://show/{SHOW_GUID}"><Guid id="imdb://tt99999"/></Video>'
        ),
        "s",
    )
    assert (show.year, show.catalog_id, show.imdb_id) == (None, SHOW_GUID, None)
    local = watchlist_item(_plex('<Video type="movie" guid="local://3"/>'))
    assert (local.year, local.catalog_id, local.imdb_id) == (None, None, None)


def test_other_services_ids():
    def apple(kind, **extra):
        raw = {"type": kind, "id": "i", "releaseDate": 1_645_142_400_000, **extra}
        parsed = apple_tv.parse_item(raw, with_progress=False)
        return parsed.year, parsed.catalog_id

    assert apple("Show") == (2022, "i")
    assert apple("Episode", showId="s") == (None, "s")
    assert apple("Episode") == (None, None)

    def sky(kind):
        raw = {"type": kind, "id": "i", "year": 2022}
        return skyshowtime.parse_item(raw, with_progress=False).year

    assert sky("ASSET/PROGRAMME") == 2022
    assert sky("ASSET/EPISODE") is None

    def net(kind):
        raw = {"unifiedEntity": {"__typename": kind, "videoId": 7}}
        return netflix.parse_item(raw, with_progress=False).catalog_id

    assert net("Show") == "7"
    assert net("Episode") is None


# --- The whole way -----------------------------------------------------------


class FakeSites:
    """Stands in for TMDB, Wikidata and IMDb."""

    def __init__(self, mock):
        self.mock = mock
        self.tmdb_status = 200
        self.wikidata_status = 200
        self.ratings_status = 200
        self.wikidata = {}
        self.searches = {
            "Later": [result(10, "Later")],
            "A Film": [result(11, "A Film")],
            "A Show": [result(12, "A Show")],
        }
        self.ids = {10: "tt0000010", 11: "tt0000011", 12: None}
        self.ratings = {"tt0000010": (8.6, 1234), "tt0000011": (5.0, 50)}
        for host in ("api.themoviedb.org", "query.wikidata.org", "datasets.imdbws.com"):
            mock.get(
                re.compile(f"^https://{re.escape(host)}/"), side_effect=self.answer
            )

    def calls(self, text):
        return [url for _, url, *_ in self.mock.mock_calls if text in str(url)]

    async def answer(self, method, url, data):
        def reply(status, body=b""):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            return AiohttpClientMockResponse(method, url, status=status, response=body)

        if url.host == "datasets.imdbws.com":
            lines = ["tconst\taverageRating\tnumVotes"]
            lines += [f"{k}\t{r}\t{v}" for k, (r, v) in self.ratings.items()]
            text = "\n".join(lines) + "\n"
            return reply(self.ratings_status, gzip.compress(text.encode()))
        if url.host == "query.wikidata.org":
            rows = [
                {
                    "property": {"value": f"http://www.wikidata.org/prop/direct/{p}"},
                    "id": {"value": i},
                    "imdb": {"value": value},
                }
                for (p, i), values in self.wikidata.items()
                if f'(wdt:{p} "{i}")' in url.query["query"]
                for value in values
            ]
            return reply(self.wikidata_status, {"results": {"bindings": rows}})
        if self.tmdb_status != 200:
            return reply(self.tmdb_status, {})
        if "/search/" in url.path:
            return reply(200, {"results": self.searches.get(url.query["query"], [])})
        if url.path.endswith("/external_ids"):
            return reply(200, {"imdb_id": self.ids[int(url.path.split("/")[-2])]})
        return reply(200, {})


@pytest.fixture
def sites(aioclient_mock, tmp_path, monkeypatch):
    # An absolute path takes the place of the cache directory
    path = tmp_path / "cache" / "ratings.gz"
    monkeypatch.setattr(imdb, "RATINGS_FILE", str(path))
    sites = FakeSites(aioclient_mock)
    sites.path = path
    return sites


async def settle(hass):
    await hass.async_block_till_done(wait_background_tasks=True)


async def add_ratings(hass):
    entry = MockConfigEntry(
        domain="watch_hub",
        title="IMDb ratings",
        unique_id="imdb",
        data={"service": "imdb", "api_key": KEY},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await settle(hass)
    return entry


def found(entry):
    data = entry.runtime_data.data
    return {
        i.title: (i.imdb_id, i.imdb_rating, i.imdb_votes)
        for i in (*data.continue_watching, *data.watchlist)
    }


async def test_ratings(hass, entry, sites, hass_ws_client, caplog):
    # Nothing leaves the house before the ratings are added
    assert found(entry)["Later"] == (None, None, None)
    assert not sites.mock.mock_calls

    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "watch_hub/subscribe"})
    await client.receive_json()
    await client.receive_json()
    ratings = await add_ratings(hass)
    assert found(entry) == {
        "Later": ("tt0000010", 8.6, 1234),
        "A Film": ("tt0000011", 5.0, 50),
        "A Show": (None, None, None),
    }
    # The card gets them, and no service that isn't one
    [service] = (await client.receive_json())["event"]["services"]
    assert service["watchlist"][0]["imdb_rating"] == 8.6

    # Known titles aren't looked up again, not even the one without an id
    calls = len(sites.mock.mock_calls)
    await entry.runtime_data.async_refresh()
    await settle(hass)
    assert len(sites.mock.mock_calls) == calls
    assert found(entry)["Later"] == ("tt0000010", 8.6, 1234)

    for each in (entry, ratings):
        text = str(await async_get_config_entry_diagnostics(hass, each))
        assert KEY not in text
        assert "Later" not in text
    assert KEY not in caplog.text

    # Without the entry the ratings go away, and the lists stay
    assert await hass.config_entries.async_unload(ratings.entry_id)
    assert found(entry)["Later"] == (None, None, None)


async def test_new_ratings_every_day(hass, entry, sites):
    await add_ratings(hass)
    sites.ratings["tt0000010"] = (9.0, 2000)
    old = time.time() - 2 * imdb.DAY
    os.utime(sites.path, (old, old))

    # An old file is better than none when IMDb is away
    sites.ratings_status = 503
    await entry.runtime_data.async_refresh()
    await settle(hass)
    assert found(entry)["Later"] == ("tt0000010", 8.6, 1234)
    tries = len(sites.calls("datasets"))
    await entry.runtime_data.async_refresh()
    await settle(hass)
    assert len(sites.calls("datasets")) == tries

    sites.ratings_status = 200
    hass.data[imdb.DATA_IMDB]._ratings_failed = float("-inf")
    await entry.runtime_data.async_refresh()
    await settle(hass)
    assert found(entry)["Later"] == ("tt0000010", 9.0, 2000)


async def test_wikidata_comes_first(hass, entry, sites, server):
    media = server.account.watchlist.return_value[0]
    media._data = ElementTree.fromstring('<Video guid="plex://movie/abc"/>')
    sites.wikidata = {("P11460", "abc"): ["tt0000011"]}
    await entry.runtime_data.async_refresh()
    await add_ratings(hass)
    assert found(entry)["Later"][0] == "tt0000011"
    assert not sites.calls("query=Later")


@pytest.mark.parametrize("problem", ["down", "ambiguous"])
async def test_wikidata_does_not_know(hass, entry, sites, server, problem):
    media = server.account.watchlist.return_value[0]
    media._data = ElementTree.fromstring('<Video guid="plex://movie/abc"/>')
    if problem == "down":
        sites.wikidata_status = 429
    else:
        sites.wikidata = {("P11460", "abc"): ["tt0000011", "tt0000012"]}
    await entry.runtime_data.async_refresh()
    await add_ratings(hass)
    assert found(entry)["Later"][0] == "tt0000010"


async def test_tmdb_down_is_tried_again(hass, entry, sites):
    sites.tmdb_status = 500
    await add_ratings(hass)
    assert found(entry)["Later"][0] is None
    sites.tmdb_status = 200
    await entry.runtime_data.async_refresh()
    await settle(hass)
    assert found(entry)["Later"][1] == 8.6


async def test_refused_key(hass, entry, sites):
    sites.tmdb_status = 401
    ratings = await add_ratings(hass)
    [flow] = hass.config_entries.flow.async_progress()
    assert (flow["context"]["source"], flow["step_id"]) == (
        SOURCE_REAUTH,
        "imdb_reauth",
    )
    calls = len(sites.calls("themoviedb"))
    await entry.runtime_data.async_refresh()
    await settle(hass)
    assert len(sites.calls("themoviedb")) == calls

    configure = hass.config_entries.flow.async_configure
    answer = await configure(flow["flow_id"], {"api_key": "wrong"})
    assert answer["errors"] == {"base": "imdb_invalid_auth"}
    sites.tmdb_status = 200
    answer = await configure(flow["flow_id"], {"api_key": " new "})
    assert answer["reason"] == "reauth_successful"
    await settle(hass)
    assert ratings.data["api_key"] == "new"
    assert found(entry)["Later"][1] == 8.6


async def test_add(hass, plex, sites):
    async def start():
        flow = hass.config_entries.flow
        menu = await flow.async_init("watch_hub", context={"source": SOURCE_USER})
        return await flow.async_configure(menu["flow_id"], {"next_step_id": "imdb"})

    form = await start()
    assert form["type"] is FlowResultType.FORM
    sites.tmdb_status = 503
    configure = hass.config_entries.flow.async_configure
    answer = await configure(form["flow_id"], {"api_key": KEY})
    assert answer["errors"] == {"base": "imdb_cannot_connect"}
    sites.tmdb_status = 200
    answer = await configure(form["flow_id"], {"api_key": KEY})
    assert answer["type"] is FlowResultType.CREATE_ENTRY
    assert answer["data"] == {"service": "imdb", "api_key": KEY}
    assert (await start())["reason"] == "already_configured"


async def test_both_kinds_of_key(sites, hass):
    session = imdb.async_get_clientsession(hass)
    await imdb.Tmdb(session, "short").async_check()
    await imdb.Tmdb(session, "e" * 200).async_check()
    (_, short, _, _), (_, long, _, headers) = sites.mock.mock_calls
    assert short.query["api_key"] == "short"
    assert "api_key" not in long.query
    assert headers["Authorization"] == f"Bearer {'e' * 200}"


def test_every_service_has_texts_and_properties():
    """Wikidata properties are for item types, and look like properties."""
    from custom_components.watch_hub.providers import PROVIDERS, base

    known = {provider.key: provider for provider in base.Provider.__subclasses__()}
    assert known.keys() >= PROVIDERS.keys()
    for provider in known.values():
        for kind, name in provider.wikidata_properties.items():
            assert kind in ("movie", "show")
            assert re.fullmatch(r"P\d+", name)
