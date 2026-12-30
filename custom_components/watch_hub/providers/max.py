"""Read Continue Watching and the watchlist from Max (HBO Max).

Max has no public API. This does what its Android TV app does: it links as a
device (the user enters a code on hbomax.com, no password), then reads the two
personal lists from the "my stuff" page. Requests carry an HMAC signature; the
key is not baked into the app, Max hands it out at runtime. The endpoints, the
client id and the signing scheme were learned from the Kodi add-on
plugin.video.skyott's Max sibling, see THIRD_PARTY_NOTICES.md; none of its code
is used here.

The device token is long-lived. Store it like a password and keep it, and the
list contents' personal details, out of logs, sensors, diagnostics and the card.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, ClassVar, override
from urllib.parse import urlencode, urlsplit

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
from .max_signature import sign_request

_LOGGER = logging.getLogger(__name__)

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

TIMEOUT = aiohttp.ClientTimeout(total=30)
PLAY_URL = "https://play.hbomax.com"
MY_STUFF_ROUTE = "my-stuff"
WATCHLIST_RAIL = "my-stuff-page-rail-my-list"
CONTINUE_WATCHING_RAIL = "my-stuff-page-rail-continue-watching"
DECORATORS = "viewingHistory,isFavorite,contentAction,badges"
PAGE_SIZE = "50"

# Which image "kind" to use, best first
LANDSCAPE_KINDS = ("default-wide", "cover-artwork-horizontal", "default")
POSTER_KINDS = ("default", "cover-artwork", "cover-artwork-square", "poster-with-logo")


class MaxHttpError(ProviderError):
    """Max answered with an error status."""

    def __init__(self, status: int) -> None:
        """Initialize the error."""
        super().__init__(f"Max answered with HTTP {status}")
        self.status = status


@dataclass(slots=True)
class Profile:
    """A Max profile."""

    id: str
    name: str


def _attrs(obj: Any) -> dict[str, Any]:
    return obj.get("attributes", {}) if isinstance(obj, dict) else {}


def _number(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and value > 0 else 0


class _Document:
    """A JSON:API answer, with its ``included`` objects indexed by id."""

    def __init__(self, raw: Any) -> None:
        self._by_id = {
            o["id"]: o
            for o in (raw.get("included") or [])
            if isinstance(o, dict) and "id" in o
        }

    def related(self, obj: Any, key: str) -> Any:
        """Return the object(s) a relationship points at, resolved."""
        ref = (
            (obj.get("relationships", {}) if isinstance(obj, dict) else {})
            .get(key, {})
            .get("data")
        )
        if isinstance(ref, list):
            return [self._by_id[r["id"]] for r in ref if r.get("id") in self._by_id]
        if isinstance(ref, dict) and ref.get("id") in self._by_id:
            return self._by_id[ref["id"]]
        return None

    def rail(self, name: str) -> Any:
        """Return the rail collection with this name."""
        for obj in self._by_id.values():
            if obj.get("type") == "collection" and _attrs(obj).get("name") == name:
                return obj
        return None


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
    show_id = show.get("id") if isinstance(show, dict) else None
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
    video_id = video.get("id") if isinstance(video, dict) else None
    if not video_id:
        return None
    show = document.related(video, "show")
    is_episode = str(attrs.get("materialType") or "").upper() == "EPISODE"

    title = str(_attrs(show).get("name") or attrs.get("name") or video_id)
    episode = None
    if is_episode:
        season = _number(attrs.get("seasonNumber"))
        number = _number(attrs.get("episodeNumber"))
        code = f"S{season}:E{number}" if season and number else ""
        name = str(attrs.get("name") or "")
        episode = " ".join(part for part in (code, name) if part) or None

    progress = minutes_left = None
    edit = document.related(video, "edit")
    if isinstance(edit, list):
        edit = edit[0] if edit else None
    runtime = _number(_attrs(edit).get("duration"))
    position = _number((attrs.get("viewingHistory") or {}).get("position"))
    if runtime and position:
        position = min(position, runtime)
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
    )


def create_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Create a session for Max, kept apart from the shared one.

    Max's bootstrap answer carries very large response headers (long cookies),
    so the header-size limit is raised well above aiohttp's 8 KiB default.
    """
    return async_create_clientsession(
        hass,
        cookie_jar=aiohttp.DummyCookieJar(),
        max_line_size=65536,
        max_field_size=65536,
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
        return (self._config.get("routing") or {}).get("homeMarket")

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

    async def _request(
        self,
        method: str,
        url: str,
        *,
        token: str | None = None,
        payload: Any = None,
        signed: bool = False,
        allow_error: bool = False,
    ) -> tuple[int, Any]:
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
        try:
            async with self._session.request(
                method,
                url,
                data=body.encode() if payload is not None else None,
                headers=headers,
                timeout=TIMEOUT,
            ) as response:
                text = await response.text(errors="replace")
                status = response.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise ProviderError(
                f"Max could not be reached ({type(err).__name__})"
            ) from None
        data = json.loads(text) if text.strip() else {}
        if status >= 400 and not allow_error:
            if status in (401, 403) or _is_invalid_token(data):
                raise ProviderAuthError("Max no longer accepts this device")
            raise MaxHttpError(status)
        return status, data

    def _endpoint(self, path: str) -> str:
        groups = self._config["apiGroups"]
        routing = self._config["routing"]
        matches: list[tuple[str, str]] = []
        for row in self._config["endpoints"]:
            base = groups[row["apiGroup"]]["baseUrl"].format(**routing)
            if path.lower() == row["path"].lower():
                return base + path
            if path.startswith(row["path"]):
                matches.append((row["path"], base))
        if not matches:
            raise ProviderError(f"Max has no endpoint for {path}")
        matches.sort(key=lambda m: len(m[0]), reverse=True)
        return matches[0][1] + path

    async def guest_token(self) -> str:
        """Return an anonymous token, enough to start a device link."""
        _, data = await self._request("GET", BOOTSTRAP_URL + TOKEN_PATH)
        return data["data"]["attributes"]["token"]

    async def ready(self, token: str) -> None:
        """Load the endpoint config and the signing key for this token."""
        _, self._config = await self._request(
            "POST", BOOTSTRAP_URL + BOOTSTRAP_PATH, token=token, payload={}
        )
        _, data = await self._request(
            "POST",
            BOOTSTRAP_URL + DECISIONS_PATH,
            token=token,
            payload={"projectId": HMAC_PROJECT_ID},
        )
        self._hmac = _extract_hmac(data)

    async def initiate(self, guest: str) -> dict[str, Any]:
        """Start a device link; returns the code and the page to enter it on."""
        _, data = await self._request(
            "POST",
            self._endpoint("/authentication/linkDevice/initiate"),
            token=guest,
            payload={},
            signed=True,
        )
        return data.get("data", {}).get("attributes", {})

    async def login(self, guest: str) -> str | None:
        """Return the account token once the user linked the device, else None."""
        status, data = await self._request(
            "POST",
            self._endpoint("/authentication/linkDevice/login"),
            token=guest,
            payload={},
            signed=True,
            allow_error=True,
        )
        if status == 200:
            return data.get("data", {}).get("attributes", {}).get("token")
        if status == 204:  # linked but not yet confirmed; keep waiting
            return None
        if status in (401, 403):  # not linked yet
            return None
        raise MaxHttpError(status)

    async def _get(self, path: str, token: str, params: list | None = None) -> Any:
        url = self._endpoint(path)
        if params:
            url = f"{url}?{urlencode(params)}"
        _, data = await self._request("GET", url, token=token, payload={}, signed=True)
        return data

    async def me(self, token: str) -> tuple[str, str | None]:
        """Return the account id and its active profile id."""
        data = await self._get("/users/me", token)
        row = data["data"]
        return row["id"], _attrs(row).get("selectedProfileId")

    async def profiles(self, token: str) -> list[Profile]:
        """Return the account's profiles."""
        data = await self._get("/users/me/profiles", token)
        rows = data["data"]
        rows = rows if isinstance(rows, list) else [rows]
        return [
            Profile(id=str(row["id"]), name=str(_attrs(row).get("profileName") or "?"))
            for row in rows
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

    async def my_stuff(self, token: str) -> Any:
        """Return the raw 'my stuff' route, which holds both lists."""
        return await self._get(
            f"/cms/routes/{MY_STUFF_ROUTE}",
            token,
            params=[
                ("include", "default"),
                ("decorators", DECORATORS),
                ("page[items.size]", PAGE_SIZE),
            ],
        )


def _is_invalid_token(data: Any) -> bool:
    errors = data.get("errors") if isinstance(data, dict) else None
    return bool(errors) and errors[0].get("code") == "invalid.token"


def _extract_hmac(data: Any) -> dict[str, str]:
    keys = (data.get("hmacKeys", {}) or {}).get("config") or {}
    found = keys.get("androidtv") or keys.get("android")
    if not found:
        found = (data.get("config-hmac", {}) or {}).get("config") or {}
    if not (found.get("id") and found.get("key")):
        raise ProviderError("Max did not hand out a signing key")
    return {"id": found["id"], "key": found["key"]}


class MaxProvider(Provider):
    """Max (HBO Max), read with one linked device and a chosen profile."""

    key = "hbo_max"
    name = "HBO Max"
    tmdb_names: ClassVar = ("HBO Max", "Max")
    # A private app: keep the number of visits low
    update_interval = timedelta(minutes=30)

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str | None,
        device_id: str,
        profile_id: str | None,
        run_in_executor: Callable[..., Awaitable[Any]],
    ) -> None:
        """Initialize the provider. The token is the linked-device token."""
        self._client = _Client(session, device_id)
        self._token = token
        self._profile_id = profile_id
        self._run = run_in_executor
        self._seen: dict[str, Counter[str]] = {}

    # Device link, used while adding the service (no token yet)

    async def async_start_link(self) -> tuple[str, str, str]:
        """Begin a device link; returns the code, the page and a guest token."""
        guest = await self._client.guest_token()
        await self._client.ready(guest)
        attrs = await self._client.initiate(guest)
        code, url = attrs.get("linkingCode"), attrs.get("targetUrl")
        if not code or not url:
            raise ProviderError("Max did not return a device-link code")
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

    async def async_check(self) -> None:
        """Raise an error when the account can't be read."""
        await self.async_get_profiles()

    async def async_get_profiles(self) -> tuple[list[Profile], str | None]:
        """Return the profiles, with the active one as the default."""
        assert self._token
        await self._client.ready(self._token)
        _, selected = await self._client.me(self._token)
        profiles = await self._client.profiles(self._token)
        if not profiles:
            raise ProviderError("Max returned no profiles")
        default = next((p for p in profiles if p.id == selected), profiles[0])
        return profiles, default.id

    @override
    def tv_url(self, item: WatchItem) -> str | None:
        """Return the link of a title, which is the series for an episode."""
        return item.url if item.url != PLAY_URL else None

    async def async_fetch(self) -> WatchData:
        """Read Continue Watching and the watchlist of the chosen profile."""
        assert self._token
        await self._client.ready(self._token)
        user_id, selected = await self._client.me(self._token)
        if self._profile_id and selected != self._profile_id:
            await self._client.switch_profile(self._token, user_id, self._profile_id)
        document = _Document(await self._client.my_stuff(self._token))

        watchlist = self._rail(document, WATCHLIST_RAIL, parse_watchlist_item)
        continue_watching = self._rail(
            document, CONTINUE_WATCHING_RAIL, parse_continue_watching_item
        )
        return WatchData(
            continue_watching=continue_watching,
            watchlist=watchlist,
        )

    def _rail(
        self,
        document: _Document,
        name: str,
        parse: Callable[[_Document, Any], WatchItem | None],
    ) -> list[WatchItem]:
        rail = document.rail(name)
        items = document.related(rail, "items") or [] if rail else []
        parsed: dict[str, WatchItem] = {}
        types: Counter[str] = Counter()
        for item in items:
            watch_item = parse(document, item)
            if watch_item and watch_item.id not in parsed:
                parsed[watch_item.id] = watch_item
                types[watch_item.type] += 1
        self._seen[name] = types
        return list(parsed.values())

    def diagnostics(self) -> dict[str, Any]:
        """Return the item types of each list, never the titles."""
        return {
            "territory": self._client.territory,
            "lists": {name: dict(types) for name, types in self._seen.items()},
        }
