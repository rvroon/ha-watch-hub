"""Test opening titles on an Apple TV box, against simulated media player actions."""

import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.watch_hub import play
from custom_components.watch_hub.providers.apple_tv import AppleTvProvider
from custom_components.watch_hub.providers.base import WatchItem
from custom_components.watch_hub.providers.max import PLAY_URL, MaxProvider
from custom_components.watch_hub.providers.netflix import NetflixProvider
from custom_components.watch_hub.providers.plex import (
    PlexProvider,
    continue_watching_item,
    watchlist_item,
)
from custom_components.watch_hub.providers.prime_video import PrimeVideoProvider
from custom_components.watch_hub.providers.skyshowtime import SkyShowtimeProvider

from .conftest import episode, movie

SKY = "https://www.skyshowtime.com/watch/asset"


def item(url="https://x/1", key="1", kind="show"):
    return WatchItem(id=key, title="A Show", type=kind, url=url)


def link(provider, title):
    return provider.tv_url(provider, title)


@pytest.fixture
def box(hass, monkeypatch):
    """An Apple TV that is on, and what is asked of it."""
    sent, waits = [], []
    entry = MockConfigEntry(domain="apple_tv")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("apple_tv", "box")}
    )
    registry = er.async_get(hass)
    player, remote = (
        registry.async_get_or_create(
            domain, "apple_tv", "box", device_id=device.id, config_entry=entry
        ).entity_id
        for domain in ("media_player", "remote")
    )
    box = SimpleNamespace(
        player=player, remote=remote, sent=sent, waits=waits, refuse=(), on_wait=None
    )

    def state(value):
        hass.states.async_set(
            player, value, {"source_list": ["HBO Max", "Netflix", "Plex", "TV"]}
        )

    box.state = state
    state("idle")

    async def action(call):
        data = dict(call.data)
        [target] = [data.pop("entity_id")]
        sent.append((call.service, target, data))
        if call.service in box.refuse:
            raise HomeAssistantError("Open URL failed")
        if call.service == "turn_on":
            state("idle")

    for domain, service in (
        ("media_player", "turn_on"),
        ("media_player", "play_media"),
        ("media_player", "select_source"),
        ("remote", "send_command"),
    ):
        hass.services.async_register(domain, service, action)

    async def sleep(seconds):
        waits.append(seconds)
        if box.on_wait:
            await box.on_wait()

    monkeypatch.setattr(play, "asyncio", SimpleNamespace(sleep=sleep))
    return box


async def start(hass, box, provider, title, *, watching=True):
    return await play.async_play(
        hass, box.player, FakeProvider(provider), title, watching=watching, context=None
    )


class FakeProvider:
    """The parts of a provider that play needs, without a session."""

    def __init__(self, provider):
        self.name, self.tv_app = provider.name, provider.tv_app
        self.tv_select = provider.tv_select
        self.tv_url = lambda title: link(provider, title)


def services(box):
    return [service for service, *_ in box.sent]


# --- Links -------------------------------------------------------------------


def test_links():
    """The formats that were seen to work on an Apple TV."""
    title = item("https://tv.apple.com/nl/episode/x/umc.1")
    assert link(AppleTvProvider, title) == title.url
    title = item(f"{PLAY_URL}/show/aaa")
    assert link(MaxProvider, title) == title.url
    assert link(MaxProvider, item(PLAY_URL)) is None
    assert (
        link(PrimeVideoProvider, item(key="amzn1.dv.gti.ca8b"))
        == "https://app.primevideo.com/detail?gti=amzn1.dv.gti.ca8b"
    )
    assert link(PrimeVideoProvider, item(key="B00X")) is None
    assert link(NetflixProvider, item()) is None


def test_plex_links():
    provider = PlexProvider(None, "server-1")
    media = SimpleNamespace(**vars(episode(3333, "A Show")))
    assert provider.tv_url(continue_watching_item(media, "server-1")) == (
        "plex://libraries/server-1/unmatched/%2Flibrary%2Fmetadata%2F3333"
    )
    assert provider.tv_url(watchlist_item(movie("5d77", "Later"))) is None


def test_skyshowtime_episode_link():
    title = item(f"{SKY}/tv/a-show/s-1/seasons/3/episodes/pilot-episode-14/e-1")
    assert link(SkyShowtimeProvider, title) == (
        "https://www.skyshowtime.com/deeplink?deeplinkData=%7B%22pvid%22%3A%22e-1%22"
        "%2C%22type%22%3A%22PROGRAMME%22%2C%22action%22%3A%22PLAY%22%7D"
    )


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (
            item(f"{SKY}/movie/a-film/m-1", kind="movie"),
            {"pvid": "m-1", "type": "PROGRAMME", "action": "PLAY"},
        ),
        (
            item(f"{SKY}/tv/a-show/s-1"),
            {"providerSeriesId": "s-1", "type": "SERIES", "action": "PDP"},
        ),
        (item("https://www.skyshowtime.com"), None),
    ],
)
def test_skyshowtime_other_links(title, expected):
    url = link(SkyShowtimeProvider, title)
    data = url and json.loads(parse_qs(urlsplit(url).query)["deeplinkData"][0])
    assert data == expected


# --- Playing -----------------------------------------------------------------


async def test_apple_tv_presses_select(hass, box):
    assert await start(hass, box, AppleTvProvider, item())
    assert box.sent == [
        (
            "play_media",
            box.player,
            {"media_content_type": "url", "media_content_id": "https://x/1"},
        ),
        ("send_command", box.remote, {"command": "select"}),
    ]
    assert box.waits == [play.PAGE_SECONDS]


async def test_never_selects_what_may_be_for_sale(hass, box):
    assert await start(hass, box, AppleTvProvider, item(), watching=False)
    assert services(box) == ["play_media"]


async def test_never_selects_a_profile(hass, box):
    assert await start(hass, box, MaxProvider, item(f"{PLAY_URL}/show/a"))
    assert services(box) == ["play_media"]


async def test_no_select_after_another_title(hass, box):
    """The press would land in the app that was opened since."""

    async def another():
        box.on_wait = None
        await start(hass, box, MaxProvider, item(f"{PLAY_URL}/show/a"))

    box.on_wait = another
    await start(hass, box, AppleTvProvider, item())
    assert services(box) == ["play_media", "play_media"]


async def test_no_select_after_turning_off(hass, box):
    async def off():
        box.state("off")

    box.on_wait = off
    await start(hass, box, AppleTvProvider, item())
    assert services(box) == ["play_media"]


async def test_turns_on_first(hass, box):
    box.state("off")
    await start(hass, box, MaxProvider, item(f"{PLAY_URL}/show/a"))
    assert services(box) == ["turn_on", "play_media"]


async def test_only_opens_the_app(hass, box):
    assert not await start(hass, box, NetflixProvider, item())
    assert box.sent == [("select_source", box.player, {"source": "Netflix"})]


async def test_refused_link_opens_the_app(hass, box):
    box.refuse = ("play_media",)
    assert not await start(hass, box, AppleTvProvider, item())
    assert box.sent[-1] == ("select_source", box.player, {"source": "TV"})


async def test_app_not_installed(hass, box):
    box.refuse = ("play_media",)
    with pytest.raises(HomeAssistantError) as error:
        await start(hass, box, SkyShowtimeProvider, item(f"{SKY}/tv/a/s-1"))
    assert error.value.translation_key == "app_not_opened"
    assert services(box) == ["play_media"]


async def test_not_an_apple_tv(hass, box):
    other = er.async_get(hass).async_get_or_create("media_player", "sonos", "1")
    for entity_id in (other.entity_id, box.remote, "media_player.unknown"):
        box.player = entity_id
        with pytest.raises(ServiceValidationError):
            await start(hass, box, AppleTvProvider, item())
    assert box.sent == []


async def test_unavailable(hass, box):
    box.state("unavailable")
    with pytest.raises(ServiceValidationError):
        await start(hass, box, AppleTvProvider, item())
    assert box.sent == []


# --- From the card and from automations --------------------------------------


async def test_action(hass, entry, box):
    data = {"title": "a show", "entity_id": box.player}
    await hass.services.async_call("watch_hub", "play", data, blocking=True)
    url = "plex://libraries/server-1/unmatched/%2Flibrary%2Fmetadata%2F1"
    assert box.sent == [
        (
            "play_media",
            box.player,
            {"media_content_type": "url", "media_content_id": url},
        )
    ]
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "watch_hub", "play", data | {"title": "Unknown"}, blocking=True
        )


async def test_action_prefers_a_service_that_opens_titles(
    hass, entry, box, monkeypatch
):
    """Of two titles with the same name, take the one that can be opened."""
    provider = entry.runtime_data.provider
    monkeypatch.setattr(
        type(entry.runtime_data),
        "items",
        lambda _: iter([(item(key="1"), True), (item("https://x/2", "2"), False)]),
    )
    monkeypatch.setattr(
        provider, "tv_url", lambda it: it.url if it.id == "2" else None, raising=False
    )
    data = {"title": "A Show", "entity_id": box.player}
    await hass.services.async_call("watch_hub", "play", data, blocking=True)
    [(service, _, sent)] = box.sent
    assert (service, sent["media_content_id"]) == ("play_media", "https://x/2")


async def test_card(hass, entry, box, hass_ws_client):
    client = await hass_ws_client(hass)

    async def ask(**changes):
        await client.send_json_auto_id(
            {
                "type": "watch_hub/play",
                "entry_id": entry.entry_id,
                "item_id": "2",
                "entity_id": box.player,
            }
            | changes
        )
        return await client.receive_json()

    assert (await ask())["result"] == {"opened_title": True}
    assert (await ask(item_id="abc"))["result"] == {"opened_title": False}
    data = entry.runtime_data.as_dict()
    assert [item["opens_on_tv"] for item in data["continue_watching"]] == [True, True]
    assert [item["opens_on_tv"] for item in data["watchlist"]] == [False]
    assert (await ask(item_id="nope"))["error"]["code"] == "not_found"
    assert (await ask(entry_id="nope"))["error"]["code"] == "not_found"
    answer = await ask(entity_id="media_player.unknown")
    assert "media_player.unknown isn't a media player" in answer["error"]["message"]
