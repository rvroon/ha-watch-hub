"""Test Videoland against a simulated website. All secrets here are made up.

The answers are built up like those of Videoland for a signed-in account.
"""

import json
import logging

import pytest
from aiohttp import web
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.providers import videoland as vl

# The cookies hold made-up secrets, so a leak would show up in a test
SESSION = "FAKE-SECRET-session"
NEW_SESSION = "FAKE-SECRET-other-session"
COOKIES = {vl.SESSION_COOKIE: SESSION, "gmid": "FAKE-SECRET-gmid"}
COOKIE_TEXT = "; ".join(f"{name}={value}" for name, value in COOKIES.items())
NEW_COOKIE_TEXT = COOKIE_TEXT.replace(SESSION, NEW_SESSION)
DEVICE = "_luid_test"


def entry_of(title, target, feed, **extra):
    return {
        "itemType": "classic",
        "itemContent": {
            "title": title,
            "image": {"idsByRatio": {"16:9": "11", "2:3": "12"}},
            "action": {
                "target": {"type": "layout", "value_layout": target},
                "analytics": {"tealium": {"from": feed}},
            },
            **extra,
        },
    }


def program(program_id, title, feed=vl.WATCHLIST_FEED):
    target = {"type": "program", "id": program_id, "seo": title.lower(), "parent": None}
    return entry_of(title, target, feed, extraTitle=None, progress=None)


def video(clip, program_id, title, episode, progress, highlight):
    target = {
        "type": "video",
        "id": f"clip_{clip}",
        "seo": "slug",
        "parent": {"type": "program", "id": program_id, "seo": title.lower()},
    }
    return entry_of(
        title,
        target,
        vl.CONTINUE_WATCHING_FEED,
        extraTitle=episode,
        progress=progress,
        highlight=highlight,
    )


def block(*items):
    return {"type": "bffPaginated", "content": {"items": list(items)}}


EPISODE = video("77", "1", "Show", "3. The Pilot", 75, "1uur04min")
FILM = video("88", "3", "Watched", None, 50, "2uur")
SEASON = block(entry_of("Episode", {}, vl.SEASON_FEED))
TRAILERS = block(entry_of("Trailer", {}, "feature.videos_by_program"))


class FakeVideoland:
    """Stands in for Videoland."""

    def __init__(self):
        self.session = SESSION
        self.error_code = 0
        self.issued = 0
        self.reject_tokens: set[str] = set()
        self.broken: set[str] = set()
        self.requests: list[str] = []
        self.pages = {
            "frontspace/bookmarks": [
                block(
                    program("1", "Show"),
                    program("2", "Film"),
                    program("3", "Watched"),
                    program("1", "Show"),
                ),
                block(program("9", "Extra", "feature.list")),
            ],
            "alias/home": [
                block(program("8", "Highlight", "feature.highlights_by_service")),
                {"type": "parallax"},
                block(EPISODE, FILM),
            ],
            "program/1": [SEASON, TRAILERS],
            "program/2": [TRAILERS],
        }

    async def account(self, request):
        self.requests.append("account")
        form = await request.post()
        assert form["APIKey"] == vl.ACCOUNT_KEY
        if self.error_code:
            return web.json_response({"errorCode": self.error_code})
        # The login token isn't enough, the other cookies have to be there too
        if form["login_token"] != self.session or "gmid=" not in request.headers.get(
            "Cookie", ""
        ):
            return web.json_response({"errorCode": 403005})
        return web.json_response(
            {
                "errorCode": 0,
                "UID": "user-1",
                "UIDSignature": "FAKE-SECRET-signature",
                "signatureTimestamp": 1700000000,
            }
        )

    async def token(self, request):
        self.requests.append(f"token {request.headers.get('X-Auth-profile-id')}")
        assert request.headers["X-Auth-gigya-uid"] == "user-1"
        assert request.headers["X-Auth-gigya-signature"] == "FAKE-SECRET-signature"
        assert request.headers["X-Auth-gigya-signature-timestamp"] == "1700000000"
        assert request.headers["X-Auth-device-id"].startswith("_luid_")
        token = f"FAKE-SECRET-token-{self.issued}"
        self.issued += 1
        return web.json_response({"token": token})

    def _refused(self, request):
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        return not token or token in self.reject_tokens

    async def profiles(self, request):
        if self._refused(request):
            return web.json_response({"error": {}}, status=498)
        return web.json_response(
            [{"uid": "p1", "username": "Grown-up"}, {"uid": "p2", "username": "Kids"}]
        )

    async def layout(self, request):
        path = request.match_info["path"]
        self.requests.append(path)
        assert request.query["blockPage"] == "1"
        if self._refused(request):
            return web.json_response({"error": {}}, status=498)
        if path in self.broken:
            return web.Response(status=500)
        return web.json_response({"blocks": self.pages[path]})


@pytest.fixture
async def fake(hass, socket_enabled, aiohttp_server, monkeypatch):
    server_side = FakeVideoland()
    app = web.Application()
    app.router.add_post("/account", server_side.account)
    app.router.add_get("/token", server_side.token)
    app.router.add_get("/users/user-1/profiles", server_side.profiles)
    app.router.add_get("/front/{path:.+}/layout", server_side.layout)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(vl, "ACCOUNT_URL", f"{base}/account")
    monkeypatch.setattr(vl, "TOKEN_URL", f"{base}/token")
    monkeypatch.setattr(vl, "USERS_URL", f"{base}/users")
    monkeypatch.setattr(vl, "LAYOUT_URL", f"{base}/front")
    return server_side


def _data():
    return {
        "service": "videoland",
        "cookies": COOKIES,
        "device_id": DEVICE,
        "profile_id": "p1",
    }


@pytest.fixture
async def entry(hass, plex, fake):
    entry = MockConfigEntry(
        domain="watch_hub",
        title="Videoland (Grown-up)",
        unique_id="videoland_p1",
        data=_data(),
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


# Reading cookies


def test_parse_cookies():
    assert vl.parse_cookies(f"Cookie: {COOKIE_TEXT}") == COOKIES
    export = json.dumps([{"name": n, "value": v} for n, v in COOKIES.items()])
    assert vl.parse_cookies(export) == COOKIES


@pytest.mark.parametrize("text", ["", "gmid=x", f"{vl.SESSION_COOKIE}=", "[1]"])
def test_parse_cookies_without_a_session(text):
    with pytest.raises(ValueError):
        vl.parse_cookies(text)


# Parsing


def test_image_signature():
    # An address that is in the public source of videoland.com
    assert vl.image_url("430986", 1200, 630) == (
        "https://images-fio.videoland.bedrock.tech/v2/images/430986/raw"
        "?blur=0&fit=scale_crop&format=auto&height=630&interlace=1&optimize=high"
        "&width=1200&hash=cf51ea7f3b115da1ce08b99a68403103fe2df2bf"
    )
    assert vl.image_url(None, 1, 1) is None


def test_episode():
    item = vl.parse_item(EPISODE)
    assert (item.id, item.title, item.type) == ("clip_77", "Show", "show")
    assert (item.episode, item.progress, item.minutes_left) == ("3. The Pilot", 75, 16)
    assert item.url == "https://v2.videoland.com/show-p_1/slug-c_77"
    assert "/images/11/" in item.image and "/images/12/" in item.poster


def test_film_has_the_id_of_the_watchlist():
    item = vl.parse_item(FILM)
    assert (item.id, item.type, item.episode) == ("3", "movie", None)
    assert (item.progress, item.minutes_left) == (50, 60)


def test_watchlist_item():
    item = vl.parse_item(program("1", "Show"))
    assert item.url == "https://v2.videoland.com/show-p_1"
    assert (item.progress, item.minutes_left, item.episode) == (None, None, None)


@pytest.mark.parametrize(
    "item",
    [None, "x", {}, {"itemContent": None}, entry_of("Folder", {"type": "folder"}, "x")],
)
def test_not_a_title(item):
    assert vl.parse_item(item) is None


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("47min", 47),
        ("1uur05min", 65),
        ("1 uur 5 min", 65),
        ("2uur", 120),
        ("7 seizoenen", None),
        ("uur", None),
        ("", None),
        (None, None),
    ],
)
def test_minutes(text, minutes):
    assert vl._minutes(text) == minutes


# Provider


async def test_lists(hass, entry, fake):
    assert entry.state is ConfigEntryState.LOADED
    data = entry.runtime_data.data
    assert [(i.id, i.type) for i in data.watchlist] == [
        ("1", "show"),
        ("2", "movie"),
        ("3", "movie"),
    ]
    assert [i.id for i in data.continue_watching] == ["clip_77", "3"]
    assert hass.states.get("sensor.videoland_grown_up_watchlist").state == "3"
    assert "token p1" in fake.requests
    # Continue Watching already told that this one is a film
    assert "program/3" not in fake.requests


async def test_types_are_looked_up_once(entry, fake):
    before = len(fake.requests)
    await entry.runtime_data.async_refresh()
    assert fake.requests[before:] == ["frontspace/bookmarks", "alias/home"]


async def test_failed_type_lookup_is_tried_again(entry, fake):
    fake.pages["frontspace/bookmarks"] = [block(program("5", "New"))]
    fake.pages["program/5"] = [TRAILERS]
    fake.broken = {"program/5"}
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success
    assert entry.runtime_data.data.watchlist[0].type == "show"
    fake.broken = set()
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data.watchlist[0].type == "movie"


def season(name, *clips):
    items = [
        entry_of("Episode", {"type": "video", "id": f"clip_{clip}"}, vl.SEASON_FEED)
        for clip in clips
    ]
    return {"content": {"title": {"long": name}, "items": items}}


@pytest.mark.parametrize(
    ("blocks", "expected"),
    [
        ([season("Seizoen 1", 50, 51)], True),
        ([TRAILERS], True),
        ([season("Seizoen 1", 50), season("Seizoen 2", 60)], True),
        # Videoland can list the last season first, and not have the oldest ones
        ([season("Seizoen 4", 60), season("Seizoen 3", 50)], True),
        ([season("Seizoen 1", 40), season("Seizoen 2", 50)], False),
        ([season("Seizoen 1", 40), season("Seizoen 2", 60)], False),
        ([season("Seizoen 1", 50), season("Specials", 60)], False),
    ],
)
def test_first_season(blocks, expected):
    assert vl.in_first_season({"blocks": blocks}, "clip_50") is expected


async def test_series_that_were_not_started_are_left_out(hass, entry, fake):
    fake.pages["alias/home"] = [
        block(
            video("50", "5", "Unstarted", "1. Start", 0, "40min"),
            video("61", "6", "Next season", "1. Return", 0, "40min"),
            video("70", "7", "Next episode", "2. More", 0, "40min"),
            video("80", "8", "Started", "1. Start", 1, "40min"),
            video("90", "9", "Film", None, 0, "40min"),
            video("100", "10", "Unknown", "1. Start", 0, "40min"),
        )
    ]
    fake.pages["program/5"] = [season("Seizoen 1", 50)]
    fake.pages["program/6"] = [season("Seizoen 1", 60), season("Seizoen 2", 61)]
    fake.broken = {"program/10"}
    before = len(fake.requests)
    await entry.runtime_data.async_refresh()
    titles = [item.title for item in entry.runtime_data.data.continue_watching]
    assert titles == ["Next season", "Next episode", "Started", "Film", "Unknown"]
    # Only what can be a first episode is looked up
    looked_up = {r for r in fake.requests[before:] if r.startswith("program/")}
    assert looked_up == {"program/5", "program/6", "program/10"}
    details = await async_get_config_entry_diagnostics(hass, entry)
    assert details["details"]["not_started"] == 1

    # And only once, unless it failed
    fake.pages["program/10"] = [season("Seizoen 1", 100)]
    fake.broken = set()
    before = len(fake.requests)
    await entry.runtime_data.async_refresh()
    assert len(entry.runtime_data.data.continue_watching) == 4
    looked_up = [r for r in fake.requests[before:] if r.startswith("program/")]
    assert looked_up == ["program/10"]


async def test_empty_lists(entry, fake):
    fake.pages["frontspace/bookmarks"] = []
    fake.pages["alias/home"] = []
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success
    assert entry.runtime_data.data.watchlist == []


async def test_gets_a_new_token_when_the_token_is_stale(entry, fake):
    fake.reject_tokens = {"FAKE-SECRET-token-0"}
    before = len(fake.requests)
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.last_update_success
    assert fake.requests[before:].count("token p1") == 1


async def test_too_many_requests_is_no_reason_to_sign_in(hass, entry, fake):
    fake.reject_tokens = {"FAKE-SECRET-token-0"}
    fake.error_code = vl.RATE_LIMITED
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert not entry.runtime_data.last_update_success
    assert not hass.config_entries.flow.async_progress()


async def test_credentials_and_titles_stay_private(hass, fake, plex, caplog):
    caplog.set_level(logging.DEBUG)
    entry = MockConfigEntry(domain="watch_hub", title="Videoland", data=_data())
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    details = await async_get_config_entry_diagnostics(hass, entry)
    assert details["details"]["types"] == {"movie": 2, "show": 1}
    assert "Watched" not in json.dumps(details)
    shown = [
        caplog.text,
        json.dumps(details),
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
        result["flow_id"], {"next_step_id": "videoland"}
    )


async def test_add(hass, plex, fake):
    configure = hass.config_entries.flow.async_configure
    flow = (await _start(hass))["flow_id"]
    result = await configure(flow, {"cookies": "gmid=x"})
    assert result["errors"] == {"base": "videoland_missing_cookies"}
    # Copied from another request: the login token without the other cookies
    result = await configure(flow, {"cookies": f"{vl.SESSION_COOKIE}={SESSION}"})
    assert result["errors"] == {"base": "videoland_invalid_auth"}
    fake.error_code = 500001
    result = await configure(flow, {"cookies": COOKIE_TEXT})
    assert result["errors"] == {"base": "videoland_cannot_connect"}
    fake.error_code = 0
    result = await configure(flow, {"cookies": COOKIE_TEXT})
    assert result["step_id"] == "videoland_profile"
    result = await configure(flow, {"profile_id": "p1"})
    assert result["title"] == "Videoland (Grown-up)"
    assert result["data"] == _data() | {"device_id": result["data"]["device_id"]}
    await hass.async_block_till_done()

    flow = (await _start(hass))["flow_id"]
    await configure(flow, {"cookies": COOKIE_TEXT})
    result = await configure(flow, {"profile_id": "p1"})
    assert result["reason"] == "already_configured"


async def test_reauth(hass, fake, entry):
    # The token expired and the stored cookies no longer work
    fake.reject_tokens = {"FAKE-SECRET-token-0"}
    fake.session = NEW_SESSION
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert not entry.runtime_data.last_update_success
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "videoland_reauth"
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow["flow_id"], {"cookies": COOKIE_TEXT})
    assert result["errors"] == {"base": "videoland_invalid_auth"}
    result = await configure(flow["flow_id"], {"cookies": NEW_COOKIE_TEXT})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data["cookies"][vl.SESSION_COOKIE] == NEW_SESSION
    assert entry.data["device_id"] == DEVICE
    assert entry.state is ConfigEntryState.LOADED
