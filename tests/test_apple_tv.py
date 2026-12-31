"""Test Apple TV against a simulated website. All credentials here are made up.

The answers are built up like those of tv.apple.com for a signed-in account.
"""

import json
import logging

import pytest
from aiohttp import web
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.providers import apple_tv as atv
from custom_components.watch_hub.providers.base import ProviderError

TOKEN = "FAKE-SECRET-token+with/base64=="
NEW_TOKEN = "FAKE-SECRET-another-token=="
IMAGE = "https://img.example/{w}x{h}CA.X.{f}"


def title(item_id, kind="Movie", *, wide=False, **extra):
    size = (3840, 2160) if wide else (2000, 3000)
    return {
        "id": item_id,
        "type": kind,
        "title": f"Title {item_id}",
        "url": f"https://tv.apple.com/nl/{kind.lower()}/x/{item_id}?ctx_brand=1",
        "images": {
            "shelfItemImage": {"url": IMAGE, "width": size[0], "height": size[1]}
        },
        **extra,
    }


EPISODE = title(
    "e1",
    "Episode",
    wide=True,
    context="Continue",
    showTitle="A Show",
    seasonNumber=2,
    episodeNumber=3,
    playable={
        "canonicalMetadata": {"showTitle": "A Show"},
        "playEvent": {"playCursorInSeconds": 600, "mediaLengthInSeconds": 2400},
    },
)


class FakeApple:
    """Stands in for tv.apple.com."""

    def __init__(self):
        self.tokens = {TOKEN}
        self.requests = []
        self.lists = {
            "shelves/uts.col.UpNext": [
                EPISODE,
                title("match", "SportingEvent", context="Continue"),
                title("m1", context="AddedToUpNext"),
                title("e2", "Episode", context="NextEpisode"),
            ],
            "shelves/uts.col.Watchlist": [
                title("m1"),
                title("s1", "Show"),
                title("m2"),
            ],
        }
        self.redirect = False

    async def page(self, request):
        assert atv.TOKEN_COOKIE not in request.headers
        self.requests.append(request.path)
        data = {
            "data": [
                {"data": None},
                {
                    "data": {
                        "configureParams": {"developerToken": "site-token"},
                        "configuration": {
                            "applicationProps": {
                                "requiredParamsMap": {
                                    "Default": {"sf": 143452, "utsk": "a::b"}
                                }
                            }
                        },
                    }
                },
            ]
        }
        response = web.Response(
            text='<script type="application/json" id="serialized-server-data">'
            f"{json.dumps(data)}</script>",
            content_type="text/html",
        )
        response.set_cookie("tracking", "1")
        return response

    async def api(self, request):
        path = request.match_info["path"]
        self.requests.append(path)
        assert request.headers["Authorization"] == "Bearer site-token"
        assert "Cookie" not in request.headers
        assert request.query["sf"] == "143452"
        assert request.query["utsk"] == "a::b"
        if self.redirect:
            raise web.HTTPFound("/elsewhere")
        valid = request.headers[atv.TOKEN_COOKIE] in self.tokens
        if path == "user/settings":
            return web.json_response({"data": {}}, status=200 if valid else 401)
        if path not in self.lists:
            return web.Response(status=404)
        shelf = {"id": path}
        if valid and (items := self.lists[path]):
            start = int(request.query.get("nextToken", 0))
            shelf["items"] = items[start : start + 2]
            if start + 2 < len(items):
                shelf["nextToken"] = str(start + 2)
        return web.json_response({"data": {"shelf": shelf}})


@pytest.fixture
async def apple(hass, socket_enabled, aiohttp_server, monkeypatch):
    fake = FakeApple()
    app = web.Application()
    app.router.add_get("/api/uts/v3/{path:.+}", fake.api)
    app.router.add_get("/{country}", fake.page)
    server = await aiohttp_server(app)
    base = str(server.make_url("")).rstrip("/")
    monkeypatch.setattr(atv, "BASE_URL", base)
    monkeypatch.setattr(atv, "API_URL", f"{base}/api/uts/v3")
    return fake


@pytest.fixture
async def apple_entry(hass, plex, apple):
    entry = MockConfigEntry(
        domain="watch_hub",
        title="Apple TV",
        data={"service": "apple_tv", "token": TOKEN, "country": "NL"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


# Parsing


@pytest.mark.parametrize(
    "text",
    [
        TOKEN,
        f"  {TOKEN}\n",
        f'"{TOKEN}"',
        f"geo=NL; media-user-token={TOKEN}; other=1",
        f"Cookie: media-user-token={TOKEN}",
        TOKEN.replace("+", "%2B").replace("=", "%3D").replace("/", "%2F"),
    ],
)
def test_parse_token(text):
    assert atv.parse_token(text) == TOKEN


@pytest.mark.parametrize(
    "text", ["", "short", "geo=NL; other=aaaaaaaaaaaaaaaaaaaaaaaa", "a" * 30 + " b"]
)
def test_parse_token_refuses(text):
    with pytest.raises(ValueError):
        atv.parse_token(text)


def test_episode():
    item = atv.parse_item(EPISODE, with_progress=True)
    assert (item.title, item.type, item.episode) == (
        "A Show",
        "show",
        "S2:E3 Title e1",
    )
    assert (item.progress, item.minutes_left) == (25, 30)
    assert item.url == "https://tv.apple.com/nl/episode/x/e1"
    assert item.image == "https://img.example/640x360CA.X.jpg"
    assert item.poster is None


def test_movie():
    playable = {"duration": 6000}
    item = atv.parse_item(
        title("m", playables={"p.1": playable}, url="javascript:alert(1)"),
        with_progress=True,
    )
    # Nothing is known about the position
    assert (item.progress, item.minutes_left, item.episode) == (None, None, None)
    assert item.url == "https://tv.apple.com/movie/m"
    assert (item.image, item.poster) == (None, "https://img.example/400x600CA.X.jpg")
    playable["playEvent"] = {"isDone": True, "mediaLengthInSeconds": 6000}
    item = atv.parse_item(title("m", playable=playable), with_progress=True)
    assert (item.progress, item.minutes_left) == (None, None)


def test_images_of_an_episode():
    images = EPISODE["images"] | {
        "posterArt": {"url": IMAGE.replace("CA", "PA"), "width": 16, "height": 9},
        "showPosterArt": {"url": IMAGE + "?color=1", "width": 2, "height": 3},
    }
    item = atv.parse_item(EPISODE | {"images": images}, with_progress=True)
    assert item.image == "https://img.example/640x360CA.X.jpg"
    assert item.poster == "https://img.example/400x600CA.X.jpg?color=1"


@pytest.mark.parametrize(
    "item",
    [
        {"id": "x", "type": "Movie"},
        {"id": "x", "type": "Episode", "playable": None, "images": None},
        {"id": "x", "type": "Show", "playables": [], "images": {"shelfItemImage": 1}},
    ],
)
def test_missing_details(item):
    assert atv.parse_item(item, with_progress=True).title == "x"


@pytest.mark.parametrize("item", [None, "x", {}, {"type": "Movie"}, {"id": "x"}])
def test_not_a_title(item):
    assert atv.parse_item(item, with_progress=True) is None


@pytest.mark.parametrize(
    "html",
    [
        "",
        '<script id="serialized-server-data">{</script>',
        '<script id="serialized-server-data">[]</script>',
        '<script id="serialized-server-data">{"data":[1,{"data":2}]}</script>',
    ],
)
def test_unknown_page(html):
    with pytest.raises(ProviderError):
        atv.parse_page(html)


# Provider


async def test_lists(hass, apple_entry, apple):
    assert apple_entry.state is ConfigEntryState.LOADED
    assert apple.requests[0] == "/nl"
    data = apple_entry.runtime_data.data
    # Without the title that is only there because it is on the watchlist
    assert [item.id for item in data.continue_watching] == ["e1", "e2"]
    assert [item.id for item in data.watchlist] == ["m1", "s1", "m2"]
    assert hass.states.get("sensor.apple_tv_continue_watching").state == "2"
    assert hass.states.get("sensor.apple_tv_watchlist").state == "3"


async def test_series_that_were_not_started_are_left_out(hass, apple, apple_entry):
    def episode(item_id, season, number, seconds):
        event = {"playCursorInSeconds": seconds, "mediaLengthInSeconds": 3000}
        return title(
            item_id,
            "Episode",
            context="Continue",
            seasonNumber=season,
            episodeNumber=number,
            playable={"playEvent": event if seconds is not None else None},
        )

    film = {"playCursorInSeconds": 0, "mediaLengthInSeconds": 3000}
    apple.lists[atv.UP_NEXT] = [
        episode("unstarted", 1, 1, 5),
        episode("started", 1, 1, 60),
        episode("unknown", 1, 1, None),
        episode("next", 1, 2, 0),
        episode("tenth", 1, 10, 0),
        episode("season", 2, 1, 0),
        title("film", context="Continue", playable={"playEvent": film}),
    ]
    await apple_entry.runtime_data.async_refresh()
    items = apple_entry.runtime_data.data.continue_watching
    assert [item.id for item in items] == [
        "started",
        "unknown",
        "next",
        "tenth",
        "season",
        "film",
    ]
    details = await async_get_config_entry_diagnostics(hass, apple_entry)
    assert details["not_started"] == 1


async def test_empty_lists(apple, apple_entry):
    apple.lists = {path: [] for path in apple.lists}
    await apple_entry.runtime_data.async_refresh()
    assert apple_entry.runtime_data.last_update_success
    assert apple_entry.runtime_data.data.continue_watching == []
    assert apple_entry.runtime_data.data.watchlist == []


async def test_unknown_answer(apple, apple_entry):
    del apple.lists[atv.WATCHLIST]
    await apple_entry.runtime_data.async_refresh()
    assert not apple_entry.runtime_data.last_update_success


async def test_diagnostics(hass, apple_entry):
    details = await async_get_config_entry_diagnostics(hass, apple_entry)
    assert details["details"] == {
        "country": "nl",
        "up_next": {"Continue": 2, "AddedToUpNext": 1, "NextEpisode": 1},
    }
    assert "Title" not in json.dumps(details)


async def test_redirect_is_not_followed(apple, apple_entry):
    apple.redirect = True
    before = len(apple.requests)
    await apple_entry.runtime_data.async_refresh()
    assert not apple_entry.runtime_data.last_update_success
    assert apple.requests[before:] == ["/nl", "user/settings"]


async def test_token_stays_private(hass, apple, plex, caplog):
    caplog.set_level(logging.DEBUG)
    entry = MockConfigEntry(
        domain="watch_hub",
        title="Apple TV",
        data={"service": "apple_tv", "token": TOKEN, "country": "NL"},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    apple.redirect = True
    await entry.runtime_data.async_refresh()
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
        result["flow_id"], {"next_step_id": "apple_tv"}
    )


async def test_add(hass, plex, apple):
    flow = (await _start(hass))["flow_id"]
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow, {"token": "nope", "country": "NL"})
    assert result["errors"] == {"base": "apple_tv_missing_token"}
    result = await configure(flow, {"token": NEW_TOKEN, "country": "NL"})
    assert result["errors"] == {"base": "apple_tv_invalid_auth"}
    apple.redirect = True
    result = await configure(flow, {"token": TOKEN, "country": "NL"})
    assert result["errors"] == {"base": "apple_tv_cannot_connect"}
    apple.redirect = False
    result = await configure(flow, {"token": TOKEN, "country": "NL"})
    assert result["title"] == "Apple TV"
    assert result["data"] == {"service": "apple_tv", "token": TOKEN, "country": "NL"}
    await hass.async_block_till_done()

    flow = (await _start(hass))["flow_id"]
    result = await configure(flow, {"token": TOKEN, "country": "NL"})
    assert result["reason"] == "already_configured"


async def test_reauth(hass, apple, apple_entry):
    apple.tokens = {NEW_TOKEN}
    await apple_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    # The last good lists stay, instead of the empty ones Apple would send
    assert len(apple_entry.runtime_data.data.continue_watching) == 2
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "apple_tv_reauth"
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow["flow_id"], {"token": TOKEN})
    assert result["errors"] == {"base": "apple_tv_invalid_auth"}
    result = await configure(flow["flow_id"], {"token": NEW_TOKEN})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert apple_entry.data["token"] == NEW_TOKEN
    assert apple_entry.state is ConfigEntryState.LOADED


async def _other_token(hass, apple):
    apple.tokens = {TOKEN, NEW_TOKEN}
    flow = (await _start(hass))["flow_id"]
    return await hass.config_entries.flow.async_configure(
        flow, {"token": NEW_TOKEN, "country": "NL"}
    )


async def test_same_account_with_another_token(hass, apple, apple_entry):
    assert (await _other_token(hass, apple))["reason"] == "already_configured"


async def test_second_account(hass, apple, apple_entry):
    apple.lists[atv.WATCHLIST] = [title("m1"), title("m9")]
    assert (await _other_token(hass, apple))["title"] == "Apple TV"


async def test_reauth_with_another_account(hass, apple, apple_entry):
    apple.tokens = {NEW_TOKEN}
    await apple_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress()
    lists = apple.lists
    apple.lists = {atv.UP_NEXT: [], atv.WATCHLIST: [title("x1"), title("x2")]}
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow["flow_id"], {"token": NEW_TOKEN})
    assert result["errors"] == {"base": "apple_tv_wrong_account"}
    apple.lists = {**lists, atv.WATCHLIST: [title("m1"), title("x2")]}
    result = await configure(flow["flow_id"], {"token": NEW_TOKEN})
    assert result["reason"] == "reauth_successful"


def test_last_watched():
    def last(event, **kwargs):
        item = title("m", playable={"playEvent": event}, timestamp=1_781_000_000_000)
        return atv.parse_item(item, **{"with_progress": True} | kwargs).last_watched

    assert last({"occurredAt": 1_780_000_000_000}) == 1_780_000_000
    assert last(None) == 1_781_000_000
    assert last(None, with_progress=False) is None
