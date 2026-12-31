"""Test Netflix against a simulated website. All credentials here are made up."""

import json
import logging
import shutil
import subprocess
from unittest.mock import patch

import pytest
from aiohttp import web
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yarl import URL

from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.providers import netflix as nf
from custom_components.watch_hub.providers.base import (
    ProviderAuthError,
    ProviderError,
)

SECRET = "FAKE-SECRET"
COOKIES = {"NetflixId": f"v%3D3%26ct%3D{SECRET}-1", "SecureNetflixId": f"{SECRET}-2"}
HEADER = "; ".join(f"{k}={v}" for k, v in COOKIES.items())


def card(
    video_id, kind="Show", typename="PinotStandardBoxshotEntityTreatment", **entity
):
    return {
        "node": {
            "__typename": typename,
            "displayString": f"Title {video_id}",
            "unifiedEntity": {"__typename": kind, "videoId": video_id, **entity},
            "contextualArtwork": {
                "artwork": {"url": f"https://img.example/{video_id}-wide.webp"},
                "artworkHighRes": {"url": f"https://img.example/{video_id}-tall.webp"},
            },
        }
    }


def watching(video_id, **entity):
    return card(video_id, typename=nf.CONTINUE_WATCHING, **entity)


class FakeNetflix:
    """Stands in for NetflixProvider._request."""

    def __init__(self):
        self.active = "guid-a"
        self.status = "CURRENT_MEMBER"
        self.my_list_label = "My List"
        self.refused = set()
        self.activity = []
        self.calls = []
        self.rows = {
            "cw": [
                watching(
                    1,
                    currentEpisode={
                        "title": "Pilot",
                        "number": 3,
                        "parentSeason": {"number": 2},
                        "bookmark": {"position": 600},
                        "runtimeSec": 2400,
                    },
                ),
                watching(2, kind="Movie", bookmark={"position": -1}, runtimeSec=6000),
                watching(3, kind="Game"),
            ],
            "ml": [card(i, isInPlaylist=True) for i in range(100, 160)],
            "other": [card(i, isInPlaylist=i == 100) for i in (100, 500)],
        }

    def page(self):
        cache = {}
        for key in ("other", "cw"):
            edges = []
            for index, edge in enumerate(self.rows[key][:2]):
                node = edge["node"]
                cache[f"E:{key}{index}"] = node["unifiedEntity"]
                cache[f"N:{key}{index}"] = {
                    "__typename": node["__typename"],
                    "unifiedEntity": {"__ref": f"E:{key}{index}"},
                }
                edges.append({"node": {"__ref": f"N:{key}{index}"}})
            if edges:
                cache[f"S:{key}"] = {
                    "__typename": nf.CAROUSEL,
                    "id": key,
                    "displayString": "It's “new” 🎬 " + key,
                    'entities({"first":13})': {"edges": edges},
                }
        cache["Page"] = {
            "id": "PS_1",
            'sections({"first":2})': {
                "edges": [],
                "pageInfo": {"hasNextPage": True, "endCursor": "c1"},
            },
        }
        models = {
            "userInfo": {
                "data": {
                    "membershipStatus": self.status,
                    "userGuid": self.active,
                    "authURL": f"{SECRET}-auth",
                    "note": "a/b 'q' \"d\" \\ é",
                }
            },
            "services": {
                "data": {
                    "memberapi": {
                        "protocol": "https",
                        "hostname": "www.netflix.com",
                        "path": ["/api/m"],
                    }
                }
            },
            "abContext": {
                "data": {"headers": {"X-Netflix.uiVersion": "v1", "X": "no"}}
            },
        }

        def hexed(text):
            return text.replace("/", "\\x2F").replace("'", "\\x27")

        graphql = json.dumps({"data": cache}).replace("\\", "\\\\").replace("'", "\\'")
        return (
            "<script>window.netflix = {}; netflix.reactContext = "
            + hexed(json.dumps({"models": models}))
            + ";</script><script>netflix.reactContext.models.graphql = JSON.parse('"
            + graphql.replace("/", "\\x2F")
            + "');</script><script src=\"https://assets.nflxext.com/web/ffe/"
            'akiraClient.0123456789ab.js"></script>'
        )

    async def request(self, method, url, **kwargs):
        self.calls.append((method, url))
        if url == nf.BROWSE_URL:
            return self.page(), URL(url)
        if "akiraClient" in url:
            return (
                '__meta__:{q:"11111111-1111-1111-1111-111111111111"},kind:"Document",'
                'definitions:[{kind:"OperationDefinition",operation:"query",'
                'name:{kind:"Name",value:"CarouselPage"}'
            ), URL(url)
        if url.endswith("/profiles/switch"):
            self.active = kwargs["params"]["switchProfileGuid"]
            return "{}", URL(url)
        if url == nf.ACTIVITY_URL:
            if self.activity is None:
                raise nf.HttpError("Netflix", 401)
            assert json.loads(kwargs["data"]["param"]) == {"guid": self.active}
            _, _, page, size = json.loads(kwargs["params"]["callPath"])
            viewed = self.activity[page * size : (page + 1) * size]
            value = {"viewedItems": viewed}
            graph = {"aui": {"viewingActivity": {"value": value}}}
            return json.dumps({"jsonGraph": graph}), URL(url)
        assert url == nf.GRAPHQL_URL
        assert kwargs["headers"]["x-netflix.request.client.user.guid"] == self.active
        return json.dumps(self.graphql(kwargs["json"])), URL(url)

    def graphql(self, body):
        name, variables = body["operationName"], body["variables"]
        query_id = body["extensions"]["persistedQuery"]["id"]
        if query_id in self.refused:
            return {"errors": [{"message": "PersistedQueryNotFound"}]}
        if name == "useProfilesSummaryQuery":
            return {
                "data": {
                    "account": {
                        "profiles": [
                            {"guid": "guid-a", "name": "Ada"},
                            {"guid": "guid-b", "name": "Bo"},
                        ]
                    }
                }
            }
        if name == "FetchMoreSections":
            assert variables["sectionsAfterCursor"] == "c1"
            edges = (
                [
                    {
                        "node": {
                            "__typename": nf.CAROUSEL,
                            "_id": "ml",
                            "displayString": self.my_list_label,
                            "entities": {
                                "edges": self.rows["ml"][:13],
                                "totalCount": 60,
                            },
                        }
                    }
                ]
                if self.rows["ml"]
                else []
            )
            return {
                "data": {
                    "page": {
                        "sections": {
                            "edges": edges,
                            "pageInfo": {"hasNextPage": False},
                        }
                    }
                }
            }
        start = int(variables["carouselAfterCursor"] or 0)
        end = start + variables["carouselPageSize"]
        row = self.rows[variables["rowId"]]
        return {
            "data": {
                "node": {
                    "entities": {
                        "edges": row[start:end],
                        "pageInfo": {
                            "hasNextPage": end < len(row),
                            "endCursor": str(end),
                        },
                    }
                }
            }
        }


@pytest.fixture
def site():
    site = FakeNetflix()
    with patch.object(
        nf.NetflixProvider,
        "_request",
        lambda _self, method, url, **kw: site.request(method, url, **kw),
    ):
        yield site


@pytest.fixture
async def netflix_entry(hass, plex, site):
    entry = MockConfigEntry(
        domain="watch_hub",
        title="Netflix (Ada)",
        unique_id="netflix_guid-a",
        data={"service": "netflix", "cookies": dict(COOKIES), "profile_id": "guid-a"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_both_lists(hass, netflix_entry):
    data = netflix_entry.runtime_data.data
    show, film = data.continue_watching
    assert (show.title, show.episode) == ("Title 1", "S2:E3 Pilot")
    assert (show.progress, show.minutes_left) == (25, 30)
    assert (film.type, film.progress) == ("movie", 0)
    assert film.url == "https://www.netflix.com/title/2"
    assert show.poster == "https://img.example/1-tall.webp"
    assert len(data.watchlist) == 60  # over the size of one page
    assert data.watchlist[0].progress is None


async def test_my_list_in_an_unknown_language(hass, netflix_entry, site):
    site.my_list_label = "Listan mín"
    await netflix_entry.runtime_data.async_refresh()
    assert len(netflix_entry.runtime_data.data.watchlist) == 60


async def test_empty_rows(hass, netflix_entry, site):
    site.rows["cw"] = site.rows["ml"] = []
    await netflix_entry.runtime_data.async_refresh()
    assert netflix_entry.runtime_data.last_update_success
    assert netflix_entry.runtime_data.data == nf.WatchData()


async def test_switches_back_to_the_chosen_profile(hass, netflix_entry, site):
    site.active = "guid-b"
    await netflix_entry.runtime_data.async_refresh()
    assert site.active == "guid-a"
    assert netflix_entry.runtime_data.last_update_success


async def test_query_id_fallback(hass, netflix_entry, site):
    site.refused = {"11111111-1111-1111-1111-111111111111"}
    await netflix_entry.runtime_data.async_refresh()
    assert netflix_entry.runtime_data.last_update_success
    site.refused.add(nf.QUERY_IDS["CarouselPage"])
    await netflix_entry.runtime_data.async_refresh()
    assert not netflix_entry.runtime_data.last_update_success
    assert len(netflix_entry.runtime_data.data.watchlist) == 60


async def _add(hass, step="netflix"):
    result = await hass.config_entries.flow.async_init(
        "watch_hub", context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_add(hass, plex, site):
    configure = hass.config_entries.flow.async_configure
    result = await _add(hass)
    result = await configure(result["flow_id"], {"cookies": "NetflixId=only"})
    assert result["errors"] == {"base": "netflix_missing_cookies"}
    site.status = "ANONYMOUS"
    result = await configure(result["flow_id"], {"cookies": HEADER})
    assert result["errors"] == {"base": "netflix_invalid_auth"}
    site.status = "CURRENT_MEMBER"
    result = await configure(result["flow_id"], {"cookies": HEADER})
    assert result["step_id"] == "netflix_profile"
    result = await configure(result["flow_id"], {"profile_id": "guid-b"})
    assert result["title"] == "Netflix (Bo)"
    assert result["data"]["cookies"] == COOKIES
    await hass.async_block_till_done()
    assert site.active == "guid-b"


async def test_sign_in_again(hass, netflix_entry, site):
    site.status = "ANONYMOUS"
    await netflix_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "netflix_reauth"
    site.status = "CURRENT_MEMBER"
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"cookies": HEADER.replace("-1", "-new")}
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert netflix_entry.data["cookies"]["NetflixId"].endswith("-new")
    assert netflix_entry.state is ConfigEntryState.LOADED


async def test_renewed_cookies_are_stored(hass, netflix_entry):
    jar = netflix_entry.runtime_data.provider._session.cookie_jar
    from http.cookies import SimpleCookie

    jar.update_cookies(
        SimpleCookie("NetflixId=renewed; Domain=.netflix.com; Path=/; Secure"),
        URL(nf.BASE_URL),
    )
    await netflix_entry.runtime_data.async_refresh()
    assert netflix_entry.data["cookies"] == {**COOKIES, "NetflixId": "renewed"}


async def test_secrets_stay_in_the_config_entry(
    hass, plex, site, caplog, hass_ws_client
):
    caplog.set_level(logging.DEBUG)
    entry = MockConfigEntry(
        domain="watch_hub",
        title="Netflix (Ada)",
        unique_id="netflix_guid-a",
        data={"service": "netflix", "cookies": dict(COOKIES), "profile_id": "guid-a"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "watch_hub/subscribe"})
    await client.receive_json()
    card_data = await client.receive_json()
    assert card_data["event"]["services"]
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["details"]["rows"]
    states = [state.as_dict() for state in hass.states.async_all()]

    # Also when the page can't be read
    with patch.object(
        site, "page", lambda: f"netflix.reactContext = {{broken {SECRET}}};</script>"
    ):
        await entry.runtime_data.async_refresh()
    assert not entry.runtime_data.last_update_success

    for place in (caplog.text, card_data, diagnostics, states):
        assert SECRET not in str(place)


async def test_cookies_only_go_to_netflix(hass, socket_enabled):
    session = nf.create_session(hass, COOKIES)
    jar = session.cookie_jar
    for url in (nf.BASE_URL, nf.GRAPHQL_URL):
        sent = {k: m.value for k, m in jar.filter_cookies(URL(url)).items()}
        assert sent == COOKIES
    for url in (
        "https://assets.nflxext.com",
        "https://evilnetflix.com",
        "http://www.netflix.com",
    ):
        assert not jar.filter_cookies(URL(url))


@pytest.mark.parametrize(
    ("status", "error"), [(401, ProviderAuthError), (403, ProviderError)]
)
async def test_http_errors(hass, socket_enabled, aiohttp_server, status, error):
    app = web.Application()
    app.router.add_get("/", lambda _: web.Response(status=status))
    server = await aiohttp_server(app)
    provider = nf.NetflixProvider(nf.create_session(hass, COOKIES), COOKIES, None, None)
    with pytest.raises(error) as raised:
        await provider._request("GET", str(server.make_url("/")))
    assert type(raised.value) is not ProviderError


def test_cookie_formats():
    assert nf.parse_cookies(f"Cookie: {HEADER}; OptanonConsent=x") == COOKIES
    export = json.dumps([{"name": k, "value": v} for k, v in COOKIES.items()])
    assert nf.parse_cookies(export) == COOKIES
    for wrong in ("", "[]", "[1]", "{", "[{"):
        with pytest.raises(ValueError):
            nf.parse_cookies(wrong)


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
def test_javascript_escapes_match_a_real_engine():
    literal = r"a\x2Fb \u00e9 \ud83c\udfac \'q\' \"d\" \\ \n\t\v\s\p"
    run = subprocess.run(
        ["node", "-e", f"console.log(JSON.stringify('{literal}'))"],
        capture_output=True,
        text=True,
        check=True,
    )
    expected = json.loads(run.stdout)
    assert nf.decode_js_string(literal) == expected
    assert json.loads('"' + nf.js_object_to_json(literal) + '"') == expected


async def test_last_watched(hass, netflix_entry, site, freezer):
    freezer.move_to("2026-06-15T12:00:00+00:00")
    # The newest first. The film is on the second page, and the rest isn't read.
    site.activity = [
        {"date": 1_781_000_000_000, "movieID": 77, "series": 1},
        {"date": 1_780_000_000_000, "movieID": 78, "series": 1},
        *({"date": 1_779_000_000_000, "movieID": 900 + i} for i in range(50)),
        {"date": 1_778_000_000_000, "movieID": 2},
        *({"date": 1_777_000_000_000, "movieID": 900 + i} for i in range(100)),
    ]
    site.calls.clear()
    coordinator = netflix_entry.runtime_data
    await coordinator.async_refresh()
    times = [item.last_watched for item in coordinator.data.continue_watching]
    assert times == [1_781_000_000, 1_778_000_000]
    assert site.calls.count(("POST", nf.ACTIVITY_URL)) == 2
    details = await async_get_config_entry_diagnostics(hass, netflix_entry)
    activity = details["details"]["viewing_activity"]
    assert activity == {"read": 100, "error": None, "found": 2}


async def test_lists_without_viewing_activity(hass, netflix_entry, site):
    site.activity = None
    coordinator = netflix_entry.runtime_data
    await coordinator.async_refresh()
    # It doesn't ask to sign in again either
    assert coordinator.last_update_success
    assert len(coordinator.data.continue_watching) == 2
    details = await async_get_config_entry_diagnostics(hass, netflix_entry)
    assert "401" in details["details"]["viewing_activity"]["error"]
