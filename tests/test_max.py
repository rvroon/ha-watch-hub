"""Test HBO Max against a simulated backend. All secrets here are made up.

The answers are shaped like Max's: device-link login, a signing key handed out
at runtime, and a JSON:API "my stuff" page with the two lists.
"""

import asyncio
import json
import logging

import pytest
from aiohttp import web
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.providers import max as max_mod
from custom_components.watch_hub.providers.max_signature import sign_request

# The token carries a made-up secret, so a leak would show up in a test
TOKEN = "FAKE-SECRET-token"
USER_ID = "USERID:bolt:abc"
PROFILE_A = "profile-a"
PROFILE_B = "profile-b"


def _doc():
    """A 'my stuff' page: a watchlist of 2 (one duplicated) and 2 in progress."""
    return {
        "data": {"id": "page", "type": "page"},
        "included": [
            {
                "id": "rail-wl",
                "type": "collection",
                "attributes": {"name": "my-stuff-page-rail-my-list"},
                "relationships": {
                    "items": {
                        "data": [
                            {"id": "ci-series", "type": "collectionItem"},
                            {"id": "ci-movie", "type": "collectionItem"},
                            {"id": "ci-series", "type": "collectionItem"},
                        ]
                    }
                },
            },
            {
                "id": "rail-cw",
                "type": "collection",
                "attributes": {"name": "my-stuff-page-rail-continue-watching"},
                "relationships": {
                    "items": {
                        "data": [
                            {"id": "ci-ep", "type": "collectionItem"},
                            {"id": "ci-cwmovie", "type": "collectionItem"},
                        ]
                    }
                },
            },
            {
                "id": "ci-series",
                "type": "collectionItem",
                "relationships": {"show": {"data": {"id": "show-series"}}},
            },
            {
                "id": "ci-movie",
                "type": "collectionItem",
                "relationships": {"show": {"data": {"id": "show-movie"}}},
            },
            {
                "id": "ci-ep",
                "type": "collectionItem",
                "relationships": {"video": {"data": {"id": "video-ep"}}},
            },
            {
                "id": "ci-cwmovie",
                "type": "collectionItem",
                "relationships": {"video": {"data": {"id": "video-movie"}}},
            },
            {
                "id": "show-series",
                "type": "show",
                "attributes": {"name": "A Series", "showType": "SERIES"},
                "relationships": {
                    "routes": {"data": [{"id": "route-series"}]},
                    "images": {"data": [{"id": "img-wide"}, {"id": "img-poster"}]},
                },
            },
            {
                "id": "show-movie",
                "type": "show",
                "attributes": {"name": "A Movie", "showType": "MOVIE"},
                "relationships": {"routes": {"data": [{"id": "route-movie"}]}},
            },
            {
                "id": "route-series",
                "type": "route",
                "attributes": {"url": "/show/aaa"},
            },
            {
                "id": "route-movie",
                "type": "route",
                "attributes": {"url": "/feature/bbb"},
            },
            {
                "id": "img-wide",
                "type": "image",
                "attributes": {"kind": "default-wide", "src": "https://img/wide.jpg"},
            },
            {
                "id": "img-poster",
                "type": "image",
                "attributes": {"kind": "default", "src": "https://img/poster.jpg"},
            },
            {
                "id": "video-ep",
                "type": "video",
                "attributes": {
                    "name": "Pilot",
                    "materialType": "EPISODE",
                    "seasonNumber": 2,
                    "episodeNumber": 3,
                    "viewingHistory": {"position": 600000, "viewed": True},
                },
                "relationships": {
                    "show": {"data": {"id": "show-ep"}},
                    "edit": {"data": {"id": "edit-ep"}},
                    "images": {"data": [{"id": "img-ep"}]},
                },
            },
            {
                "id": "show-ep",
                "type": "show",
                "attributes": {"name": "The Show", "showType": "SERIES"},
                "relationships": {"routes": {"data": [{"id": "route-ep"}]}},
            },
            {"id": "route-ep", "type": "route", "attributes": {"url": "/show/ccc"}},
            {"id": "edit-ep", "type": "edit", "attributes": {"duration": 2400000}},
            {
                "id": "img-ep",
                "type": "image",
                "attributes": {"kind": "default-wide", "src": "https://img/ep.jpg"},
            },
            {
                "id": "video-movie",
                "type": "video",
                "attributes": {
                    "name": "A Watched Movie",
                    "materialType": "FEATURE",
                    "viewingHistory": {"position": 6000000, "viewed": True},
                },
                "relationships": {"edit": {"data": {"id": "edit-movie"}}},
            },
            {"id": "edit-movie", "type": "edit", "attributes": {"duration": 6000000}},
        ],
    }


class FakeMax:
    """Stands in for Max's backend."""

    def __init__(self):
        self.base = ""
        self.linked = True
        # Start above the token the entry fixture already holds (-0)
        self.issued = 1
        self.revoked: set[str] = set()
        self.selected = PROFILE_A
        self.switches: list[str] = []
        self.requests: list[str] = []
        self.profile_ids = [PROFILE_A, PROFILE_B]
        self.read_as: list[str] = []
        self.busy = self.overlapped = False
        self.config = None
        self.document = None
        self.watchlist_pages = 1
        self.next_page_works = True

    def _bearer(self, request):
        return request.headers.get("Authorization", "").removeprefix("Bearer ")

    def _config(self):
        return {
            "apiGroups": {"fake": {"baseUrl": self.base}},
            "routing": {"homeMarket": "emea"},
            "endpoints": [
                {"path": "/authentication", "apiGroup": "fake"},
                {"path": "/users", "apiGroup": "fake"},
                {"path": "/cms", "apiGroup": "fake"},
            ],
        }

    async def token(self, request):
        self.requests.append("token")
        return web.json_response({"data": {"attributes": {"token": "GUEST"}}})

    async def bootstrap(self, request):
        self.requests.append("bootstrap")
        if self._bearer(request) in self.revoked:
            return _invalid_token()
        config = self._config() if self.config is None else self.config
        return web.json_response(config)

    async def decisions(self, request):
        self.requests.append("decisions")
        return web.json_response(
            {"config-hmac": {"config": {"id": "key-id", "key": "c2VjcmV0"}}}
        )

    async def initiate(self, request):
        self.requests.append("initiate")
        assert "x-disco-client-id" in request.headers
        return web.json_response(
            {
                "data": {
                    "attributes": {
                        "linkingCode": "ABC123",
                        "targetUrl": "https://www.hbomax.com/signin",
                    }
                }
            }
        )

    async def login(self, request):
        self.requests.append("login")
        assert "x-disco-client-id" in request.headers
        if not self.linked:
            return web.Response(status=204)
        token = f"{TOKEN}-{self.issued}"
        self.issued += 1
        return web.json_response({"data": {"attributes": {"token": token}}})

    async def me(self, request):
        self.requests.append("me")
        if self._bearer(request) in self.revoked:
            return _invalid_token()
        return web.json_response(
            {
                "data": {
                    "id": USER_ID,
                    "attributes": {"selectedProfileId": self.selected},
                }
            }
        )

    async def profiles(self, request):
        self.requests.append("profiles")
        return web.json_response(
            {
                "data": [
                    {"id": profile_id, "attributes": {"profileName": name}}
                    for profile_id, name in zip(
                        self.profile_ids, ("Main", "Kids"), strict=True
                    )
                ]
            }
        )

    async def switch_profile(self, request):
        self.requests.append("switch")
        body = await request.json()
        self.selected = body["data"]["attributes"]["selectedProfileId"]
        self.switches.append(self.selected)
        return web.Response(status=204)

    async def my_stuff(self, request):
        self.requests.append("my_stuff")
        if self._bearer(request) in self.revoked:
            return _invalid_token()
        self.read_as.append(self.selected)
        self.overlapped |= self.busy
        self.busy = True
        await asyncio.sleep(0.01)
        self.busy = False
        document = _doc() if self.document is None else self.document
        if self.watchlist_pages > 1:
            for item in document["included"]:
                attributes = item.get("attributes") or {}
                if attributes.get("name") == "my-stuff-page-rail-my-list":
                    item["meta"] = {"itemsTotalPages": self.watchlist_pages}
        return web.json_response(document)

    async def collection(self, request):
        assert request.query["page[items.number]"] == "2"
        if not self.next_page_works:
            return web.Response(status=404)
        relationships = {"items": {"data": [{"id": "ci-extra"}]}}
        show = {"show": {"data": {"id": "show-extra"}}}
        return web.json_response(
            {
                "data": {"id": "rail", "relationships": relationships},
                "included": [
                    {"id": "ci-extra", "relationships": show},
                    {"id": "show-extra", "attributes": {"name": "Extra"}},
                ],
            }
        )


def _invalid_token():
    return web.json_response({"errors": [{"code": "invalid.token"}]}, status=401)


@pytest.fixture
async def fake(hass, socket_enabled, aiohttp_server, monkeypatch):
    server = FakeMax()
    app = web.Application()
    app.router.add_get("/token", server.token)
    app.router.add_post("/session-context/headwaiter/v1/bootstrap", server.bootstrap)
    app.router.add_post(
        "/labs/api/v1/sessions/feature-flags/decisions", server.decisions
    )
    app.router.add_post("/authentication/linkDevice/initiate", server.initiate)
    app.router.add_post("/authentication/linkDevice/login", server.login)
    app.router.add_get("/users/me", server.me)
    app.router.add_get("/users/me/profiles", server.profiles)
    app.router.add_post("/users/me/profiles/switchProfile", server.switch_profile)
    app.router.add_get("/cms/routes/my-stuff", server.my_stuff)
    app.router.add_get("/cms/collections/{id}", server.collection)
    started = await aiohttp_server(app)
    server.base = str(started.make_url("")).rstrip("/")
    monkeypatch.setattr(max_mod, "BOOTSTRAP_URL", server.base)
    return server


def _data(profile_id=PROFILE_A, token=f"{TOKEN}-0"):
    return {
        "service": "hbo_max",
        "token": token,
        "device_id": "device-xyz",
        "profile_id": profile_id,
    }


@pytest.fixture
async def max_entry(hass, plex, fake):
    entry = MockConfigEntry(
        domain="watch_hub",
        title="HBO Max (Main)",
        unique_id="hbo_max_profile-a",
        data=_data(),
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


# Signature


def test_signature_is_stable():
    one = sign_request("key-id", "c2VjcmV0", "GET", "/users/me", "{}", now=1000)
    assert one.startswith("key-id:1000:")
    assert one == sign_request("key-id", "c2VjcmV0", "GET", "/users/me", "{}", now=1000)
    assert one != sign_request(
        "key-id", "c2VjcmV0", "POST", "/users/me", "{}", now=1000
    )


# Parsing


def _document():
    return max_mod._Document(_doc())


def _item(document, rail_name, item_index):
    rail = document.rails()[rail_name]
    return document.related(rail, "items")[item_index]


def test_watchlist_show_and_movie():
    document = _document()
    series = max_mod.parse_watchlist_item(
        document, _item(document, "my-stuff-page-rail-my-list", 0)
    )
    assert (series.id, series.title, series.type) == ("show-series", "A Series", "show")
    assert series.url == "https://play.hbomax.com/show/aaa"
    assert series.image == "https://img/wide.jpg"
    assert series.poster == "https://img/poster.jpg"
    movie = max_mod.parse_watchlist_item(
        document, _item(document, "my-stuff-page-rail-my-list", 1)
    )
    assert (movie.title, movie.type, movie.poster) == ("A Movie", "movie", None)


def test_continue_watching_episode_progress():
    document = _document()
    episode = max_mod.parse_continue_watching_item(
        document, _item(document, "my-stuff-page-rail-continue-watching", 0)
    )
    assert (episode.title, episode.type) == ("The Show", "show")
    assert episode.episode == "S2:E3 Pilot"
    assert (episode.progress, episode.minutes_left) == (25, 30)
    assert episode.image == "https://img/ep.jpg"


def test_continue_watching_finished_movie():
    document = _document()
    movie = max_mod.parse_continue_watching_item(
        document, _item(document, "my-stuff-page-rail-continue-watching", 1)
    )
    assert (movie.title, movie.type, movie.episode) == (
        "A Watched Movie",
        "movie",
        None,
    )
    assert (movie.progress, movie.minutes_left) == (100, 0)


# Provider


async def test_lists(hass, max_entry, fake):
    assert max_entry.state is ConfigEntryState.LOADED
    data = max_entry.runtime_data.data
    # The duplicate in the watchlist is dropped
    assert [item.id for item in data.watchlist] == ["show-series", "show-movie"]
    assert [item.id for item in data.continue_watching] == ["video-ep", "video-movie"]
    assert hass.states.get("sensor.hbo_max_main_watchlist").state == "2"
    assert hass.states.get("sensor.hbo_max_main_continue_watching").state == "2"


async def test_switches_profile_only_when_needed(hass, fake, max_entry):
    # The account is already on profile A, so the first read did not switch
    assert fake.switches == []
    fake.selected = PROFILE_B
    await max_entry.runtime_data.async_refresh()
    assert max_entry.runtime_data.last_update_success
    # Now the account was on B, so it switched back to the chosen A
    assert fake.switches == [PROFILE_A]


async def test_revoked_device_stops_the_update(hass, fake, max_entry):
    fake.revoked = {f"{TOKEN}-0"}
    await max_entry.runtime_data.async_refresh()
    assert not max_entry.runtime_data.last_update_success


async def test_diagnostics(hass, max_entry):
    details = await async_get_config_entry_diagnostics(hass, max_entry)
    assert details["details"] == {
        "territory": "emea",
        "rails": [
            "my-stuff-page-rail-continue-watching",
            "my-stuff-page-rail-my-list",
        ],
        "incomplete": [],
        "lists": {
            "my-stuff-page-rail-my-list": {"show": 1, "movie": 1},
            "my-stuff-page-rail-continue-watching": {"show": 1, "movie": 1},
        },
    }
    assert "Series" not in json.dumps(details)


async def test_credentials_stay_private(hass, fake, plex, caplog):
    caplog.set_level(logging.DEBUG)
    entry = MockConfigEntry(domain="watch_hub", title="HBO Max", data=_data())
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    shown = [
        caplog.text,
        json.dumps(await async_get_config_entry_diagnostics(hass, entry)),
        json.dumps(entry.runtime_data.as_dict()),
        str([state.as_dict() for state in hass.states.async_all()]),
    ]
    assert not any("FAKE-SECRET" in text for text in shown)


# Setup


async def _start(hass):
    result = await hass.config_entries.flow.async_init(
        "watch_hub", context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "hbo_max"}
    )


async def test_add(hass, plex, fake):
    configure = hass.config_entries.flow.async_configure
    fake.linked = False
    result = await _start(hass)
    assert result["step_id"] == "hbo_max"
    flow = result["flow_id"]
    # The user has not entered the code yet
    result = await configure(flow, {})
    assert result["errors"] == {"base": "hbo_max_not_linked"}
    # The user enters the code
    fake.linked = True
    result = await configure(flow, {})
    assert result["step_id"] == "hbo_max_profile"
    result = await configure(flow, {"profile_id": PROFILE_A})
    assert result["title"] == "HBO Max (Main)"
    assert result["data"]["service"] == "hbo_max"
    assert result["data"]["profile_id"] == PROFILE_A
    assert result["data"]["token"].startswith(TOKEN)
    assert result["data"]["device_id"]
    await hass.async_block_till_done()

    result = await configure((await _start(hass))["flow_id"], {})
    result = await configure(result["flow_id"], {"profile_id": PROFILE_A})
    assert result["reason"] == "already_configured"


async def test_reauth(hass, fake, max_entry):
    # The device link is revoked, so the update fails and reauth starts
    fake.revoked = {f"{TOKEN}-0"}
    await max_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "hbo_max_reauth"
    configure = hass.config_entries.flow.async_configure
    # Linking again gets a fresh token that works
    result = await configure(flow["flow_id"], {})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert max_entry.data["token"] != f"{TOKEN}-0"
    assert max_entry.state is ConfigEntryState.LOADED


async def test_other_account_gets_a_new_code(hass, fake, max_entry):
    fake.revoked = {f"{TOKEN}-0"}
    await max_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    configure = hass.config_entries.flow.async_configure
    fake.profile_ids = ["other-1", "other-2"]
    codes = fake.requests.count("initiate")
    result = await configure(flow["flow_id"], {})
    assert result["errors"] == {"base": "wrong_account"}
    assert fake.requests.count("initiate") == codes + 1
    # The new code works with the right account
    fake.profile_ids = [PROFILE_A, PROFILE_B]
    result = await configure(flow["flow_id"], {})
    assert result["reason"] == "reauth_successful"


# Two profiles, long lists and strange answers


async def test_two_profiles_take_turns(hass, fake, max_entry):
    """The account has one active profile, which both entries switch."""
    other = MockConfigEntry(
        domain="watch_hub",
        title="HBO Max (Kids)",
        unique_id="hbo_max_profile-b",
        data=_data(PROFILE_B),
    )
    other.add_to_hass(hass)
    await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()
    for _ in range(3):
        fake.read_as.clear()
        await asyncio.gather(
            max_entry.runtime_data.async_refresh(), other.runtime_data.async_refresh()
        )
        # What each entry read is what its own switch or check was about
        assert sorted(fake.read_as) == [PROFILE_A, PROFILE_B]
        assert fake.overlapped is False


async def test_list_of_more_pages(hass, fake, max_entry):
    fake.watchlist_pages = 2
    await max_entry.runtime_data.async_refresh()
    items = max_entry.runtime_data.data.watchlist
    assert [item.id for item in items] == ["show-series", "show-movie", "show-extra"]

    # The first page is better than nothing
    fake.next_page_works = False
    await max_entry.runtime_data.async_refresh()
    assert max_entry.runtime_data.last_update_success
    assert len(max_entry.runtime_data.data.watchlist) == 2
    details = await async_get_config_entry_diagnostics(hass, max_entry)
    assert details["details"]["incomplete"] == ["my-stuff-page-rail-my-list"]


@pytest.mark.parametrize("answer", [{}, [], {"data": []}, {"data": None}])
async def test_unknown_lists_keep_the_last_ones(fake, max_entry, answer):
    fake.document = answer
    await max_entry.runtime_data.async_refresh()
    assert not max_entry.runtime_data.last_update_success
    assert len(max_entry.runtime_data.data.watchlist) == 2


async def test_empty_lists(fake, max_entry):
    """HBO Max leaves out a list without titles."""
    fake.document = {"data": {"id": "route", "type": "route"}, "included": []}
    await max_entry.runtime_data.async_refresh()
    assert max_entry.runtime_data.last_update_success
    assert max_entry.runtime_data.data.watchlist == []


@pytest.mark.parametrize(
    "config", [{}, [], {"endpoints": [{}]}, {"endpoints": [{"path": "/users"}]}]
)
async def test_unknown_settings(fake, max_entry, config):
    fake.config = config
    await max_entry.runtime_data.async_refresh()
    error = max_entry.runtime_data.last_exception
    assert isinstance(error, UpdateFailed)


@pytest.mark.parametrize("value", ["2026-05-28T20:26:40Z", 1_780_000_000_000])
def test_last_watched(value):
    document = _document()
    item = _item(document, "my-stuff-page-rail-continue-watching", 0)
    assert max_mod.parse_continue_watching_item(document, item).last_watched is None
    history = document.related(item, "video")["attributes"]["viewingHistory"]
    history["lastReportedTimestamp"] = value
    found = max_mod.parse_continue_watching_item(document, item)
    assert found.last_watched == 1_780_000_000
