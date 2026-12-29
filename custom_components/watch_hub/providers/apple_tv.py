"""Read Continue Watching and the watchlist from the Apple TV website.

Apple has no public API for these. This does what tv.apple.com does: load the
page for the website's own token and request parameters, then ask its API for
the lists with the user's "media-user-token".

That token comes from the config entry. Never log it.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import quote, unquote

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .base import Provider, ProviderAuthError, ProviderError, WatchData, WatchItem

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://tv.apple.com"
API_URL = f"{BASE_URL}/api/uts/v3"
TIMEOUT = aiohttp.ClientTimeout(total=30)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
)

TOKEN_COOKIE = "media-user-token"
WATCHLISTS = "watchlists"
CONTINUE_WATCHING = "shelves/continue-watching"
WATCHLIST_COLLECTION = "shelves/uts.col.Watchlist"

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


def _walk(value: Any) -> Iterator[dict[str, Any]]:
    """Yield every object in an answer, the outer ones first."""
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for child in value:
            yield from _walk(child)


def find_shelf(answer: Any) -> dict[str, Any] | None:
    """Find the list of titles in an answer."""
    shelf = _dig(answer, "data", "shelf")
    if isinstance(shelf, dict):
        return shelf  # Apple leaves out "items" when the list is empty
    return next(
        (
            node
            for node in _walk(answer)
            if isinstance(items := node.get("items"), list)
            and any(_dig(item, "type") in KINDS for item in items)
        ),
        None,
    )


def find_watchlist_ids(answer: Any) -> list[str]:
    """Find the ids of the watchlists of the account.

    How Apple nests them isn't documented, so this accepts any list or mapping
    of objects with an id whose name has "watchlist" in it.
    """
    ids: dict[str, None] = {}
    for node in _walk(answer):
        for name, value in node.items():
            if "watchlist" not in name.lower():
                continue
            if isinstance(value, dict) and "id" not in value:
                value = list(value.values())
            for entry in value if isinstance(value, list) else [value]:
                if isinstance(watchlist_id := _dig(entry, "id"), str) and watchlist_id:
                    ids[watchlist_id] = None
    return list(ids)


def describe(value: Any, depth: int = 0) -> Any:
    """Describe the structure of an answer without any of its values."""
    if isinstance(value, dict):
        if depth >= 6:
            return "object"
        return {
            # Some mappings have ids as names
            name if re.fullmatch(r"[A-Za-z]{1,40}", name) else "*": describe(
                child, depth + 1
            )
            for name, child in value.items()
        }
    if isinstance(value, list):
        return [describe(value[0], depth + 1)] if value else []
    return type(value).__name__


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
    for name in ("shelfItemImage", "shelfImageBackground"):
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
        total = _number(_dig(event, "mediaLengthInSeconds") or playable.get("duration"))
        if total and not _dig(event, "isDone"):
            position = min(_number(_dig(event, "playCursorInSeconds")), total)
            progress = round(100 * position / total)
            minutes_left = round((total - position) / 60)

    url = str(item.get("url") or "").partition("?")[0]
    if not url.startswith(f"{BASE_URL}/"):
        url = f"{BASE_URL}/{kind.lower()}/{quote(str(item_id), safe='')}"
    image, poster = _images(item)
    return WatchItem(
        id=str(item_id),
        title=str(title or item_id),
        type=KINDS[kind],
        url=url,
        image=image,
        poster=poster,
        episode=episode,
        progress=progress,
        minutes_left=minutes_left,
    )


# --- Provider ----------------------------------------------------------------


def create_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Create a session that keeps Apple's cookies out of the shared one."""
    return async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())


class AppleTvProvider(Provider):
    """Apple TV, read with the session of one account."""

    key = "apple_tv"
    name = "Apple TV"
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
        self._watchlist_warned = False
        self._details: dict[str, Any] = {}

    async def async_check(self) -> None:
        """Raise an error when the lists can't be read with this token."""
        await self._sign_in()

    async def async_fetch(self) -> WatchData:
        """Read Continue Watching and the watchlist."""
        self._details = {}
        config, watchlists = await self._sign_in()
        watching = await self._shelf_items(
            config, CONTINUE_WATCHING, with_progress=True
        )
        if watching is None:
            raise ProviderError("Apple TV sent Continue Watching in an unknown form")
        return WatchData(
            continue_watching=watching,
            watchlist=await self._watchlist(config, watchlists),
        )

    def diagnostics(self) -> dict[str, Any]:
        """Return how the last answers were built up, without their content."""
        return {"country": self._country, **self._details}

    async def _sign_in(self) -> tuple[SiteConfig, Any]:
        """Load the page and prove that Apple accepts the token.

        Continue Watching can't tell: without a valid token it is just empty.
        The watchlists answer with a 401.
        """
        html = await self._request(f"{BASE_URL}/{self._country}", {}, {})
        config: SiteConfig = await self._run(parse_page, html)
        return config, await self._api(config, WATCHLISTS)

    async def _watchlist(self, config: SiteConfig, watchlists: Any) -> list[WatchItem]:
        """Read the titles of every watchlist."""
        ids = find_watchlist_ids(watchlists)
        self._details["watchlists"] = len(ids)
        paths = [f"watchlist/{quote(name, safe='')}/shelf" for name in ids]
        items: dict[str, WatchItem] = {}
        found = False
        for path in paths:
            if (titles := await self._try_shelf(config, path)) is not None:
                found = True
                items.update({item.id: item for item in titles})
        if not found:
            titles = await self._try_shelf(config, WATCHLIST_COLLECTION)
            if titles is None and (shelf := find_shelf(watchlists)):
                titles = self._parse(shelf, with_progress=False)
            if titles is not None:
                found = True
                items = {item.id: item for item in titles}
        if not found:
            # Continue Watching still works, so don't fail as a whole
            self._details["watchlists_structure"] = describe(watchlists)
            if not self._watchlist_warned:
                self._watchlist_warned = True
                _LOGGER.warning(
                    "The Apple TV watchlist could not be read, so it stays empty. "
                    "The diagnostics of the Apple TV entry show what Apple sent"
                )
        self._details["watchlist_found"] = found
        return list(items.values())

    async def _try_shelf(self, config: SiteConfig, path: str) -> list[WatchItem] | None:
        """Read a list, None when Apple doesn't have it in this place."""
        try:
            return await self._shelf_items(config, path, with_progress=False)
        except AppleTvHttpError as err:
            if err.status not in (400, 404):
                raise
            return None

    @staticmethod
    def _parse(shelf: dict[str, Any], *, with_progress: bool) -> list[WatchItem]:
        items = shelf.get("items")
        parsed = (
            parse_item(item, with_progress=with_progress)
            for item in (items if isinstance(items, list) else [])
        )
        return [item for item in parsed if item]

    async def _shelf_items(
        self, config: SiteConfig, path: str, *, with_progress: bool
    ) -> list[WatchItem] | None:
        """Read a whole list, None when the answer doesn't hold one."""
        items: dict[str, WatchItem] = {}
        seen: set[str] = set()
        params: dict[str, str] = {}
        for _ in range(MAX_PAGES):
            shelf = find_shelf(await self._api(config, path, params))
            if shelf is None:
                return list(items.values()) if seen else None
            for item in self._parse(shelf, with_progress=with_progress):
                items.setdefault(item.id, item)
            next_token = shelf.get("nextToken")
            if not next_token or str(next_token) in seen:
                break
            seen.add(str(next_token))
            params = {"nextToken": str(next_token)}
        return list(items.values())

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
