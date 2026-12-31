"""Test SkyShowtime against a simulated website. All secrets here are made up.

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

# The session cookie holds a made-up secret, so a leak would show up in a test
SESSION = "FAKE-SECRET-session"
NEW_SESSION = "FAKE-SECRET-other-session"
COOKIE_TEXT = f"skyUMV={SESSION}; region=nl"
NEW_COOKIE_TEXT = f"skyUMV={NEW_SESSION}; region=nl"
COOKIES = {"skyUMV": SESSION, "region": "nl"}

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
        self.session = SESSION
        self.issued = 0
        self.reject_tokens: set[str] = set()
        self.requests: list[str] = []
        self.blocked = self.unknown = False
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

    def _signed_in(self, request):
        return f"skyUMV={self.session}" in request.headers.get("Cookie", "")

    async def personas(self, request):
        self.requests.append("personas")
        if not self._signed_in(request):
            return web.json_response({"message": "no session"}, status=401)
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
        if not self._signed_in(request):
            return web.json_response({"message": "no session"}, status=401)
        token = f"TOKEN-{self.issued}"
        self.issued += 1
        return web.json_response({"userToken": token})

    async def sections(self, request):
        self.requests.append("sections")
        if self.blocked:
            return web.Response(status=403, text="<html>Access denied</html>")
        if self.unknown:
            return web.json_response({"something": "else"})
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
    app.router.add_post("/personas", sky_server.personas)
    app.router.add_post("/tokens", sky_server.tokens)
    app.router.add_get("/sections", sky_server.sections)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(sky, "PERSONAS_URL", f"{base}/personas")
    monkeypatch.setattr(sky, "TOKENS_URL", f"{base}/tokens")
    monkeypatch.setattr(sky, "SECTIONS_URL", f"{base}/sections")
    return sky_server


def _data():
    return {
        "service": "skyshowtime",
        "cookies": COOKIES,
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


# Reading cookies


def test_parse_cookies_from_a_header():
    assert sky.parse_cookies(f"Cookie: {COOKIE_TEXT}") == COOKIES


def test_parse_cookies_from_a_json_export():
    export = json.dumps([{"name": n, "value": v} for n, v in COOKIES.items()])
    assert sky.parse_cookies(export) == COOKIES


def test_parse_cookies_without_a_session():
    with pytest.raises(ValueError, match="session cookie"):
        sky.parse_cookies("region=nl; theme=dark")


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


async def test_gets_a_new_token_when_the_token_is_stale(hass, fake, sky_entry):
    fake.reject_tokens = {"TOKEN-0"}
    before = len(fake.requests)
    await sky_entry.runtime_data.async_refresh()
    assert sky_entry.runtime_data.last_update_success
    # The cookies are still good, so it asks for a fresh token and retries
    assert fake.requests[before:].count("tokens") == 1


async def test_expired_cookies_stop_the_update(hass, fake, sky_entry):
    # The session ends: the token is refused and the cookies no longer work
    fake.reject_tokens = {"TOKEN-0"}
    fake.session = NEW_SESSION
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
    result = await configure(flow, {"cookies": "region=nl", "country": "NL"})
    assert result["errors"] == {"base": "skyshowtime_missing_cookies"}
    result = await configure(flow, {"cookies": "skyUMV=wrong", "country": "NL"})
    assert result["errors"] == {"base": "skyshowtime_invalid_auth"}
    result = await configure(flow, {"cookies": COOKIE_TEXT, "country": "NL"})
    assert result["step_id"] == "skyshowtime_profile"
    result = await configure(flow, {"profile_id": "p1"})
    assert result["title"] == "SkyShowtime (Grown-up)"
    assert result["data"] == _data()
    await hass.async_block_till_done()

    flow = (await _start(hass))["flow_id"]
    result = await configure(flow, {"cookies": COOKIE_TEXT, "country": "NL"})
    result = await configure(flow, {"profile_id": "p1"})
    assert result["reason"] == "already_configured"


async def test_reauth(hass, fake, sky_entry):
    # The session expired and the stored cookies no longer work
    fake.reject_tokens = {"TOKEN-0"}
    fake.session = NEW_SESSION
    await sky_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "skyshowtime_reauth"
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow["flow_id"], {"cookies": "skyUMV=still-wrong"})
    assert result["errors"] == {"base": "skyshowtime_invalid_auth"}
    result = await configure(flow["flow_id"], {"cookies": NEW_COOKIE_TEXT})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert sky_entry.data["cookies"] == {"skyUMV": NEW_SESSION, "region": "nl"}
    assert sky_entry.state is ConfigEntryState.LOADED


# Strange answers and other countries


async def test_blocked_for_a_while(hass, fake, sky_entry):
    """A page of a firewall is no reason to sign in again."""
    fake.blocked = True
    await sky_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert not sky_entry.runtime_data.last_update_success
    assert not hass.config_entries.flow.async_progress()
    fake.blocked = False
    await sky_entry.runtime_data.async_refresh()
    assert sky_entry.runtime_data.last_update_success


async def test_unknown_lists_keep_the_last_ones(fake, sky_entry):
    fake.lists = {slug: None for slug in fake.lists}
    fake.unknown = True
    await sky_entry.runtime_data.async_refresh()
    assert not sky_entry.runtime_data.last_update_success
    assert len(sky_entry.runtime_data.data.watchlist) == 2


async def test_empty_lists(fake, sky_entry):
    fake.lists = {slug: {} for slug in fake.lists}
    await sky_entry.runtime_data.async_refresh()
    assert sky_entry.runtime_data.last_update_success
    assert sky_entry.runtime_data.data.watchlist == []


@pytest.mark.parametrize(
    ("country", "language"),
    [("NL", "nl-NL"), ("SE", "sv-SE"), ("DK", "da-DK"), ("CZ", "cs-CZ")],
)
async def test_language(hass, country, language):
    provider = sky.SkyShowtimeProvider.create(hass, {**_data(), "country": country})
    assert provider._ott()["X-SkyOTT-Language"] == language


def test_last_watched():
    item = EPISODE | {"timestamp": 1_780_000_000_000}
    assert sky.parse_item(item, with_progress=True).last_watched == 1_780_000_000
    assert sky.parse_item(item, with_progress=False).last_watched is None
    assert sky.parse_item(EPISODE, with_progress=True).last_watched is None
