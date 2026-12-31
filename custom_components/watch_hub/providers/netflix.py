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
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Self, override

import aiohttp
from homeassistant.core import HomeAssistant
from yarl import URL

from ..const import CONF_COOKIES, CONF_PROFILE_ID
from .base import ProviderAuthError, ProviderError, WatchData, WatchItem
from .netflix_queries import QUERY_IDS, QUERY_VERSION, ROW_VARIABLES
from .web import (
    USER_AGENT,
    HttpError,
    Profile,
    WebProvider,
    check_status,
    cookie_session,
    dicts,
    dig,
    episode_label,
    number,
    parse_json,
    read_cookies,
    send,
    time_fields,
    timestamp,
    with_times,
)

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://www.netflix.com"
BROWSE_URL = f"{BASE_URL}/browse"
GRAPHQL_URL = "https://web.prod.cloud.netflix.com/graphql"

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


# What the page with the viewing activity uses
ACTIVITY_URL = f"{BASE_URL}/api/aui/pathEvaluator/web/%5E2.0.0"
ACTIVITY_ROUTING = json.dumps(
    {"path": "/nq/aui/endpoint/%5E1.0.0-web/pathEvaluator", "control_tag": "auinqweb"},
    separators=(",", ":"),
)
ACTIVITY_PAGE_SIZE = 50
MAX_ACTIVITY_PAGES = 4


class QueryRefusedError(ProviderError):
    """Netflix doesn't accept a query with this id or these variables."""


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
    cookies = read_cookies(text)
    if not all(cookies.get(name) for name in REQUIRED_COOKIES):
        raise ValueError("Sign-in cookies are missing")
    # Consent and tracking cookies have no use here
    return {
        name: value for name, value in cookies.items() if not name.startswith("Optanon")
    }


def create_session(
    hass: HomeAssistant, cookies: dict[str, str]
) -> aiohttp.ClientSession:
    """Create a session that holds the cookies."""
    return cookie_session(hass, cookies, "netflix.com")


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


def parse_browse_page(html: str) -> BrowsePage:
    """Read the session and the first rows from the browse page."""
    if not (match := _CONTEXT_RE.search(html)):
        raise ProviderError("Netflix returned a page without data")
    # "from None": the errors of the JSON parser carry the page, with its tokens
    try:
        context = json.loads(js_object_to_json(match.group(1)))
    except ValueError:
        raise ProviderError("The Netflix page could not be read") from None

    models = dig(context, "models") or {}
    user = dig(models, "userInfo", "data") or {}
    status = user.get("membershipStatus")
    if status == "ANONYMOUS":
        raise ProviderAuthError("Netflix has signed this session out")
    if status != "CURRENT_MEMBER":
        raise ProviderError(f"Netflix membership status is {status}")

    cache = dig(models, "graphql", "data") or {}
    if not cache and (match := _GRAPHQL_RE.search(html)):
        try:
            cache = dig(json.loads(decode_js_string(match.group(1))), "data") or {}
        except ValueError:
            raise ProviderError("The Netflix home page could not be read") from None

    api = dig(models, "services", "data", "memberapi") or {}
    member_api = None
    host = str(dig(api, "hostname") or "")
    # Requests to this address carry a token
    if dig(api, "path") and host.endswith(".netflix.com"):
        member_api = f"https://{host}{api['path'][0]}"

    api_headers = dig(models, "abContext", "data", "headers") or {}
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
    except ValueError, AttributeError:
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
    return number(_get(row.cache, row.connection, "totalCount")) or sum(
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


def _episode_label(cache: dict[str, Any], episode: Any) -> str | None:
    if not isinstance(episode, dict):
        return None
    season = _get(cache, episode, "parentSeason")
    return episode_label(
        _get(cache, season, "number"),
        _get(cache, episode, "number"),
        _get(cache, episode, "title"),
    )


def _image_url(value: Any) -> str | None:
    url = dig(value, "url")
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
        position = number(dig(playing, "bookmark", "position"))
        if runtime := number(playing.get("runtimeSec")):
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


class NetflixProvider(WebProvider):
    """Netflix, read with the session of one profile."""

    key = "netflix"
    name = "Netflix"
    tmdb_names: ClassVar = ("Netflix",)
    wikidata_properties: ClassVar = {"movie": "P1874", "show": "P1874"}

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cookies: dict[str, str],
        profile_id: str | None,
        run_in_executor: Callable[..., Awaitable[Any]],
    ) -> None:
        """Initialize the provider. Without a profile it keeps the active one."""
        super().__init__(session)
        self._cookies = dict(cookies)
        self._profile_id = profile_id
        self._run = run_in_executor
        self._page: BrowsePage | None = None
        self._scripts_read: set[str] = set()
        self._query_ids: dict[str, str] = {}
        self._rows_seen: list[dict[str, Any]] = []
        self._activity: dict[str, Any] = {}

    @override
    @classmethod
    def create(cls, hass: HomeAssistant, data: Mapping[str, Any]) -> Self:
        """Create the provider with the data of a config entry."""
        cookies = data[CONF_COOKIES]
        return cls(
            create_session(hass, cookies),
            cookies,
            data.get(CONF_PROFILE_ID),
            hass.async_add_executor_job,
        )

    parse_credentials = staticmethod(parse_cookies)

    @override
    async def async_get_profiles(self) -> tuple[list[Profile], str]:
        """Return the profiles of the account and the id of the active one."""
        page = await self._load_browse_page()
        data = await self._query(
            "useProfilesSummaryQuery", {"profileIconSize": "SQUARE_320"}
        )
        profiles = [
            Profile(id=str(item["guid"]), name=str(item.get("name") or item["guid"]))
            for item in dig(data, "account", "profiles") or []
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
        items = await self._row_items(watching, with_progress=True) if watching else []
        return WatchData(
            continue_watching=with_times(items, await self._watch_times(page, items)),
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
            "viewing_activity": self._activity,
            "query_ids_from_website": sorted(self._query_ids),
        }

    async def _watch_times(
        self, page: BrowsePage, items: list[WatchItem]
    ) -> dict[str, float]:
        """Read from the viewing activity when titles were last watched.

        The lists don't tell. They are fine without, so an error is no problem.
        """
        times: dict[str, float] = {}
        wanted = {item.id for item in items}
        self._activity = {"read": 0, "error": None}
        for number_ in range(MAX_ACTIVITY_PAGES):
            if wanted <= times.keys():
                break
            call = json.dumps(
                ["aui", "viewingActivity", number_, ACTIVITY_PAGE_SIZE],
                separators=(",", ":"),
            )
            try:
                text, _ = await self._request(
                    "POST",
                    ACTIVITY_URL,
                    params={
                        "method": "call",
                        "callPath": call,
                        "falcor_server": "0.1.0",
                    },
                    data={"param": json.dumps({"guid": page.profile_id})},
                    headers=self._api_headers(page)
                    | {"x-netflix.request.routing": ACTIVITY_ROUTING},
                )
                answer = parse_json(self.name, text)
            except ProviderError as err:
                _LOGGER.debug("The viewing activity could not be read: %s", err)
                self._activity["error"] = str(err)
                break
            viewed = dicts(
                dig(
                    answer,
                    "jsonGraph",
                    "aui",
                    "viewingActivity",
                    "value",
                    "viewedItems",
                )
            )
            if not viewed:
                break
            self._activity["read"] += len(viewed)
            for entry in viewed:
                if (watched := timestamp(entry.get("date"))) is None:
                    continue
                for video_id in (entry.get("series"), entry.get("movieID")):
                    if (key := str(video_id)) in wanted:
                        times[key] = max(watched, times.get(key, 0))
        self._activity["found"] = len(times)
        return times

    # Requests

    async def _request(self, method: str, url: str, **kwargs: Any) -> tuple[str, URL]:
        headers = {"User-Agent": USER_AGENT, **kwargs.pop("headers", {})}
        answer = await send(
            self._session, self.name, method, url, headers=headers, **kwargs
        )
        check_status(self.name, answer)
        return answer.text, answer.url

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
            except HttpError as err:
                if err.status not in (400, 404):
                    raise
                message = str(err)
                continue
            try:
                answer = json.loads(text)
            except ValueError:
                raise ProviderError(f"Netflix sent no JSON for {name}") from None
            if isinstance(data := dig(answer, "data"), dict):
                return data
            errors = dig(answer, "errors") or [{}]
            message = dig(errors[0], "message") or message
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
            if not str(dig(value, "id")).startswith("PS_"):
                continue
            info = _get(page.cache, _get(page.cache, value, "sections"), "pageInfo")
            if dig(info, "hasNextPage"):
                page_id, cursor = value["id"], dig(info, "endCursor")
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
            sections = dig(data, "page", "sections") or {}
            for section in _nodes({}, sections):
                row = _row({}, section)
                if row and (key := _section_key(row.id)) not in seen:
                    seen.add(key)
                    yield row
            next_cursor = (
                dig(sections, "pageInfo", "endCursor")
                if dig(sections, "pageInfo", "hasNextPage")
                else None
            )
            cursor = next_cursor if next_cursor != cursor else None

    async def _row_items(self, row: Row, *, with_progress: bool) -> list[WatchItem]:
        """Read a whole row, from its first title.

        The cards of the browse page have no poster, so they aren't used.
        """
        items: dict[str, WatchItem] = {}
        nodes: list[dict[str, Any]] = []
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
            connection = dig(data, "node", "entities") or {}
            before = len(items)
            for node in _nodes({}, connection):
                nodes.append(node)
                if item := parse_item(node, with_progress=with_progress):
                    items.setdefault(item.id, item)
            cursor = (
                dig(connection, "pageInfo", "endCursor")
                if dig(connection, "pageInfo", "hasNextPage")
                else None
            )
            if not cursor or len(items) == before:
                break
        if with_progress:
            self.time_fields = time_fields(nodes)
        if not items:
            raise ProviderError("Netflix returned no titles for a row that has them")
        return list(items.values())
