"""Read Continue Watching and My List from the Netflix website.

Netflix has no public API. This does what the website does: load the browse
page with the user's own session and ask the website's GraphQL gateway for the
rest of the two rows. How that works was learned from the Kodi add-on
plugin.video.netflix, see THIRD_PARTY_NOTICES.md.

The session cookies come from the config entry. Never log them, or the
addresses and page contents that hold tokens.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from http.cookies import CookieError, SimpleCookie
from typing import Any, ClassVar

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from yarl import URL

from ..const import CONF_COOKIES
from .base import Provider, ProviderAuthError, ProviderError, WatchData, WatchItem
from .netflix_queries import QUERY_IDS, QUERY_VERSION, ROW_VARIABLES

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://www.netflix.com"
BROWSE_URL = f"{BASE_URL}/browse"
GRAPHQL_URL = "https://web.prod.cloud.netflix.com/graphql"
TIMEOUT = aiohttp.ClientTimeout(total=30)

# Netflix serves an outdated page, without the data, to browsers it doesn't know.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
)

REQUIRED_COOKIES = ("NetflixId", "SecureNetflixId")

PAGE_SIZES = (48, 18)  # Big pages first, then the size the website uses
MAX_ROW_PAGES = 20
MAX_SECTION_PAGES = 12

CONTINUE_WATCHING = "PinotContinueWatchingEntityTreatment"
CAROUSEL = "PinotCarouselSection"

# The row has no language-independent marker, so known names go first. For other
# languages _is_my_list_by_content looks at the titles in the row.
MY_LIST_LABELS = {
    "my list",
    "mijn lijst",
    "meine liste",
    "ma liste",
    "mi lista",
    "minha lista",
    "a minha lista",
    "la mia lista",
    "min lista",
    "min liste",
    "moja lista",
    "내가 찜한 리스트",
}

_CONTEXT_RE = re.compile(
    r"netflix\.reactContext\s*=\s*(\{.*?\})\s*;\s*</script>", re.DOTALL
)
_GRAPHQL_RE = re.compile(
    r"netflix\.reactContext\.models\.graphql\s*=\s*JSON\.parse\('(.*?)'\);", re.DOTALL
)
_JS_ESCAPE_RE = re.compile(r"\\(u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|\r\n|.)", re.DOTALL)
_SCRIPT_RE = re.compile(
    r"https:(?://|\\x2F\\x2F)assets\.nflxext\.com(?:/|\\x2F)[\w./\\-]*?"
    r"akiraClient\.[0-9a-f]{8,}\.js"
)
_QUERY_ID_RE = re.compile(
    r'__meta__:\{q:"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"\},kind:"Document",'
    r'definitions:\[\{kind:"OperationDefinition",operation:"(?:query|mutation)",'
    r'name:\{kind:"Name",value:"(\w+)"\}'
)
_SECTION_TOKEN_RE = re.compile(rb"eyJ[A-Za-z0-9+/_-]+=*")

_SIMPLE_ESCAPES = {
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "0": "\0",
    "\n": "",
    "\r": "",
    "\r\n": "",
}


class NetflixHttpError(ProviderError):
    """Netflix answered with an error status."""

    def __init__(self, status: int) -> None:
        """Initialize the error."""
        super().__init__(f"Netflix answered with HTTP {status}")
        self.status = status


class QueryRefusedError(ProviderError):
    """Netflix doesn't accept a query with this id or these variables."""


@dataclass(slots=True)
class Profile:
    """A Netflix profile."""

    id: str
    name: str


@dataclass(slots=True)
class BrowsePage:
    """What the browse page tells about the session."""

    profile_id: str
    auth_url: str = field(repr=False)
    member_api: str | None
    headers: dict[str, str] = field(repr=False)
    cache: dict[str, Any] = field(repr=False)
    script_urls: list[str]


@dataclass(slots=True)
class Row:
    """A row of the home page."""

    id: str
    label: str
    connection: dict[str, Any] = field(repr=False)
    cache: dict[str, Any] = field(repr=False)


# --- Cookies -----------------------------------------------------------------


def parse_cookies(text: str) -> dict[str, str]:
    """Read cookies from a Cookie header or a JSON export of a browser extension.

    Raises ValueError when the two cookies that hold the sign-in are missing.
    """
    text = text.strip()
    cookies: dict[str, str] = {}
    if text.startswith("["):
        try:
            cookies = {str(c["name"]): str(c["value"]) for c in json.loads(text)}
        except (KeyError, TypeError) as err:
            raise ValueError("Not a cookie export") from err
    else:
        if text.lower().startswith("cookie:"):
            text = text[7:]
        for part in text.replace("\n", ";").split(";"):
            name, separator, value = part.strip().partition("=")
            if separator:
                cookies[name.strip()] = value.strip()
    if not all(cookies.get(name) for name in REQUIRED_COOKIES):
        raise ValueError("Sign-in cookies are missing")
    # Consent and tracking cookies have no use here
    return {
        name: value for name, value in cookies.items() if not name.startswith("Optanon")
    }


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
        # The jar only sends them to netflix.com and its subdomains, over https
        cookie[name]["domain"] = "netflix.com"
        cookie[name]["path"] = "/"
        cookie[name]["secure"] = True
        jar.update_cookies(cookie, URL(BASE_URL))
    return async_create_clientsession(
        hass,
        cookie_jar=jar,
        # Netflix sends longer headers than aiohttp accepts by default
        max_line_size=32768,
        max_field_size=32768,
    )


# --- Page parsing ------------------------------------------------------------


def js_object_to_json(text: str) -> str:
    """Turn the escapes that JavaScript allows and JSON doesn't into JSON."""

    def replace(match: re.Match[str]) -> str:
        escape = match.group(1)
        if escape[0] == "x" and len(escape) == 3:
            return f"\\u00{escape[1:]}"
        if (escape[0] == "u" and len(escape) == 5) or escape in '"\\/bfnrt':
            return match.group(0)
        if escape in ("v", "0"):
            return "\\u000b" if escape == "v" else "\\u0000"
        return _SIMPLE_ESCAPES.get(escape, escape)

    return _JS_ESCAPE_RE.sub(replace, text)


def decode_js_string(text: str) -> str:
    """Decode the content of a JavaScript string literal."""

    def replace(match: re.Match[str]) -> str:
        escape = match.group(1)
        if escape[0] in "ux" and len(escape) > 1:
            return chr(int(escape[1:], 16))
        return _SIMPLE_ESCAPES.get(escape, escape)

    decoded = _JS_ESCAPE_RE.sub(replace, text)
    # Characters like emoji come as two escapes, join them
    return decoded.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def _dig(value: Any, *path: str) -> Any:
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def parse_browse_page(html: str) -> BrowsePage:
    """Read the session and the first rows from the browse page."""
    if not (match := _CONTEXT_RE.search(html)):
        raise ProviderError("Netflix returned a page without data")
    # "from None": the errors of the JSON parser carry the page, with its tokens
    try:
        context = json.loads(js_object_to_json(match.group(1)))
    except ValueError:
        raise ProviderError("The Netflix page could not be read") from None

    models = _dig(context, "models") or {}
    user = _dig(models, "userInfo", "data") or {}
    status = user.get("membershipStatus")
    if status == "ANONYMOUS":
        raise ProviderAuthError("Netflix has signed this session out")
    if status != "CURRENT_MEMBER":
        raise ProviderError(f"Netflix membership status is {status}")

    cache = _dig(models, "graphql", "data") or {}
    if not cache and (match := _GRAPHQL_RE.search(html)):
        try:
            cache = _dig(json.loads(decode_js_string(match.group(1))), "data") or {}
        except ValueError:
            raise ProviderError("The Netflix home page could not be read") from None

    api = _dig(models, "services", "data", "memberapi") or {}
    member_api = None
    host = str(_dig(api, "hostname") or "")
    # Requests to this address carry a token
    if _dig(api, "path") and host.endswith(".netflix.com"):
        member_api = f"https://{host}{api['path'][0]}"

    api_headers = _dig(models, "abContext", "data", "headers") or {}
    return BrowsePage(
        profile_id=str(user.get("userGuid") or user.get("guid") or ""),
        auth_url=str(user.get("authURL") or ""),
        member_api=member_api,
        headers={
            str(name): str(value)
            for name, value in api_headers.items()
            if str(name).lower().startswith("x-netflix.") and value not in (None, "")
        },
        cache=cache,
        script_urls=sorted(
            {url.replace("\\x2F", "/") for url in _SCRIPT_RE.findall(html)}
        ),
    )


def parse_query_ids(script: str) -> dict[str, str]:
    """Read the ids of the queries from a script of the website."""
    found: dict[str, set[str]] = {}
    for query_id, name in _QUERY_ID_RE.findall(script):
        found.setdefault(name, set()).add(query_id)
    return {
        name: next(iter(found[name]))
        for name in QUERY_IDS
        if len(found.get(name, ())) == 1
    }


# --- GraphQL data ------------------------------------------------------------
# The page holds a normalized cache, where nodes point to each other with __ref
# and field names can carry arguments. Answers of the gateway are plain JSON.
# These helpers read both.


def _get(cache: dict[str, Any], node: Any, name: str) -> Any:
    """Read a field of a node and follow the reference it may hold."""
    if not isinstance(node, dict):
        return None
    value = node.get(name)
    if value is None:
        prefix = f"{name}("
        value = next((v for k, v in node.items() if k.startswith(prefix)), None)
    if isinstance(value, dict) and "__ref" in value:
        return cache.get(value["__ref"])
    return value


def _nodes(cache: dict[str, Any], connection: Any) -> Iterator[dict[str, Any]]:
    edges = _get(cache, connection, "edges") or []
    for edge in edges.values() if isinstance(edges, dict) else edges:
        if isinstance(edge, dict) and "__ref" in edge:
            edge = cache.get(edge["__ref"])
        if isinstance(node := _get(cache, edge, "node"), dict):
            yield node


def _section_key(section_id: str) -> str:
    """Return the part of a section id that the page and the gateway share."""

    def decode(token: bytes) -> bytes:
        token += b"=" * (-len(token) % 4)
        return base64.b64decode(token.replace(b"-", b"+").replace(b"_", b"/"))

    try:
        raw = decode(section_id.encode())
        tokens = [raw] if raw.startswith(b"{") else []
        tokens += [decode(m) for m in _SECTION_TOKEN_RE.findall(raw)]
        for token in tokens:
            if key := json.loads(token).get("sectionId"):
                return str(key)
    except (ValueError, AttributeError):
        pass
    return section_id


def _row(cache: dict[str, Any], section: Any, key: str = "") -> Row | None:
    if not isinstance(section, dict) or section.get("__typename") != CAROUSEL:
        return None
    connection = _get(cache, section, "entities")
    if not isinstance(connection, dict):
        return None
    return Row(
        id=str(section.get("_id") or section.get("id") or key),
        label=str(section.get("displayString") or "").strip(),
        connection=connection,
        cache=cache,
    )


def _is_continue_watching(row: Row) -> bool:
    return any(
        node.get("__typename") == CONTINUE_WATCHING
        for node in _nodes(row.cache, row.connection)
    )


def _is_my_list_by_content(row: Row) -> bool:
    """Tell if every title of the row is on My List."""
    entities = [
        _get(row.cache, node, "unifiedEntity")
        for node in _nodes(row.cache, row.connection)
    ]
    return bool(entities) and all(
        _get(row.cache, entity, "isInPlaylist") is True for entity in entities
    )


def _total(row: Row) -> int:
    return _number(_get(row.cache, row.connection, "totalCount")) or sum(
        1 for _ in _nodes(row.cache, row.connection)
    )


def _find_my_list(rows: list[Row]) -> Row | None:
    for row in rows:
        if row.label.casefold() in MY_LIST_LABELS:
            return row
    candidates = [
        row
        for row in rows
        if not _is_continue_watching(row) and _is_my_list_by_content(row)
    ]
    return max(candidates, key=_total, default=None)


def _number(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and value > 0 else 0


def _episode_label(cache: dict[str, Any], episode: Any) -> str | None:
    if not isinstance(episode, dict):
        return None
    season = _get(cache, episode, "parentSeason")
    season_number = _number(_get(cache, season, "number"))
    number = _number(_get(cache, episode, "number"))
    code = f"S{season_number}:E{number}" if season_number and number else ""
    title = _get(cache, episode, "title")
    return " ".join(str(part) for part in (code, title) if part) or None


def _image_url(value: Any) -> str | None:
    url = _dig(value, "url")
    return url if isinstance(url, str) and url.startswith("https://") else None


def parse_item(node: dict[str, Any], *, with_progress: bool) -> WatchItem | None:
    """Turn a card from the gateway into an item, None for games and the like."""
    entity = node.get("unifiedEntity") or {}
    kind = entity.get("__typename")
    video_id = entity.get("videoId")
    if kind not in ("Movie", "Show", "Episode") or not video_id:
        return None

    artwork = node.get("contextualArtwork")
    episode = entity.get("currentEpisode")
    progress = minutes_left = None
    if with_progress:
        playing = episode or entity
        position = _number(_dig(playing, "bookmark", "position"))
        if runtime := _number(playing.get("runtimeSec")):
            position = min(position, runtime)
            progress = round(100 * position / runtime)
            minutes_left = round((runtime - position) / 60)

    return WatchItem(
        id=str(video_id),
        title=str(node.get("displayString") or entity.get("title") or video_id),
        type="movie" if kind == "Movie" else "show",
        # The year Netflix sends for a series is that of its newest season
        catalog_id=str(video_id) if kind != "Episode" else None,
        url=f"{BASE_URL}/title/{video_id}",
        image=_image_url(_get({}, artwork, "artwork")),
        # Asked for as a portrait, see ROW_VARIABLES
        poster=_image_url(_get({}, artwork, "artworkHighRes")),
        episode=_episode_label({}, episode) if with_progress else None,
        progress=progress,
        minutes_left=minutes_left,
    )


# --- Provider ----------------------------------------------------------------


class NetflixProvider(Provider):
    """Netflix, read with the session of one profile."""

    key = "netflix"
    name = "Netflix"
    tmdb_names: ClassVar = ("Netflix",)
    wikidata_properties: ClassVar = {"movie": "P1874", "show": "P1874"}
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
        self._page: BrowsePage | None = None
        self._scripts_read: set[str] = set()
        self._query_ids: dict[str, str] = {}
        self._rows_seen: list[dict[str, Any]] = []

    async def async_get_profiles(self) -> tuple[list[Profile], str]:
        """Return the profiles of the account and the id of the active one."""
        page = await self._load_browse_page()
        data = await self._query(
            "useProfilesSummaryQuery", {"profileIconSize": "SQUARE_320"}
        )
        profiles = [
            Profile(id=str(item["guid"]), name=str(item.get("name") or item["guid"]))
            for item in _dig(data, "account", "profiles") or []
            if item.get("guid")
        ]
        if not profiles:
            raise ProviderError("Netflix returned no profiles")
        return profiles, page.profile_id

    async def async_fetch(self) -> WatchData:
        """Read Continue Watching and My List."""
        page = await self._load_browse_page()
        rows = self._page_rows(page)
        # Without rows the page asks who is watching
        if self._profile_id and (page.profile_id != self._profile_id or not rows):
            page = await self._switch_profile(page)
            rows = self._page_rows(page)
        if not rows:
            raise ProviderError("The Netflix home page has no rows")

        async for row in self._more_rows(page):
            rows.append(row)
        self._rows_seen = [
            {
                "label": row.label,
                "titles": _total(row),
                "cards": sorted(
                    {
                        str(node.get("__typename"))
                        for node in _nodes(row.cache, row.connection)
                    }
                ),
                "all_on_my_list": _is_my_list_by_content(row),
            }
            for row in rows
        ]

        # Netflix leaves out a row that is empty, so no row means no titles
        watching = next((row for row in rows if _is_continue_watching(row)), None)
        my_list = _find_my_list(rows)
        return WatchData(
            continue_watching=(
                await self._row_items(watching, with_progress=True) if watching else []
            ),
            watchlist=(
                await self._row_items(my_list, with_progress=False) if my_list else []
            ),
        )

    def renewed_credentials(self) -> dict[str, Any] | None:
        """Return the cookies when Netflix has renewed them."""
        current = {
            name: morsel.value
            for name, morsel in self._session.cookie_jar.filter_cookies(
                URL(BASE_URL)
            ).items()
            if not name.startswith("Optanon")
        }
        if current == self._cookies or not all(
            current.get(name) for name in REQUIRED_COOKIES
        ):
            return None
        self._cookies = current
        return {CONF_COOKIES: dict(current)}

    def diagnostics(self) -> dict[str, Any]:
        """Return what the last update found on the home page."""
        return {
            "rows": self._rows_seen,
            "query_ids_from_website": sorted(self._query_ids),
        }

    # Requests

    async def _request(self, method: str, url: str, **kwargs: Any) -> tuple[str, URL]:
        headers = {"User-Agent": USER_AGENT, **kwargs.pop("headers", {})}
        try:
            async with self._session.request(
                method, url, headers=headers, timeout=TIMEOUT, **kwargs
            ) as response:
                if response.status == 401:
                    raise ProviderAuthError("Netflix doesn't accept the session")
                if response.status >= 400:
                    raise NetflixHttpError(response.status)
                return await response.text(errors="replace"), response.url
        except (aiohttp.ClientError, TimeoutError) as err:
            # "from None": the message can hold an address with a token
            raise ProviderError(
                f"Netflix could not be reached ({type(err).__name__})"
            ) from None

    async def _load_browse_page(self) -> BrowsePage:
        html, url = await self._request(
            "GET",
            BROWSE_URL,
            headers={"Accept": "text/html,application/xhtml+xml,application/xml"},
        )
        if url.path.rstrip("/").endswith("/login"):
            raise ProviderAuthError("Netflix asks to sign in")
        page: BrowsePage = await self._run(parse_browse_page, html)
        self._page = page
        await self._read_query_ids(page)
        return page

    async def _read_query_ids(self, page: BrowsePage) -> None:
        for url in page.script_urls:
            if url in self._scripts_read:
                continue
            try:
                script, _ = await self._request("GET", url)
            except ProviderError as err:
                _LOGGER.debug("Using the built-in query ids: %s", err)
                continue
            self._scripts_read.add(url)
            self._query_ids.update(await self._run(parse_query_ids, script))

    async def _switch_profile(self, page: BrowsePage) -> BrowsePage:
        """Make the chosen profile the active one of this session."""
        switched = False
        if page.member_api:
            try:
                await self._request(
                    "GET",
                    f"{page.member_api}/profiles/switch",
                    params={
                        "switchProfileGuid": self._profile_id,
                        "_": str(int(time.time() * 1000)),
                        "authURL": page.auth_url,
                    },
                    headers=self._api_headers(page),
                )
                switched = True
            except ProviderError as err:
                _LOGGER.debug("Trying the older way to switch profile: %s", err)
        if not switched:
            await self._request(
                "GET", f"{BASE_URL}/SwitchProfile", params={"tkn": self._profile_id}
            )
        page = await self._load_browse_page()
        if page.profile_id != self._profile_id:
            raise ProviderError(
                "Netflix didn't switch to the chosen profile. A profile that is "
                "locked with a PIN can't be read"
            )
        return page

    @staticmethod
    def _api_headers(page: BrowsePage) -> dict[str, str]:
        return {
            **page.headers,
            "Accept": "*/*",
            "Origin": BASE_URL,
            "Referer": BROWSE_URL,
            "x-netflix.nq.stack": "prod",
            "x-netflix.request.client.user.guid": page.profile_id,
        }

    async def _query(self, name: str, variables: dict[str, Any]) -> dict[str, Any]:
        """Run a query with the id of the website, then with the built-in one."""
        if self._page is None:
            raise ProviderError("The Netflix page has not been loaded")
        message = "no data"
        for query_id in dict.fromkeys(
            (self._query_ids.get(name, QUERY_IDS[name]), QUERY_IDS[name])
        ):
            try:
                text, _ = await self._request(
                    "POST",
                    GRAPHQL_URL,
                    json={
                        "operationName": name,
                        "variables": variables,
                        "extensions": {
                            "persistedQuery": {"id": query_id, "version": QUERY_VERSION}
                        },
                    },
                    headers=self._api_headers(self._page),
                )
            except NetflixHttpError as err:
                if err.status not in (400, 404):
                    raise
                message = str(err)
                continue
            try:
                answer = json.loads(text)
            except ValueError:
                raise ProviderError(f"Netflix sent no JSON for {name}") from None
            if isinstance(data := _dig(answer, "data"), dict):
                return data
            errors = _dig(answer, "errors") or [{}]
            message = _dig(errors[0], "message") or message
        raise QueryRefusedError(f"Netflix refused {name}: {message}")

    # Rows

    @staticmethod
    def _page_rows(page: BrowsePage) -> list[Row]:
        rows = (_row(page.cache, value, key) for key, value in page.cache.items())
        return [
            row
            for row in rows
            if row and next(_nodes(row.cache, row.connection), None) is not None
        ]

    async def _more_rows(self, page: BrowsePage) -> AsyncIterator[Row]:
        """Load the rows the website loads when scrolling."""
        page_id = cursor = None
        for value in page.cache.values():
            if not str(_dig(value, "id")).startswith("PS_"):
                continue
            info = _get(page.cache, _get(page.cache, value, "sections"), "pageInfo")
            if _dig(info, "hasNextPage"):
                page_id, cursor = value["id"], _dig(info, "endCursor")
                break

        seen = {_section_key(row.id) for row in self._page_rows(page)}
        for _ in range(MAX_SECTION_PAGES):
            if not page_id or not cursor:
                return
            data = await self._query(
                "FetchMoreSections",
                {
                    **ROW_VARIABLES,
                    "pageId": page_id,
                    "sectionsAfterCursor": cursor,
                    "sectionCount": 8,
                    "carouselPageSize": 13,
                    "enableTheming": False,
                },
            )
            sections = _dig(data, "page", "sections") or {}
            for section in _nodes({}, sections):
                row = _row({}, section)
                if row and (key := _section_key(row.id)) not in seen:
                    seen.add(key)
                    yield row
            next_cursor = (
                _dig(sections, "pageInfo", "endCursor")
                if _dig(sections, "pageInfo", "hasNextPage")
                else None
            )
            cursor = next_cursor if next_cursor != cursor else None

    async def _row_items(self, row: Row, *, with_progress: bool) -> list[WatchItem]:
        """Read a whole row, from its first title.

        The cards of the browse page have no poster, so they aren't used.
        """
        items: dict[str, WatchItem] = {}
        cursor: str | None = None
        size, smaller_size = PAGE_SIZES
        for _ in range(MAX_ROW_PAGES):
            try:
                data = await self._query(
                    "CarouselPage",
                    {
                        **ROW_VARIABLES,
                        "rowId": row.id,
                        "carouselAfterCursor": cursor,
                        "carouselPageSize": size,
                        "carouselVersion": "1",
                    },
                )
            except QueryRefusedError:
                if size == smaller_size:
                    raise
                size = smaller_size
                continue
            connection = _dig(data, "node", "entities") or {}
            before = len(items)
            for node in _nodes({}, connection):
                if item := parse_item(node, with_progress=with_progress):
                    items.setdefault(item.id, item)
            cursor = (
                _dig(connection, "pageInfo", "endCursor")
                if _dig(connection, "pageInfo", "hasNextPage")
                else None
            )
            if not cursor or len(items) == before:
                break
        if not items:
            raise ProviderError("Netflix returned no titles for a row that has them")
        return list(items.values())
