"""Read Continue Watching and the watchlist from Max (HBO Max).

Max has no public API. This does what its Android TV app does: it links as a
device (the user enters a code on hbomax.com, no password), then reads the two
personal lists from the "my stuff" page. Requests carry an HMAC signature; the
key is not baked into the app, Max hands it out at runtime. The endpoints, the
client id and the signing scheme were learned from the Kodi add-on slyguy.max, see
THIRD_PARTY_NOTICES.md; none of its code is used here.

The device token is long-lived. Store it like a password and keep it, and the
list contents' personal details, out of logs, sensors, diagnostics and the card.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any, ClassVar, Self, override
from urllib.parse import urlencode, urlsplit

import aiohttp
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.util.hass_dict import HassKey

from ..const import CONF_DEVICE_ID, CONF_PROFILE_ID, DOMAIN
from .base import (
    ProviderAuthError,
    ProviderError,
    WatchData,
    WatchItem,
    release_year,
)
from .max_signature import sign_request
from .web import (
    FORBIDDEN,
    UNAUTHORIZED,
    Answer,
    HttpError,
    Profile,
    WebProvider,
    check_status,
    dicts,
    dig,
    episode_label,
    number,
    parse_json,
    plain_session,
    send,
    time_fields,
    timestamp,
)

_LOGGER = logging.getLogger(__name__)

# What error messages call the service
SERVICE = "HBO Max"

# The region-agnostic entry point; it hands back the regional endpoints
BOOTSTRAP_URL = "https://default.any-any.prd.api.discomax.com"
TOKEN_PATH = "/token?realm=bolt"
BOOTSTRAP_PATH = "/session-context/headwaiter/v1/bootstrap"
DECISIONS_PATH = "/labs/api/v1/sessions/feature-flags/decisions"

CLIENT_ID = "b6746ddc-7bc7-471f-a16c-f6aaf0c34d26"
HMAC_PROJECT_ID = "d8665e86-8706-415d-8d84-d55ceddccfb5"
SITE_ID = "beam"
BRAND_ID = "beam"
REALM = "bolt"
APP_VERSION = "22.2.0.77"

PLAY_URL = "https://play.hbomax.com"
MY_STUFF_PATH = "/cms/routes/my-stuff"
WATCHLIST_RAIL = "my-stuff-page-rail-my-list"
CONTINUE_WATCHING_RAIL = "my-stuff-page-rail-continue-watching"
DECORATORS = "viewingHistory,isFavorite,contentAction,badges"
PAGE_SIZE = "50"
MAX_PAGES = 20
# The bootstrap answer carries very large headers (long cookies)
MAX_HEADER_SIZE = 65536

# The active profile is that of the account and not of the device. Entries take
# turns, or one could switch it while another is reading.
DATA_LOCK: HassKey[asyncio.Lock] = HassKey(f"{DOMAIN}_hbo_max_lock")

# Which image "kind" to use, best first
LANDSCAPE_KINDS = ("default-wide", "cover-artwork-horizontal", "default")
POSTER_KINDS = ("default", "cover-artwork", "cover-artwork-square", "poster-with-logo")


def _attrs(obj: Any) -> dict[str, Any]:
    attributes = dig(obj, "attributes")
    return attributes if isinstance(attributes, dict) else {}


class _Document:
    """A JSON:API answer, with its ``included`` objects indexed by id."""

    def __init__(self, raw: Any) -> None:
        if not isinstance(dig(raw, "data"), dict):
            raise ProviderError("HBO Max sent the lists in an unknown form")
        self.main = raw["data"]
        self._by_id = {o["id"]: o for o in dicts(raw.get("included")) if "id" in o}

    def related(self, obj: Any, key: str) -> Any:
        """Return the object(s) a relationship points at, resolved."""
        ref = dig(obj, "relationships", key, "data")
        if isinstance(ref, list):
            found = (self._by_id.get(r.get("id")) for r in dicts(ref))
            return [o for o in found if o is not None]
        return self._by_id.get(dig(ref, "id"))

    def rails(self) -> dict[str, dict[str, Any]]:
        """Return the rails of the page by name."""
        return {
            str(_attrs(obj).get("name")): obj
            for obj in self._by_id.values()
            if obj.get("type") == "collection"
        }


def _image(document: _Document, obj: Any, kinds: tuple[str, ...]) -> str | None:
    """Return the source of the first image of obj that matches a kind."""
    by_kind = {
        _attrs(image).get("kind"): _attrs(image).get("src")
        for image in document.related(obj, "images") or []
    }
    for kind in kinds:
        src = by_kind.get(kind)
        if isinstance(src, str) and src.startswith("https://"):
            return src
    return None


def _url(document: _Document, show: Any) -> str:
    routes = document.related(show, "routes") or []
    for route in routes:
        path = _attrs(route).get("url")
        if isinstance(path, str) and path.startswith("/"):
            return PLAY_URL + path
    return PLAY_URL


def parse_watchlist_item(document: _Document, item: Any) -> WatchItem | None:
    """Turn a my-list entry (a show or movie) into an item."""
    show = document.related(item, "show")
    attrs = _attrs(show)
    show_id = dig(show, "id")
    if not show_id or not attrs.get("name"):
        return None
    show_type = str(attrs.get("showType") or "")
    return WatchItem(
        id=str(show_id),
        title=str(attrs["name"]),
        type="movie" if "MOVIE" in show_type.upper() else "show",
        year=release_year(attrs.get("premiereDate")),
        url=_url(document, show),
        image=_image(document, show, LANDSCAPE_KINDS),
        poster=_image(document, show, POSTER_KINDS),
    )


def parse_continue_watching_item(document: _Document, item: Any) -> WatchItem | None:
    """Turn a continue-watching entry (a video) into an item, with progress."""
    video = document.related(item, "video")
    attrs = _attrs(video)
    video_id = dig(video, "id")
    if not video_id:
        return None
    show = document.related(video, "show")
    is_episode = str(attrs.get("materialType") or "").upper() == "EPISODE"

    title = str(_attrs(show).get("name") or attrs.get("name") or video_id)
    episode = None
    if is_episode:
        episode = episode_label(
            attrs.get("seasonNumber"), attrs.get("episodeNumber"), attrs.get("name")
        )

    progress = minutes_left = None
    edit = document.related(video, "edit")
    if isinstance(edit, list):
        edit = edit[0] if edit else None
    if runtime := number(_attrs(edit).get("duration")):
        position = min(number(dig(attrs, "viewingHistory", "position")), runtime)
        progress = round(100 * position / runtime)
        minutes_left = round((runtime - position) / 60000)

    return WatchItem(
        id=str(video_id),
        title=title,
        type="show" if is_episode else "movie",
        year=release_year(_attrs(show).get("premiereDate")),
        url=_url(document, show) if show else PLAY_URL,
        image=_image(document, video, LANDSCAPE_KINDS),
        poster=_image(document, show, POSTER_KINDS) if show else None,
        episode=episode,
        progress=progress,
        minutes_left=minutes_left,
        # Not there for an episode that is next
        last_watched=timestamp(dig(attrs, "viewingHistory", "lastReportedTimestamp")),
    )


class _Client:
    """The request machinery: endpoints, signing and the device-link calls."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        device_id: str,
    ) -> None:
        self._session = session
        self._device_id = device_id
        self._config: dict[str, Any] = {}
        self._hmac: dict[str, str] = {}

    @property
    def territory(self) -> str | None:
        """The account's home market, once the config is loaded."""
        return dig(self._config, "routing", "homeMarket")

    def _headers(self) -> dict[str, str]:
        return {
            "x-disco-client": f"ANDROIDTV:9:{SITE_ID}:{APP_VERSION}",
            "x-disco-params": f"realm={REALM},bid={BRAND_ID},features=ar",
            "x-device-info": (
                f"{SITE_ID}/{APP_VERSION} (NVIDIA/SHIELD Android TV; "
                f"android/9-mdarcy-userdebug; {self._device_id}/{CLIENT_ID})"
            ),
            "user-agent": (
                f"androidtv {SITE_ID}/{APP_VERSION} (android/9; en; "
                "SHIELD Android TV-NVIDIA; Build/1)"
            ),
        }

    async def _send(
        self,
        method: str,
        url: str,
        *,
        token: str | None = None,
        payload: Any = None,
        signed: bool = False,
    ) -> Answer:
        # payload None means send no body at all; the /token endpoint rejects one
        body = "" if payload is None else json.dumps(payload)
        headers = {**self._headers(), "accept": "application/json"}
        if payload is not None:
            headers["content-type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if signed and self._hmac:
            split = urlsplit(url)
            path = split.path + (f"?{split.query}" if split.query else "")
            headers["x-disco-client-id"] = sign_request(
                self._hmac["id"], self._hmac["key"], method, path, body
            )
        return await send(
            self._session,
            SERVICE,
            method,
            url,
            data=body.encode() if payload is not None else None,
            headers=headers,
        )

    async def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        answer = await self._send(method, url, **kwargs)
        if answer.status >= 400 and _is_invalid_token(answer.text):
            raise ProviderAuthError("HBO Max no longer accepts this device")
        check_status(SERVICE, answer, (UNAUTHORIZED, FORBIDDEN))
        return parse_json(SERVICE, answer.text) if answer.text.strip() else {}

    def _endpoint(self, path: str) -> str:
        try:
            matches = [
                (
                    row["path"],
                    self._config["apiGroups"][row["apiGroup"]]["baseUrl"].format(
                        **self._config["routing"]
                    ),
                )
                for row in self._config["endpoints"]
                if path.lower().startswith(row["path"].lower())
            ]
        except AttributeError, IndexError, KeyError, TypeError, ValueError:
            raise ProviderError("HBO Max sent unknown settings") from None
        if not matches:
            raise ProviderError(f"HBO Max has no endpoint for {path}")
        return max(matches, key=lambda match: len(match[0]))[1] + path

    async def guest_token(self) -> str:
        """Return an anonymous token, enough to start a device link."""
        data = await self._request("GET", BOOTSTRAP_URL + TOKEN_PATH)
        if not (token := dig(data, "data", "attributes", "token")):
            raise ProviderError("HBO Max gave no guest token")
        return str(token)

    async def ready(self, token: str) -> None:
        """Load the endpoint config and the signing key for this token."""
        self._config = await self._request(
            "POST", BOOTSTRAP_URL + BOOTSTRAP_PATH, token=token, payload={}
        )
        data = await self._request(
            "POST",
            BOOTSTRAP_URL + DECISIONS_PATH,
            token=token,
            payload={"projectId": HMAC_PROJECT_ID},
        )
        self._hmac = _extract_hmac(data)

    async def initiate(self, guest: str) -> dict[str, Any]:
        """Start a device link; returns the code and the page to enter it on."""
        data = await self._request(
            "POST",
            self._endpoint("/authentication/linkDevice/initiate"),
            token=guest,
            payload={},
            signed=True,
        )
        return _attrs(dig(data, "data"))

    async def login(self, guest: str) -> str | None:
        """Return the account token once the user linked the device, else None."""
        answer = await self._send(
            "POST",
            self._endpoint("/authentication/linkDevice/login"),
            token=guest,
            payload={},
            signed=True,
        )
        if answer.status == 200:
            data = parse_json(SERVICE, answer.text)
            return dig(data, "data", "attributes", "token")
        # Not linked yet, or linked but not yet confirmed; keep waiting
        if answer.status in (204, UNAUTHORIZED, FORBIDDEN):
            return None
        raise HttpError(SERVICE, answer.status)

    async def _get(
        self, path: str, token: str, params: list[tuple[str, str]] | None = None
    ) -> Any:
        url = self._endpoint(path)
        if params:
            url = f"{url}?{urlencode(params)}"
        return await self._request("GET", url, token=token, payload={}, signed=True)

    async def me(self, token: str) -> tuple[str, str | None]:
        """Return the account id and its active profile id."""
        row = dig(await self._get("/users/me", token), "data")
        if not (user_id := dig(row, "id")):
            raise ProviderError("HBO Max didn't tell whose account this is")
        return str(user_id), _attrs(row).get("selectedProfileId")

    async def profiles(self, token: str) -> list[Profile]:
        """Return the account's profiles."""
        rows = dig(await self._get("/users/me/profiles", token), "data")
        return [
            Profile(id=str(row["id"]), name=str(_attrs(row).get("profileName") or "?"))
            for row in dicts(rows if isinstance(rows, list) else [rows])
            if row.get("id")
        ]

    async def switch_profile(self, token: str, user_id: str, profile_id: str) -> None:
        """Set the account's active profile."""
        await self._request(
            "POST",
            self._endpoint("/users/me/profiles/switchProfile"),
            token=token,
            payload={
                "data": {
                    "attributes": {"selectedProfileId": profile_id},
                    "id": user_id,
                    "type": "user",
                }
            },
            signed=True,
        )

    async def page(self, path: str, token: str, page: int = 1) -> _Document:
        """Return a page of the app, or one page of the titles in a rail."""
        params = [
            ("include", "default"),
            ("decorators", DECORATORS),
            ("page[items.size]", PAGE_SIZE),
        ]
        if page > 1:
            params.append(("page[items.number]", str(page)))
        return _Document(await self._get(path, token, params))


def _is_invalid_token(text: str) -> bool:
    try:
        errors = dicts(dig(json.loads(text), "errors"))
    except ValueError:
        return False
    return bool(errors) and errors[0].get("code") == "invalid.token"


def _extract_hmac(data: Any) -> dict[str, str]:
    keys = dig(data, "hmacKeys", "config")
    found = (
        dig(keys, "androidtv")
        or dig(keys, "android")
        or dig(data, "config-hmac", "config")
    )
    if not (dig(found, "id") and dig(found, "key")):
        raise ProviderError("HBO Max did not hand out a signing key")
    return {"id": str(found["id"]), "key": str(found["key"])}


class MaxProvider(WebProvider):
    """Max (HBO Max), read with one linked device and a chosen profile."""

    key = "hbo_max"
    name = SERVICE
    tmdb_names: ClassVar = ("HBO Max", "Max")
    credentials = CONF_TOKEN

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str | None,
        device_id: str,
        profile_id: str | None,
        lock: asyncio.Lock | None = None,
    ) -> None:
        """Initialize the provider. The token is the linked-device token."""
        super().__init__(session)
        self._client = _Client(session, device_id)
        self._token = token
        self._profile_id = profile_id
        self._lock = lock or asyncio.Lock()
        self._seen: dict[str, Counter[str]] = {}
        self._rails: list[str] = []
        self._incomplete: list[str] = []

    @override
    @classmethod
    def create(cls, hass: HomeAssistant, data: Mapping[str, Any]) -> Self:
        """Create the provider with the data of a config entry."""
        return cls(
            plain_session(hass, MAX_HEADER_SIZE),
            data.get(CONF_TOKEN),
            data[CONF_DEVICE_ID],
            data.get(CONF_PROFILE_ID),
            hass.data.setdefault(DATA_LOCK, asyncio.Lock()),
        )

    # Device link, used while adding the service (no token yet)

    async def async_start_link(self) -> tuple[str, str, str]:
        """Begin a device link; returns the code, the page and a guest token."""
        guest = await self._client.guest_token()
        await self._client.ready(guest)
        attrs = await self._client.initiate(guest)
        code, url = attrs.get("linkingCode"), attrs.get("targetUrl")
        if not code or not url:
            raise ProviderError("HBO Max did not return a device-link code")
        return str(code), str(url), guest

    async def async_poll_link(self, guest: str) -> bool:
        """Check whether the user linked the device yet; store the token if so."""
        await self._client.ready(guest)
        token = await self._client.login(guest)
        if token:
            self._token = token
        return bool(token)

    @property
    def token(self) -> str | None:
        """The account token, once the device is linked."""
        return self._token

    # Reading the account

    @override
    async def async_get_profiles(self) -> tuple[list[Profile], str]:
        """Return the profiles, with the active one as the default."""
        assert self._token
        await self._client.ready(self._token)
        _, selected = await self._client.me(self._token)
        profiles = await self._client.profiles(self._token)
        if not profiles:
            raise ProviderError("HBO Max returned no profiles")
        default = next((p for p in profiles if p.id == selected), profiles[0])
        return profiles, default.id

    @override
    def tv_url(self, item: WatchItem) -> str | None:
        """Return the link of a title, which is the series for an episode."""
        return item.url if item.url != PLAY_URL else None

    async def async_fetch(self) -> WatchData:
        """Read Continue Watching and the watchlist of the chosen profile."""
        assert self._token
        async with self._lock:
            await self._client.ready(self._token)
            user_id, selected = await self._client.me(self._token)
            if self._profile_id and selected != self._profile_id:
                await self._client.switch_profile(
                    self._token, user_id, self._profile_id
                )
            page = await self._client.page(MY_STUFF_PATH, self._token)
            self._rails = sorted(page.rails())
            self._incomplete = []
            return WatchData(
                continue_watching=await self._rail(
                    page, CONTINUE_WATCHING_RAIL, parse_continue_watching_item
                ),
                watchlist=await self._rail(page, WATCHLIST_RAIL, parse_watchlist_item),
            )

    async def _rail(
        self,
        page: _Document,
        name: str,
        parse: Callable[[_Document, Any], WatchItem | None],
    ) -> list[WatchItem]:
        """Return the titles of a rail. HBO Max leaves out one without titles."""
        rail = page.rails().get(name)
        parsed: dict[str, WatchItem] = {}
        items = await self._rail_items(page, rail, name)
        if name == CONTINUE_WATCHING_RAIL:
            self.time_fields = time_fields(
                [
                    {
                        "item": _attrs(item),
                        "video": _attrs(document.related(item, "video")),
                    }
                    for document, item in items
                ]
            )
        for document, item in items:
            if watch_item := parse(document, item):
                parsed.setdefault(watch_item.id, watch_item)
        self._seen[name] = Counter(item.type for item in parsed.values())
        return list(parsed.values())

    async def _rail_items(
        self, page: _Document, rail: Any, name: str
    ) -> list[tuple[_Document, Any]]:
        """Return the titles in a rail, with those of its next pages."""
        assert self._token
        items = [(page, item) for item in page.related(rail, "items") or []]
        pages = min(number(dig(rail, "meta", "itemsTotalPages")), MAX_PAGES)
        for page_number in range(2, pages + 1):
            try:
                more = await self._client.page(
                    f"/cms/collections/{rail['id']}", self._token, page_number
                )
            except ProviderAuthError:
                raise
            except ProviderError as err:
                # The first titles are better than none
                _LOGGER.debug("Not all titles of %s could be read: %s", name, err)
                self._incomplete.append(name)
                break
            items += [(more, item) for item in more.related(more.main, "items") or []]
        return items

    def diagnostics(self) -> dict[str, Any]:
        """Return the item types of each list, never the titles."""
        return {
            "territory": self._client.territory,
            "rails": self._rails,
            "incomplete": self._incomplete,
            "lists": {name: dict(types) for name, types in self._seen.items()},
        }
