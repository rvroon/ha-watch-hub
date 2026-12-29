"""Test SkyShowtime against a simulated website. All credentials here are made up.

The answers are built up like those of SkyShowtime for a signed-in account.
"""

import json
import logging

import pytest
from aiohttp import web
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.providers import skyshowtime as sky
from custom_components.watch_hub.providers.skyshowtime_signature import sky_signature

USERNAME = "viewer@example.test"
PASSWORD = "FAKE-SECRET-password"
NEW_PASSWORD = "FAKE-SECRET-other-password"
COOKIE = "skySession"

LAND = "https://pixel.disco.skyshowtime.com/uuid/a/b?language=en-US"
POSTER = "https://pixel.disco.skyshowtime.com/uuid/c/d?language=en-US"


def title(item_id, kind="CATALOGUE/SERIES", **extra):
    return {
        "id": item_id,
        "type": kind,
        "title": f"Title {item_id}",
        "slug": f"/tv/{item_id}",
        "images": [{"type": "landscape", "url": LAND}],
        **extra,
    }


EPISODE = title(
    "e1",
    "ASSET/EPISODE",
    seriesName="A Show",
    seasonNumber=2,
    number=3,
    episodeName="Pilot",
    duration={"durationSeconds": 2400},
    streamPosition=600,
    images=[
        {"type": "landscape", "url": LAND},
        {"type": "titleArt34", "url": POSTER},
    ],
)
WATCHED_MOVIE = title(
    "m2", "ASSET/PROGRAMME", duration={"durationSeconds": 6000}, streamPosition=6000
)


class FakeSky:
    """Stands in for SkyShowtime."""

    def __init__(self):
        self.password = PASSWORD
        self.issued = 0
        self.reject_tokens: set[str] = set()
        self.requests: list[str] = []
        self.lists = {
            "/my-stuff": {
                "wl": {
                    "linkId": "WATCHLIST",
                    "items": [title("s1"), title("m1", "ASSET/PROGRAMME"), title("s1")],
                },
                "byw": {"linkId": "BECAUSE_YOU_WATCHED", "items": [title("other")]},
            },
            "/home/continue-watching": {"cw": {"items": [EPISODE, WATCHED_MOVIE]}},
        }

    async def signin(self, request):
        self.requests.append("signin")
        assert "x-sky-signature" not in request.headers
        form = await request.post()
        ok = (
            form.get("userIdentifier") == USERNAME
            and form.get("password") == self.password
        )
        response = web.json_response(
            {"properties": {"eventType": "success" if ok else "error"}}
        )
        if ok:
            response.set_cookie(COOKIE, "a-session")
        return response

    async def personas(self, request):
        self.requests.append("personas")
        assert COOKIE in request.headers.get("Cookie", "")
        return web.json_response(
            {
                "personas": [
                    {"id": "p1", "displayName": "Grown-up", "type": "Adult"},
                    {"id": "p2", "displayName": "Kids", "type": "Kid"},
                ]
            }
        )

    async def tokens(self, request):
        self.requests.append("tokens")
        assert "x-sky-signature" in request.headers
        assert COOKIE in request.headers.get("Cookie", "")
        token = f"TOKEN-{self.issued}"
        self.issued += 1
        return web.json_response({"userToken": token})

    async def sections(self, request):
        self.requests.append("sections")
        assert "x-sky-signature" in request.headers
        token = request.headers.get("X-SkyOTT-UserToken")
        if not token or token in self.reject_tokens:
            return web.json_response({"errorCode": "OVP_00006"}, status=401)
        rails = self.lists.get(request.query["slug"])
        if rails is None:
            return web.Response(status=404)
        return web.json_response({"rails": rails})


@pytest.fixture
async def fake(hass, socket_enabled, aiohttp_server, monkeypatch):
    sky_server = FakeSky()
    app = web.Application()
    app.router.add_post("/signin", sky_server.signin)
    app.router.add_post("/personas", sky_server.personas)
    app.router.add_post("/tokens", sky_server.tokens)
    app.router.add_get("/sections", sky_server.sections)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(sky, "LOGIN_URL", f"{base}/signin")
    monkeypatch.setattr(sky, "PERSONAS_URL", f"{base}/personas")
    monkeypatch.setattr(sky, "TOKENS_URL", f"{base}/tokens")
    monkeypatch.setattr(sky, "SECTIONS_URL", f"{base}/sections")
    return sky_server


def _data():
    return {
        "service": "skyshowtime",
        "username": USERNAME,
        "password": PASSWORD,
        "country": "NL",
        "profile_id": "p1",
    }


@pytest.fixture
async def sky_entry(hass, plex, fake):
    entry = MockConfigEntry(
        domain="watch_hub",
        title="SkyShowtime (Grown-up)",
        unique_id="skyshowtime_p1",
        data=_data(),
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


# Signature


def test_signature_is_stable():
    headers = {"X-SkyOTT-Territory": "NL", "User-Agent": "x"}
    one = sky_signature("GET", "/path", headers, now=1000)
    assert one.startswith('SkyOTT client="SKYSHOWTIME-ANDROID-v1",signature="')
    assert 'timestamp="1000"' in one and 'version="1.0"' in one
    assert sky_signature("GET", "/path", headers, now=1000) == one


def test_signature_covers_only_sky_headers():
    base = {"X-SkyOTT-Territory": "NL"}
    assert sky_signature("GET", "/p", base, now=1) == sky_signature(
        "GET", "/p", {**base, "User-Agent": "other"}, now=1
    )
    assert sky_signature("GET", "/p", base, now=1) != sky_signature(
        "GET", "/p", {**base, "X-SkyOTT-Territory": "ES"}, now=1
    )
    assert sky_signature("GET", "/p", base, now=1) != sky_signature(
        "POST", "/p", base, now=1
    )


# Parsing


def test_episode():
    item = sky.parse_item(EPISODE, with_progress=True)
    assert (item.title, item.type, item.episode) == ("A Show", "show", "S2:E3 Pilot")
    assert (item.progress, item.minutes_left) == (25, 30)
    assert item.url == "https://www.skyshowtime.com/watch/asset/tv/e1"
    assert (
        item.image == "https://pixel.disco.skyshowtime.com/uuid/a/b/400?language=en-US"
    )
    assert (
        item.poster == "https://pixel.disco.skyshowtime.com/uuid/c/d/400?language=en-US"
    )


def test_fully_watched_movie():
    item = sky.parse_item(WATCHED_MOVIE, with_progress=True)
    assert (item.type, item.progress, item.minutes_left, item.episode) == (
        "movie",
        100,
        0,
        None,
    )


def test_watchlist_item_has_no_progress():
    item = sky.parse_item(title("s1"), with_progress=False)
    assert (item.progress, item.minutes_left) == (None, None)


@pytest.mark.parametrize(
    "item",
    [
        None,
        "x",
        {},
        {"type": "CATALOGUE/SERIES"},
        {"id": "x", "type": "CATALOGUE/SEASON"},
        {"id": "x", "type": "unknown"},
    ],
)
def test_not_a_title(item):
    assert sky.parse_item(item, with_progress=True) is None


def test_item_without_images():
    item = sky.parse_item({"id": "x", "type": "ASSET/PROGRAMME"}, with_progress=True)
    assert (item.title, item.image, item.poster, item.url) == (
        "x",
        None,
        None,
        "https://www.skyshowtime.com",
    )


# Provider


async def test_lists(hass, sky_entry, fake):
    assert sky_entry.state is ConfigEntryState.LOADED
    data = sky_entry.runtime_data.data
    # The watchlist is only its own rail, with the duplicate dropped
    assert [item.id for item in data.watchlist] == ["s1", "m1"]
    assert [item.id for item in data.continue_watching] == ["e1", "m2"]
    assert hass.states.get("sensor.skyshowtime_grown_up_watchlist").state == "2"
    assert hass.states.get("sensor.skyshowtime_grown_up_continue_watching").state == "2"


async def test_signs_in_again_when_the_token_is_stale(hass, fake, sky_entry):
    fake.reject_tokens = {"TOKEN-0"}
    before = len(fake.requests)
    await sky_entry.runtime_data.async_refresh()
    assert sky_entry.runtime_data.last_update_success
    # It signed in once more and retried, rather than failing
    assert fake.requests[before:].count("signin") == 1
    assert fake.requests[before:].count("tokens") == 1


async def test_wrong_password_stops_the_update(hass, fake, sky_entry):
    # The session expires and the stored password is no longer accepted
    fake.reject_tokens = {"TOKEN-0"}
    fake.password = NEW_PASSWORD
    await sky_entry.runtime_data.async_refresh()
    assert not sky_entry.runtime_data.last_update_success


async def test_diagnostics(hass, sky_entry):
    details = await async_get_config_entry_diagnostics(hass, sky_entry)
    assert details["details"] == {
        "territory": "NL",
        "lists": {
            "watchlist": {"CATALOGUE/SERIES": 2, "ASSET/PROGRAMME": 1},
            "continue_watching": {"ASSET/EPISODE": 1, "ASSET/PROGRAMME": 1},
        },
    }
    assert "Title" not in json.dumps(details)


async def test_credentials_stay_private(hass, fake, plex, caplog):
    caplog.set_level(logging.DEBUG)
    entry = MockConfigEntry(domain="watch_hub", title="SkyShowtime", data=_data())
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
        result["flow_id"], {"next_step_id": "skyshowtime"}
    )


async def test_add(hass, plex, fake):
    configure = hass.config_entries.flow.async_configure
    flow = (await _start(hass))["flow_id"]
    result = await configure(
        flow, {"username": USERNAME, "password": "nope", "country": "NL"}
    )
    assert result["errors"] == {"base": "skyshowtime_invalid_auth"}
    result = await configure(
        flow, {"username": USERNAME, "password": PASSWORD, "country": "NL"}
    )
    assert result["step_id"] == "skyshowtime_profile"
    result = await configure(flow, {"profile_id": "p1"})
    assert result["title"] == "SkyShowtime (Grown-up)"
    assert result["data"] == _data()
    await hass.async_block_till_done()

    flow = (await _start(hass))["flow_id"]
    result = await configure(
        flow, {"username": USERNAME, "password": PASSWORD, "country": "NL"}
    )
    result = await configure(flow, {"profile_id": "p1"})
    assert result["reason"] == "already_configured"


async def test_reauth(hass, fake, sky_entry):
    # The session expired and the stored password no longer works
    fake.reject_tokens = {"TOKEN-0"}
    fake.password = NEW_PASSWORD
    await sky_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "skyshowtime_reauth"
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow["flow_id"], {"password": "still-wrong"})
    assert result["errors"] == {"base": "skyshowtime_invalid_auth"}
    result = await configure(flow["flow_id"], {"password": NEW_PASSWORD})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert sky_entry.data["password"] == NEW_PASSWORD
    assert sky_entry.state is ConfigEntryState.LOADED
