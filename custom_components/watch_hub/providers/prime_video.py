"""Read Continue Watching and the watchlist from the Prime Video website.

Amazon has no public API for these. This does what www.primevideo.com does: load
the home page and the watchlist with the user's own session, read the data that
is embedded in them, and ask the website's API for the rest.

The session cookies come from the config entry. Never log them, or the page
contents and request parameters that hold tokens.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from http.cookies import CookieError, SimpleCookie
from typing import Any, ClassVar, override
from urllib.parse import urlencode, urlsplit

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from yarl import URL

from ..const import CONF_COOKIES
from .base import Provider, ProviderAuthError, ProviderError, WatchData, WatchItem

BASE_URL = "https://www.primevideo.com"
APP_URL = "https://app.primevideo.com"
HOME_URL = f"{BASE_URL}/storefront"
WATCHLIST_URL = f"{BASE_URL}/mystuff/watchlist"
ROWS_URL = f"{BASE_URL}/api/getLandingPage"
ITEMS_URL = f"{BASE_URL}/api/paginateCollection"
TIMEOUT = aiohttp.ClientTimeout(total=30)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
)

# The cookie that holds the sign-in, "at-main-av" for most accounts
_SIGN_IN_COOKIE_RE = re.compile(r"at-[\w-]+")

# The website's API refuses a request that lacks any of these
API_PARAMS = [
    ("variant", "desktopWindows"),
    ("actionScheme", "default"),
    ("payloadScheme", "default"),
    ("decorationScheme", "web-decoration-gti-v4"),
    ("featureScheme", "web-features-v6"),
    ("widgetScheme", "web-explore-v51"),
    ("dynamicFeatures", "integration"),
    ("dynamicFeatures", "HorizontalPagination"),
]

PAGE_SIZE = 100
MAX_ITEM_PAGES = 20
# Continue Watching is near the top. It is left out when it is empty, so don't
# go through the whole home page to find that out.
MAX_ROW_PAGES = 1

KINDS = {"Movie": "movie", "TV Show": "show"}

_PAGE_DATA_RE = re.compile(
    r'<script[^>]*id="dv-web-page-hydration-data"[^>]*>(.*?)</script>', re.DOTALL
)
_GLOBAL_DATA_RE = re.compile(
    r'<script[^>]*id="dv-web-global-store-data"[^>]*>(.*?)</script>', re.DOTALL
)
# Everything after the hash resizes the image or draws logos on it
_IMAGE_RE = re.compile(
    r"(https://[\w.-]+/images/S/pv-target-images/[0-9a-f]+)\._.*\.(jpg|png)"
)


@dataclass(slots=True)
class Profile:
    """A Prime Video profile."""

    id: str
    name: str
    active: bool = False
    locked: bool = False
    switch_path: str = field(default="", repr=False)
    switch_params: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(slots=True)
class Page:
    """What a page of the website holds."""

    body: dict[str, Any] = field(repr=False)
    profiles: list[Profile]

    @property
    def active_profile(self) -> str:
        """Return the id of the profile this page is for."""
        return next((p.id for p in self.profiles if p.active), "")


# --- Cookies -----------------------------------------------------------------


def _has_sign_in(cookies: dict[str, str]) -> bool:
    return any(
        value and _SIGN_IN_COOKIE_RE.fullmatch(name) for name, value in cookies.items()
    )


def parse_cookies(text: str) -> dict[str, str]:
    """Read cookies from a Cookie header or a JSON export of a browser extension.

    Raises ValueError when the cookie that holds the sign-in is missing.
    """
    text = text.strip()
    cookies: dict[str, str] = {}
    if text.startswith("["):
        try:
            cookies = {str(c["name"]): str(c["value"]) for c in json.loads(text)}
        except (KeyError, TypeError, ValueError):
            raise ValueError("Not a cookie export") from None
    else:
        if text.lower().startswith("cookie:"):
            text = text[7:]
        for part in text.replace("\n", ";").split(";"):
            name, separator, value = part.strip().partition("=")
            if separator:
                cookies[name.strip()] = value.strip()
    if not _has_sign_in(cookies):
        raise ValueError("The sign-in cookie is missing")
    return cookies


def create_session(
    hass: HomeAssistant, cookies: dict[str, str]
) -> aiohttp.ClientSession:
    """Create a session of its own, so the cookies stay out of the shared one."""
    jar = aiohttp.CookieJar(quote_cookie=False)
    for name, value in cookies.items():
        cookie: SimpleCookie = SimpleCookie()
        try:
            cookie[name] = value
        except CookieError:
            continue
        # The jar only sends them to primevideo.com and its subdomains, over https
        cookie[name]["domain"] = "primevideo.com"
        cookie[name]["path"] = "/"
        cookie[name]["secure"] = True
        jar.update_cookies(cookie, URL(BASE_URL))
    return async_create_clientsession(
        hass,
        cookie_jar=jar,
        # Amazon sends longer headers than aiohttp accepts by default
        max_line_size=32768,
        max_field_size=32768,
    )


# --- Parsing -----------------------------------------------------------------


def _dig(value: Any, *path: str) -> Any:
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _dicts(value: Any) -> list[dict[str, Any]]:
    """Return the objects of a list, whatever the value turns out to be."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return max(value, 0)


def _embedded(pattern: re.Pattern[str], html: str) -> Any:
    if not (match := pattern.search(html)):
        raise ProviderError("Prime Video returned a page without data")
    # "from None": the errors of the JSON parser carry the page, with its tokens
    try:
        return json.loads(match.group(1))
    except ValueError:
        raise ProviderError("The Prime Video page could not be read") from None


def _profiles(body: Any) -> list[Profile]:
    data = _dig(body, "sitewide", "sitewide-navigation-bar", "profiles")
    permissions = _dig(data, "permissions", "editAndEnterPermissions")
    active = _dig(data, "activeProfile")
    profiles = []
    for item in _dicts([active]) + _dicts(_dig(data, "otherProfiles")):
        if not (profile_id := item.get("id")):
            continue
        params = _dig(item, "switchLink", "query")
        enter = _dig(permissions, profile_id, "enterPermission", "action")
        profiles.append(
            Profile(
                id=str(profile_id),
                name=str(item.get("name") or profile_id),
                active=item is active,
                locked=enter not in (None, "ALLOWED"),
                switch_path=str(_dig(item, "switchLink", "partialURL") or ""),
                switch_params={
                    str(name): str(value)
                    for name, value in (
                        params.items() if isinstance(params, dict) else ()
                    )
                    if value is not None
                },
            )
        )
    return profiles


def parse_page(html: str) -> Page:
    """Read the data that is embedded in a page of the website."""
    if not _dig(_embedded(_GLOBAL_DATA_RE, html), "RequestContext", "customerID"):
        raise ProviderAuthError("Prime Video has signed this session out")
    body = _dig(_embedded(_PAGE_DATA_RE, html), "init", "preparations", "body")
    if not isinstance(body, dict):
        raise ProviderError("The Prime Video page has no content")
    return Page(body=body, profiles=_profiles(body))


def _image_url(item: dict[str, Any]) -> str | None:
    url = _dig(item, "images", "cover", "url")
    if not isinstance(url, str) or not url.startswith("https://"):
        return None
    if match := _IMAGE_RE.fullmatch(url):
        return f"{match[1]}._UR640,360_.{match[2]}"
    return url


def _detail_url(item: dict[str, Any]) -> str:
    """Return the address of a title, without the tracking parts."""
    path = urlsplit(str(_dig(item, "link", "url") or "")).path
    path = path.partition("/ref=")[0]
    return f"{BASE_URL}{path}" if re.match(r"/\w", path) else BASE_URL


def parse_item(item: dict[str, Any], *, with_progress: bool) -> WatchItem | None:
    """Turn a card into an item, None for live events, channels and the like."""
    kind = KINDS.get(str(item.get("entityType")))
    item_id = item.get("titleID") or item.get("gti")
    if not kind or not item_id:
        return None

    full_title = str(item.get("title") or "")
    title = str(item.get("displayTitle") or full_title or item_id)
    episode = progress = minutes_left = None
    if with_progress:
        # Prime Video tells the season ("Elle - Season 1") but not the episode
        if kind == "show" and full_title.startswith(f"{title} - "):
            episode = full_title.removeprefix(f"{title} - ").strip() or None
        # Without progress the next episode is up
        if percentage := min(_number(_dig(item, "progress", "percentage")), 100):
            progress = round(percentage)
            # The length isn't given, but follows from the position
            if position := _number(_dig(item, "playbackAction", "resumeTime")):
                runtime = position * 100 / percentage
                minutes_left = round((runtime - position) / 60)

    return WatchItem(
        id=str(item_id),
        title=title,
        type=kind,
        url=_detail_url(item),
        image=_image_url(item),
        episode=episode,
        progress=progress,
        minutes_left=minutes_left,
    )


def _find_continue_watching(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((row for row in rows if row.get("isContinueWatching") is True), None)


# --- Provider ----------------------------------------------------------------


class PrimeVideoProvider(Provider):
    """Prime Video, read with the session of one profile."""

    key = "prime_video"
    name = "Prime Video"
    tmdb_names: ClassVar = ("Amazon Prime Video", "Prime Video")
    # A private website: keep the number of visits low
    update_interval = timedelta(minutes=30)

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cookies: dict[str, str],
        profile_id: str | None,
        run_in_executor: Callable[..., Awaitable[Any]],
    ) -> None:
        """Initialize the provider. Without a profile it keeps the active one."""
        self._session = session
        self._cookies = dict(cookies)
        self._profile_id = profile_id
        self._run = run_in_executor
        self._rows_seen: list[dict[str, Any]] = []
        self._cards_seen: dict[str, dict[str, int]] = {}

    async def async_get_profiles(self) -> tuple[list[Profile], str]:
        """Return the profiles of the account and the id of the active one."""
        page = await self._load_page(HOME_URL)
        if not page.profiles:
            raise ProviderError("Prime Video returned no profiles")
        return page.profiles, page.active_profile

    @override
    def tv_url(self, item: WatchItem) -> str | None:
        """Return a link of the apps, as an Apple TV refuses those of the website."""
        if not item.id.startswith("amzn1.dv.gti."):
            return None
        return f"{APP_URL}/detail?{urlencode({'gti': item.id})}"

    async def async_fetch(self) -> WatchData:
        """Read Continue Watching and the watchlist."""
        home = await self._load_page(HOME_URL)
        if self._profile_id and home.active_profile != self._profile_id:
            home = await self._switch_profile(home)

        watching = await self._continue_watching(home)
        watchlist = await self._load_page(WATCHLIST_URL)
        rows = _dig(watchlist.body, "content", "baseOutput", "containers")
        if not isinstance(rows, list):
            raise ProviderError("The Prime Video watchlist could not be read")
        grid = next(iter(_dicts(rows)), None)
        return WatchData(
            continue_watching=(
                await self._row_items(watching, "home", with_progress=True)
                if watching
                else []
            ),
            watchlist=(
                await self._row_items(grid, "Watchlist", with_progress=False)
                if grid
                else []
            ),
        )

    def renewed_credentials(self) -> dict[str, Any] | None:
        """Return the cookies when Amazon has renewed them."""
        current = {
            name: morsel.value
            for name, morsel in self._session.cookie_jar.filter_cookies(
                URL(BASE_URL)
            ).items()
        }
        if current == self._cookies or not _has_sign_in(current):
            return None
        self._cookies = current
        return {CONF_COOKIES: dict(current)}

    def diagnostics(self) -> dict[str, Any]:
        """Return what the last update found, without naming titles."""
        return {"rows": self._rows_seen, "cards": self._cards_seen}

    # Requests

    async def _request(self, method: str, url: str, **kwargs: Any) -> tuple[str, URL]:
        headers = {"User-Agent": USER_AGENT, **kwargs.pop("headers", {})}
        try:
            async with self._session.request(
                method, url, headers=headers, timeout=TIMEOUT, **kwargs
            ) as response:
                if response.status == 401:
                    raise ProviderAuthError("Prime Video doesn't accept the session")
                if response.status >= 400:
                    raise ProviderError(
                        f"Prime Video answered with HTTP {response.status}"
                    )
                return await response.text(errors="replace"), response.url
        except (aiohttp.ClientError, TimeoutError) as err:
            # "from None": the message can hold an address with a token
            raise ProviderError(
                f"Prime Video could not be reached ({type(err).__name__})"
            ) from None

    async def _load_page(self, url: str) -> Page:
        html, final_url = await self._request(
            "GET",
            url,
            headers={"Accept": "text/html,application/xhtml+xml,application/xml"},
        )
        if "auth-redirect" in final_url.path or "/ap/signin" in final_url.path:
            raise ProviderAuthError("Prime Video asks to sign in")
        host = final_url.host or ""
        if host != "primevideo.com" and not host.endswith(".primevideo.com"):
            raise ProviderError(f"Prime Video sent this account to {host}")
        page: Page = await self._run(parse_page, html)
        return page

    async def _post(
        self, url: str, params: list[tuple[str, str]] | dict[str, str]
    ) -> str:
        text, _ = await self._request(
            "POST",
            url,
            data=params,
            headers={
                "Accept": "application/json",
                "Origin": BASE_URL,
                "Referer": HOME_URL,
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        return text

    async def _api(self, url: str, params: list[tuple[str, str]]) -> dict[str, Any]:
        text = await self._post(url, params)
        try:
            answer = json.loads(text)
        except ValueError:
            raise ProviderError("Prime Video sent no JSON") from None
        if not isinstance(answer, dict):
            raise ProviderError("Prime Video sent an unexpected answer")
        return answer

    async def _switch_profile(self, page: Page) -> Page:
        """Make the chosen profile the active one of this session."""
        profile = next((p for p in page.profiles if p.id == self._profile_id), None)
        if profile is None:
            raise ProviderError("The chosen Prime Video profile no longer exists")
        if profile.locked:
            raise ProviderError(
                "The chosen Prime Video profile is locked with a PIN and can't be read"
            )
        if not re.match(r"/\w", profile.switch_path):
            raise ProviderError("Prime Video gave no way to switch profile")
        await self._post(f"{BASE_URL}{profile.switch_path}", profile.switch_params)
        page = await self._load_page(HOME_URL)
        if page.active_profile != self._profile_id:
            raise ProviderError("Prime Video didn't switch to the chosen profile")
        return page

    # Rows

    async def _continue_watching(self, home: Page) -> dict[str, Any] | None:
        rows = _dicts(home.body.get("containers"))
        if not rows:
            raise ProviderError("The Prime Video home page has no rows")
        self._rows_seen = []
        self._see_rows(rows)
        pagination = home.body.get("pagination")
        for _ in range(MAX_ROW_PAGES):
            query = _dig(pagination, "queryParameters")
            if _find_continue_watching(rows) or not isinstance(query, dict):
                break
            answer = await self._api(ROWS_URL, _rows_params(query))
            rows = _dicts(answer.get("containers"))
            self._see_rows(rows)
            pagination = answer.get("pagination")
        return _find_continue_watching(rows)

    def _see_rows(self, rows: list[dict[str, Any]]) -> None:
        self._rows_seen += [
            {
                "type": row.get("containerType"),
                "titles": row.get("estimatedTotal"),
                "continue_watching": row.get("isContinueWatching"),
            }
            for row in rows
        ]

    async def _row_items(
        self, row: dict[str, Any], page_id: str, *, with_progress: bool
    ) -> list[WatchItem]:
        """Return the items of a row, with those the website loads on scrolling."""
        cards = _dicts(row.get("entities"))
        target = row.get("paginationTargetId")
        token = row.get("paginationServiceToken")
        start = row.get("paginationStartIndex")
        for _ in range(MAX_ITEM_PAGES):
            if not target or not token or start is None:
                break
            answer = await self._api(
                ITEMS_URL,
                [
                    ("pageType", "home"),
                    ("pageId", page_id),
                    ("collectionType", "Container"),
                    ("paginationTargetId", str(target)),
                    ("serviceToken", str(token)),
                    ("startIndex", str(start)),
                    ("pageSize", str(PAGE_SIZE)),
                    *API_PARAMS,
                ],
            )
            more = _dicts(answer.get("entities"))
            # Prime Video also answers like this when it refuses the token
            if not more and len(cards) < _number(row.get("estimatedTotal")):
                raise ProviderError("Prime Video returned only a part of a list")
            cards += more
            if not more or not answer.get("hasMoreItems"):
                break
            query = _dig(answer, "pagination", "queryParameters")
            target = _dig(query, "targetId")
            token = _dig(query, "serviceToken")
            start = _dig(query, "startIndex")

        self._cards_seen[page_id] = dict(
            Counter(str(card.get("entityType")) for card in cards)
        )
        items: dict[str, WatchItem] = {}
        for card in cards:
            if item := parse_item(card, with_progress=with_progress):
                items.setdefault(item.id, item)
        return list(items.values())


def _rows_params(query: dict[str, Any]) -> list[tuple[str, str]]:
    """Turn the parameters a page gives for its next rows into those of the API."""
    names = {"contentId": "pageId", "contentType": "pageType"}
    params = [
        (names.get(name, name), str(value))
        for name, values in query.items()
        for value in (values if isinstance(values, list) else [values])
        if value is not None
    ]
    given = {name for name, _ in params}
    return params + [(name, value) for name, value in API_PARAMS if name not in given]
