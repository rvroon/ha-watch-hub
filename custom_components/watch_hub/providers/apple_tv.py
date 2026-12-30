"""Read Continue Watching and the watchlist from the Apple TV website.

Apple has no public API for these. This does what tv.apple.com does: load the
page for the website's own token and request parameters, then ask its API for
the lists with the user's "media-user-token".

That token comes from the config entry. Never log it.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, ClassVar, override
from urllib.parse import quote, unquote

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .base import (
    Provider,
    ProviderAuthError,
    ProviderError,
    WatchData,
    WatchItem,
    release_year,
)

BASE_URL = "https://tv.apple.com"
API_URL = f"{BASE_URL}/api/uts/v3"
TIMEOUT = aiohttp.ClientTimeout(total=30)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
)

TOKEN_COOKIE = "media-user-token"
SETTINGS = "user/settings"
# There is a "shelves/continue-watching" too, but that one stays empty
UP_NEXT = "shelves/uts.col.UpNext"
WATCHLIST = "shelves/uts.col.Watchlist"
# Up Next also holds the watchlist, marked with this context
ON_WATCHLIST = "AddedToUpNext"

MAX_PAGES = 20
KINDS = {"Movie": "movie", "Show": "show", "Episode": "show"}

_PAGE_DATA_RE = re.compile(
    r'<script[^>]*id="serialized-server-data"[^>]*>(.*?)</script>', re.DOTALL
)
_TOKEN_RE = re.compile(r"[\x21-\x7e]{20,}")


class AppleTvHttpError(ProviderError):
    """Apple answered with an error status."""

    def __init__(self, status: int) -> None:
        """Initialize the error."""
        super().__init__(f"Apple TV answered with HTTP {status}")
        self.status = status


@dataclass(slots=True)
class SiteConfig:
    """What the website sends along with each request."""

    developer_token: str = field(repr=False)
    params: dict[str, str] = field(repr=False)


# --- Parsing -----------------------------------------------------------------


def parse_token(text: str) -> str:
    """Read the token from its bare value or from a whole Cookie header.

    Raises ValueError when there is no usable token.
    """
    text = text.strip()
    if match := re.search(rf"{TOKEN_COOKIE}\s*[=:]\s*([^;\s]+)", text, re.IGNORECASE):
        text = match.group(1)
    text = unquote(text.strip("\"'"))
    # It is sent as a header, so it can't hold spaces or line breaks
    if not _TOKEN_RE.fullmatch(text) or ";" in text:
        raise ValueError("No token found")
    return text


def _dig(value: Any, *path: str) -> Any:
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def parse_page(html: str) -> SiteConfig:
    """Read the token and the request parameters of the website."""
    if not (match := _PAGE_DATA_RE.search(html)):
        raise ProviderError("Apple TV returned a page without data")
    try:
        parts = _dig(json.loads(match.group(1)), "data")
    except ValueError:
        raise ProviderError("The Apple TV page could not be read") from None
    for part in parts if isinstance(parts, list) else []:
        token = _dig(part, "data", "configureParams", "developerToken")
        params = _dig(
            part,
            "data",
            "configuration",
            "applicationProps",
            "requiredParamsMap",
            "Default",
        )
        if token and isinstance(params, dict):
            return SiteConfig(
                str(token), {str(name): str(value) for name, value in params.items()}
            )
    raise ProviderError("The Apple TV page has no request settings")


def _number(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return int(value) if value > 0 else 0


def _image_url(image: Any, width: int) -> str | None:
    """Fill in the size and format of an image address."""
    template = _dig(image, "url")
    full_width = _number(_dig(image, "width"))
    full_height = _number(_dig(image, "height"))
    if (
        not isinstance(template, str)
        or not template.startswith("https://")
        or not full_width
        or not full_height
    ):
        return None
    url = (
        template.replace("{w}", str(width))
        .replace("{h}", str(round(width * full_height / full_width)))
        .replace("{c}", "")
        .replace("{f}", "jpg")
    )
    return None if "{" in url else url


def _images(item: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return a landscape and a portrait image."""
    landscape = portrait = None
    for name in (
        "shelfItemImage",
        "posterArt",
        "showPosterArt",
        "shelfImageBackground",
    ):
        image = _dig(item, "images", name)
        if _number(_dig(image, "width")) > _number(_dig(image, "height")):
            landscape = landscape or _image_url(image, 640)
        else:
            portrait = portrait or _image_url(image, 400)
    return landscape, portrait


def _playable(item: dict[str, Any]) -> dict[str, Any]:
    """Return what the website would play for a title."""
    playable = item.get("playable")
    if not playable:
        playables = item.get("playables")
        if isinstance(playables, dict):
            playables = list(playables.values())
        playable = playables[0] if isinstance(playables, list) and playables else None
    return playable if isinstance(playable, dict) else {}


def parse_item(item: Any, *, with_progress: bool) -> WatchItem | None:
    """Turn a title into an item, None for matches, channels and the like."""
    kind = _dig(item, "type")
    item_id = _dig(item, "id")
    if kind not in KINDS or not item_id:
        return None

    playable = _playable(item)
    metadata = playable.get("canonicalMetadata")
    title = item.get("title")
    if kind == "Episode":
        title = _dig(metadata, "showTitle") or item.get("showTitle") or title
    elif kind == "Movie":
        title = title or _dig(metadata, "movieTitle")

    episode = progress = minutes_left = None
    if with_progress:
        if kind != "Movie":
            season, number = (
                _number(item.get(name) or _dig(metadata, name))
                for name in ("seasonNumber", "episodeNumber")
            )
            code = f"S{season}:E{number}" if season and number else ""
            name = item.get("title") if kind == "Episode" else None
            episode = " ".join(str(part) for part in (code, name) if part) or None
        event = playable.get("playEvent")
        # Without an event, Apple doesn't know how far someone is
        total = _number(_dig(event, "mediaLengthInSeconds"))
        if total and not _dig(event, "isDone"):
            position = min(_number(_dig(event, "playCursorInSeconds")), total)
            progress = round(100 * position / total)
            minutes_left = round((total - position) / 60)

    url = str(item.get("url") or "").partition("?")[0]
    if not url.startswith(f"{BASE_URL}/"):
        url = f"{BASE_URL}/{kind.lower()}/{quote(str(item_id), safe='')}"
    image, poster = _images(item)
    # An episode or season has an id and a date of its own
    whole = kind in ("Movie", "Show")
    catalog_id = item_id if whole else item.get("showId")
    return WatchItem(
        id=str(item_id),
        title=str(title or item_id),
        type=KINDS[kind],
        year=release_year(item.get("releaseDate")) if whole else None,
        catalog_id=str(catalog_id) if catalog_id else None,
        url=url,
        image=image,
        poster=poster,
        episode=episode,
        progress=progress,
        minutes_left=minutes_left,
    )


def _not_started(item: WatchItem) -> bool:
    """Tell if nothing was watched yet of a series in Continue Watching.

    The first episode of a later season is the next one to watch, so that isn't one.
    """
    return item.progress == 0 and (item.episode or "").split(" ")[0] == "S1:E1"


# --- Provider ----------------------------------------------------------------


def create_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Create a session that keeps Apple's cookies out of the shared one."""
    return async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())


class AppleTvProvider(Provider):
    """Apple TV, read with the session of one account."""

    key = "apple_tv"
    name = "Apple TV"
    tmdb_names: ClassVar = ("Apple TV", "Apple TV Plus")
    tv_app = "TV"
    tv_select = True
    wikidata_properties: ClassVar = {"movie": "P9586", "show": "P9751"}
    # A private website: keep the number of visits low
    update_interval = timedelta(minutes=30)

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str,
        country: str,
        run_in_executor: Callable[..., Awaitable[Any]],
    ) -> None:
        """Initialize the provider. The country is that of the Apple Account."""
        self._session = session
        self._token = token
        self._country = country.lower()
        self._run = run_in_executor
        self._contexts: Counter[str] = Counter()
        self._not_started = 0

    async def async_check(self) -> None:
        """Raise an error when the lists can't be read with this token."""
        await self._sign_in()

    @override
    def tv_url(self, item: WatchItem) -> str | None:
        """Return the link of a title, which the app opens as it is."""
        return item.url

    async def async_fetch(self) -> WatchData:
        """Read Continue Watching and the watchlist."""
        config = await self._sign_in()
        up_next = await self._shelf(config, UP_NEXT)
        self._contexts = Counter(str(_dig(item, "context")) for item in up_next)
        watching = self._parse(
            [item for item in up_next if _dig(item, "context") != ON_WATCHLIST],
            with_progress=True,
        )
        started = [item for item in watching if not _not_started(item)]
        self._not_started = len(watching) - len(started)
        return WatchData(
            continue_watching=started,
            watchlist=self._parse(
                await self._shelf(config, WATCHLIST), with_progress=False
            ),
        )

    def diagnostics(self) -> dict[str, Any]:
        """Return why the titles are in Up Next, not which ones."""
        return {
            "country": self._country,
            "up_next": dict(self._contexts),
            "not_started": self._not_started,
        }

    async def _sign_in(self) -> SiteConfig:
        """Load the page and prove that Apple accepts the token.

        Up Next can't tell: without a valid token it is just empty. The
        settings answer with a 401.
        """
        html = await self._request(f"{BASE_URL}/{self._country}", {}, {})
        config: SiteConfig = await self._run(parse_page, html)
        await self._api(config, SETTINGS)
        return config

    @staticmethod
    def _parse(titles: list[Any], *, with_progress: bool) -> list[WatchItem]:
        items: dict[str, WatchItem] = {}
        for title in titles:
            if item := parse_item(title, with_progress=with_progress):
                items.setdefault(item.id, item)
        return list(items.values())

    async def _shelf(self, config: SiteConfig, path: str) -> list[Any]:
        """Read all pages of a list."""
        titles: list[Any] = []
        seen: set[str] = set()
        params: dict[str, str] = {}
        for _ in range(MAX_PAGES):
            shelf = _dig(await self._api(config, path, params), "data", "shelf")
            if not isinstance(shelf, dict):
                raise ProviderError("Apple TV sent a list in an unknown form")
            # Apple leaves out "items" when the list is empty
            titles += shelf.get("items") or []
            next_token = str(shelf.get("nextToken") or "")
            if not next_token or next_token in seen:
                break
            seen.add(next_token)
            params = {"nextToken": next_token}
        return titles

    # Requests

    async def _api(
        self, config: SiteConfig, path: str, params: dict[str, str] | None = None
    ) -> Any:
        text = await self._request(
            f"{API_URL}/{path}",
            {**config.params, **(params or {})},
            {
                "Accept": "application/json",
                "Authorization": f"Bearer {config.developer_token}",
                TOKEN_COOKIE: self._token,
                "Origin": BASE_URL,
                "Referer": f"{BASE_URL}/",
            },
            # A redirect would take the token along to another address
            allow_redirects=False,
        )
        try:
            return json.loads(text)
        except ValueError:
            raise ProviderError("Apple TV sent no JSON") from None

    async def _request(
        self, url: str, params: dict[str, str], headers: dict[str, str], **kwargs: Any
    ) -> str:
        try:
            async with self._session.get(
                url,
                params=params,
                headers={"User-Agent": USER_AGENT, **headers},
                timeout=TIMEOUT,
                **kwargs,
            ) as response:
                if response.status == 401:
                    raise ProviderAuthError("Apple TV doesn't accept the session")
                if response.status >= 300:
                    raise AppleTvHttpError(response.status)
                return await response.text(errors="replace")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ProviderError(
                f"Apple TV could not be reached ({type(err).__name__})"
            ) from None
