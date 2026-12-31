"""Test Prime Video against a simulated website. All secrets here are made up.

The pages are built up like those of primevideo.com for a signed-in account.
"""

import json
import logging
from unittest.mock import patch

import pytest
from aiohttp import web
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry
from yarl import URL

from custom_components.watch_hub.diagnostics import async_get_config_entry_diagnostics
from custom_components.watch_hub.providers import prime_video as pv
from custom_components.watch_hub.providers.base import ProviderAuthError, ProviderError
from custom_components.watch_hub.providers.web import HttpError

SECRET = "FAKE-SECRET"
COOKIES = {"session-id": "1-2-3", "at-main-av": f"Atza|{SECRET}", "x-main-av": '"a@b"'}
HEADER = "; ".join(f"{k}={v}" for k, v in COOKIES.items())
IMAGE = "https://images-eu.ssl-images-amazon.com/images/S/pv-target-images/0a1b"


def card(number, kind="Movie", title=None, display=None, **extra):
    title = title or f"Title {number}"
    return {
        "titleID": f"amzn1.dv.gti.{number}",
        "entityType": kind,
        "title": title,
        "displayTitle": display or title,
        "link": {"url": f"/region/eu/detail/ID{number}/ref=atv_x?jic={SECRET}"},
        "images": {"cover": {"url": f"{IMAGE}{number}._UR1920,1080_CLs%7C1,2_.jpg"}},
        **extra,
    }


def row(cards, *, watching=False, total=None, start=None):
    result = {
        "containerType": "StandardCarousel",
        "title": "Naam",
        "isContinueWatching": watching,
        "entities": cards,
        "estimatedTotal": len(cards) if total is None else total,
    }
    if start is not None:
        result |= {
            "paginationTargetId": "target",
            "paginationServiceToken": f"{SECRET}-token-{start}",
            "paginationStartIndex": start,
        }
    return result


class FakePrimeVideo:
    """Stands in for PrimeVideoProvider._request."""

    def __init__(self):
        self.active = "id-a"
        self.customer = "customer"
        self.locked = set()
        self.switch_works = True
        self.landing = None
        self.refuse_token = False
        self.history = []
        self.calls = []
        self.watching = row(
            [
                card(
                    1,
                    "TV Show",
                    "Elle - Seizoen 1",
                    "Elle",
                    progress={"isLive": False, "percentage": 25.0},
                    playbackAction={"resumeTime": 600},
                ),
                card(2, "TV Show", "The List - S2", "The List"),
                card(3, progress={"percentage": 50.2}),
                card(4, "Live Event"),
            ],
            watching=True,
        )
        self.watchlist = [card(i) for i in range(100, 350)]

    def profile(self, letter):
        profile_id = f"id-{letter}"
        return {
            "id": profile_id,
            "name": {"a": "Ada", "b": "Bo"}[letter],
            "switchLink": {
                "partialURL": "/region/eu/profiles/switch",
                "query": {"pid": profile_id, "csrfToken": SECRET},
            },
        }

    def html(self, body):
        others = [x for x in "ab" if f"id-{x}" != self.active]
        body["sitewide"] = {
            "sitewide-navigation-bar": {
                "profiles": {
                    "activeProfile": self.profile(self.active[-1]),
                    "otherProfiles": [self.profile(x) for x in others],
                    "permissions": {
                        "editAndEnterPermissions": {
                            f"id-{x}": {
                                "enterPermission": {
                                    "action": "CHALLENGE"
                                    if f"id-{x}" in self.locked
                                    else "ALLOWED"
                                }
                            }
                            for x in "ab"
                        }
                    },
                }
            }
        }
        store = {"RequestContext": {"customerID": self.customer, "x": SECRET}}
        data = {"init": {"preparations": {"body": body}}}
        return (
            '<script id="dv-web-global-store-data" type="application/json">'
            f"{json.dumps(store)}</script>"
            '<script id="dv-web-page-hydration-data" type="application/json">'
            f"{json.dumps(data)}</script>"
        )

    async def request(self, method, url, **kwargs):
        self.calls.append((method, URL(url).path))
        data = kwargs.get("data")
        if url == pv.HOME_URL:
            rows = [row([card(9)])]
            if self.watching and self.landing is None:
                rows.append(self.watching)
            query = {
                "contentId": "home",
                "contentType": "home",
                "dynamicFeatures": ["integration", "Remaster"],
                "serviceToken": SECRET,
                "startIndex": "7",
            }
            body = {"containers": rows, "pagination": {"queryParameters": query}}
            return self.html(body), URL(url)
        if url == pv.WATCHLIST_URL:
            rows = []
            if self.watchlist:
                rows.append(row(self.watchlist[:20], total=250, start=20))
            return self.html({"content": {"baseOutput": {"containers": rows}}}), URL(
                url
            )
        if url.endswith("/region/eu/api/getWatchHistorySettingsPage"):
            if self.history is None:
                raise HttpError("Prime Video", 403)
            args = json.loads(kwargs["params"]["widgetArgs"])
            page = int(args.get("nextToken", 0))
            content = {"titles": self.history[page : page + 1]}
            if page + 1 < len(self.history):
                content["nextToken"] = str(page + 1)
            widgets = [{"content": None}, {"content": {"content": content}}]
            return json.dumps({"widgets": widgets}), URL(url)
        assert method == "POST"
        if url.endswith("/profiles/switch"):
            assert data["csrfToken"] == SECRET
            if self.switch_works:
                self.active = data["pid"]
            return "{}", URL(url)
        params = dict(data)
        assert {name for name, _ in pv.API_PARAMS} <= set(params)
        if url == pv.ROWS_URL:
            assert params["pageId"] == params["pageType"] == "home"
            assert ("dynamicFeatures", "Remaster") in data
            return json.dumps({"containers": self.landing or []}), URL(url)
        assert url == pv.ITEMS_URL
        start = int(params["startIndex"])
        assert params["serviceToken"] == f"{SECRET}-token-{start}"
        if self.refuse_token:
            return '{"entities": [], "hasMoreItems": false}', URL(url)
        end = start + int(params["pageSize"])
        return json.dumps(
            {
                "entities": self.watchlist[start:end],
                "hasMoreItems": end < len(self.watchlist),
                "pagination": {
                    "queryParameters": {
                        "targetId": "target",
                        "serviceToken": f"{SECRET}-token-{end}",
                        "startIndex": str(end),
                    }
                },
            }
        ), URL(url)


@pytest.fixture
def site():
    site = FakePrimeVideo()
    with patch.object(
        pv.PrimeVideoProvider,
        "_request",
        lambda _self, method, url, **kw: site.request(method, url, **kw),
    ):
        yield site


@pytest.fixture
async def prime_entry(hass, plex, site):
    entry = MockConfigEntry(
        domain="watch_hub",
        title="Prime Video (Ada)",
        unique_id="prime_video_id-a",
        data={
            "service": "prime_video",
            "cookies": dict(COOKIES),
            "profile_id": "id-a",
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize(
    "text",
    [
        HEADER,
        f"Cookie: {HEADER}",
        json.dumps([{"name": k, "value": v} for k, v in COOKIES.items()]),
    ],
)
def test_parse_cookies(text):
    assert pv.parse_cookies(text) == COOKIES


@pytest.mark.parametrize("text", ["", "session-id=1", "at-main-av=", "[broken", "[1]"])
def test_parse_cookies_without_sign_in(text):
    with pytest.raises(ValueError):
        pv.parse_cookies(text)


async def test_lists(hass, prime_entry, site):
    data = prime_entry.runtime_data.data
    show, upcoming, film = data.continue_watching
    assert show.as_dict() == {
        "id": "amzn1.dv.gti.1",
        "title": "Elle",
        "type": "show",
        "url": "https://www.primevideo.com/region/eu/detail/ID1",
        "image": f"{IMAGE}1._UR640,360_.jpg",
        "poster": None,
        "episode": "Seizoen 1",
        "progress": 25,
        "minutes_left": 30,
        "year": None,
        "catalog_id": None,
        "imdb_id": None,
        "imdb_rating": None,
        "last_watched": None,
        "imdb_votes": None,
    }
    assert (upcoming.episode, upcoming.progress) == ("S2", None)
    assert (film.type, film.progress, film.minutes_left) == ("movie", 50, None)
    # 20 on the page, then pages of 100
    assert [item.id for item in data.watchlist] == [
        f"amzn1.dv.gti.{i}" for i in range(100, 350)
    ]
    assert site.calls.count(("POST", "/api/paginateCollection")) == 3
    assert ("POST", "/api/getLandingPage") not in site.calls


async def test_continue_watching_further_down(hass, prime_entry, site):
    site.landing = [row([card(8)]), site.watching]
    await prime_entry.runtime_data.async_refresh()
    assert len(prime_entry.runtime_data.data.continue_watching) == 3


async def test_empty_lists(hass, prime_entry, site):
    site.watching, site.watchlist = None, []
    await prime_entry.runtime_data.async_refresh()
    assert prime_entry.runtime_data.last_update_success
    assert prime_entry.runtime_data.data == pv.WatchData()


async def test_part_of_a_list_is_an_error(hass, prime_entry, site):
    site.refuse_token = True
    await prime_entry.runtime_data.async_refresh()
    assert not prime_entry.runtime_data.last_update_success
    assert len(prime_entry.runtime_data.data.watchlist) == 250


async def test_switches_back_to_the_chosen_profile(hass, prime_entry, site):
    assert ("POST", "/region/eu/profiles/switch") not in site.calls
    site.active = "id-b"
    await prime_entry.runtime_data.async_refresh()
    assert site.active == "id-a"
    assert prime_entry.runtime_data.last_update_success


@pytest.mark.parametrize(("locked", "works"), [({"id-a"}, True), (set(), False)])
async def test_never_shows_another_profile(hass, prime_entry, site, locked, works):
    site.active, site.locked, site.switch_works = "id-b", locked, works
    await prime_entry.runtime_data.async_refresh()
    assert not prime_entry.runtime_data.last_update_success
    assert site.active == "id-b"


async def test_add(hass, plex, site):
    configure = hass.config_entries.flow.async_configure
    result = await hass.config_entries.flow.async_init(
        "watch_hub", context={"source": SOURCE_USER}
    )
    result = await configure(result["flow_id"], {"next_step_id": "prime_video"})
    result = await configure(result["flow_id"], {"cookies": "session-id=1"})
    assert result["errors"] == {"base": "prime_video_missing_cookies"}
    site.customer = None
    result = await configure(result["flow_id"], {"cookies": HEADER})
    assert result["errors"] == {"base": "prime_video_invalid_auth"}
    site.customer = "customer"
    result = await configure(result["flow_id"], {"cookies": HEADER})
    assert result["step_id"] == "prime_video_profile"
    result = await configure(result["flow_id"], {"profile_id": "id-b"})
    assert result["title"] == "Prime Video (Bo)"
    assert result["data"]["cookies"] == COOKIES
    await hass.async_block_till_done()
    assert site.active == "id-b"


async def test_sign_in_again(hass, prime_entry, site):
    site.customer = None
    await prime_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["step_id"] == "prime_video_reauth"
    site.customer = "customer"
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"cookies": HEADER.replace(SECRET, "new")}
    )
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert prime_entry.data["cookies"]["at-main-av"] == "Atza|new"
    assert prime_entry.state is ConfigEntryState.LOADED


async def test_secrets_stay_in_the_config_entry(
    hass, prime_entry, site, caplog, hass_ws_client
):
    caplog.set_level(logging.DEBUG)
    await prime_entry.runtime_data.async_refresh()
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "watch_hub/subscribe"})
    await client.receive_json()
    card_data = await client.receive_json()
    assert card_data["event"]["services"]
    diagnostics = await async_get_config_entry_diagnostics(hass, prime_entry)
    assert diagnostics["details"]["cards"]["home"] == {
        "TV Show": 2,
        "Movie": 1,
        "Live Event": 1,
    }
    assert "Elle" not in str(diagnostics)
    states = [state.as_dict() for state in hass.states.async_all()]

    # Also when the page can't be read
    broken = '<script id="dv-web-global-store-data">{broken ' + SECRET + "</script>"
    with patch.object(site, "html", lambda body: broken):
        await prime_entry.runtime_data.async_refresh()
    assert not prime_entry.runtime_data.last_update_success
    for place in (caplog.text, card_data, diagnostics, states):
        assert SECRET not in str(place)


async def test_cookies_only_go_to_prime_video(hass, socket_enabled):
    jar = pv.create_session(hass, COOKIES).cookie_jar
    sent = {k: m.value for k, m in jar.filter_cookies(URL(pv.HOME_URL)).items()}
    assert sent == COOKIES
    for url in (
        "https://www.amazon.com",
        "https://evilprimevideo.com",
        "http://www.primevideo.com",
    ):
        assert not jar.filter_cookies(URL(url))


async def _offline(func, *args):
    return func(*args)


@pytest.mark.parametrize(
    ("status", "location", "error"),
    [
        (401, None, ProviderAuthError),
        (503, None, HttpError),
        (302, "/auth-redirect", ProviderAuthError),
        (302, "/elsewhere", ProviderError),
    ],
)
async def test_http_errors(
    hass, socket_enabled, aiohttp_server, status, location, error
):
    async def home(_):
        headers = {"Location": location} if location else {}
        return web.Response(status=status, headers=headers)

    async def other(_):
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_get("/", home)
    app.router.add_get("/{path:.+}", other)
    server = await aiohttp_server(app)
    provider = pv.PrimeVideoProvider(
        pv.create_session(hass, COOKIES), COOKIES, None, _offline
    )
    with pytest.raises(ProviderError) as caught:
        await provider._load_page(str(server.make_url("/")))
    assert type(caught.value) is error


async def test_repeated_parameters_are_sent(hass, socket_enabled, aiohttp_server):
    async def echo(request):
        form = await request.post()
        return web.json_response({"features": form.getall("dynamicFeatures")})

    app = web.Application()
    app.router.add_post("/", echo)
    server = await aiohttp_server(app)
    provider = pv.PrimeVideoProvider(
        pv.create_session(hass, COOKIES), COOKIES, None, _offline
    )
    answer = await provider._api(str(server.make_url("/")), pv.API_PARAMS)
    assert answer == {"features": ["integration", "HorizontalPagination"]}


async def test_last_watched(hass, prime_entry, site, freezer):
    freezer.move_to("2026-06-15T12:00:00+00:00")

    def viewed(number, day, *children):
        time = None if children else (1_780_000_000 + day) * 1000
        title_id = f"amzn1.dv.gti.{number}"
        return {"gti": title_id, "time": time, "children": list(children)}

    site.history = [
        {"date": "x", "titles": [viewed(1, 0, viewed(50, 9), viewed(51, 5))]},
        {"date": "y", "titles": [viewed(1, 0, viewed(52, 3)), viewed(3, 2)]},
        {"date": "z", "titles": [viewed(60, 1)]},
    ]
    coordinator = prime_entry.runtime_data
    await coordinator.async_refresh()
    times = [item.last_watched for item in coordinator.data.continue_watching]
    # The second was never watched, so it goes by its place: just before the third
    assert times == [1_780_000_009, 1_780_000_003, 1_780_000_002]
    details = await async_get_config_entry_diagnostics(hass, prime_entry)
    assert details["details"]["watch_history"]["found"] == 2


async def test_lists_without_watch_history(hass, prime_entry, site):
    site.history = None
    coordinator = prime_entry.runtime_data
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert len(coordinator.data.continue_watching) == 3
    details = await async_get_config_entry_diagnostics(hass, prime_entry)
    assert "403" in details["details"]["watch_history"]["error"]
