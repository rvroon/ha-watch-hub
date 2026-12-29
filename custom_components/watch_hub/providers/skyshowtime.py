"""Read Continue Watching and the watchlist from SkyShowtime.

SkyShowtime has no public API. This does what its website does: sign in with the
account's e-mail and password, ask for a user token, and read the two personal
lists its app reads. The endpoints, the signing scheme and the built-in app key
were learned from the Kodi add-on plugin.video.skyott, see THIRD_PARTY_NOTICES.md;
none of its code is used here.

The sign-in needs a key that is built into SkyShowtime's own apps. It is the
same for everyone, not a secret of the user's, but SkyShowtime may change it, and
then this reader stops working until the new key is found. See
skyshowtime_signature.py.

The password comes from the config entry. Never log it, the cookies or the token.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession

from .base import Provider, ProviderAuthError, ProviderError, WatchData, WatchItem
from .skyshowtime_signature import sky_signature

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://www.skyshowtime.com"
LOGIN_URL = "https://rango.id.skyshowtime.com/signin/service/international"
PERSONAS_URL = "https://web.clients.skyshowtime.com/bff/personas/v2"
TOKENS_URL = "https://ovp.skyshowtime.com/auth/throttled/tokens"
SECTIONS_URL = "https://web.clients.skyshowtime.com/bff/sections/v1/personalised"

TIMEOUT = aiohttp.ClientTimeout(total=30)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
)

# The watchlist is one rail of the "my stuff" page, marked with this id. Its
# other rails (because you watched, continue watching...) are left alone.
WATCHLIST_RAIL = "WATCHLIST"
WATCHLIST_SLUG = "/my-stuff"
WATCHLIST_FILTERS = ("byw", "pg", "wl", "cw")
CONTINUE_WATCHING_SLUG = "/home/continue-watching"
CONTINUE_WATCHING_FILTERS = ("cw",)

# What each catalog type becomes. Seasons and the like are left out.
MEDIA_TYPES = {
    "CATALOGUE/SERIES": "show",
    "ASSET/EPISODE": "show",
    "ASSET/PROGRAMME": "movie",
}


class SkyShowtimeHttpError(ProviderError):
    """SkyShowtime answered with an error status."""

    def __init__(self, status: int) -> None:
        """Initialize the error."""
        super().__init__(f"SkyShowtime answered with HTTP {status}")
        self.status = status


@dataclass(slots=True)
class Profile:
    """A SkyShowtime profile."""

    id: str
    name: str


def _dig(value: Any, *path: str) -> Any:
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _number(value: Any) -> int:
    return int(value) if isinstance(value, int | float) and value > 0 else 0


def _image(images: Any, *types: str) -> str | None:
    """Return the first image of one of the types, sized down."""
    by_type = {
        item.get("type"): item.get("url")
        for item in images or []
        if isinstance(item, dict)
    }
    for name in types:
        url = by_type.get(name)
        if isinstance(url, str) and url.startswith("https://"):
            # The image service sizes by a segment before the query
            if "?" in url and "skyshowtime.com" in url:
                return url.replace("?", "/400?", 1)
            return url
    return None


def parse_item(item: Any, *, with_progress: bool) -> WatchItem | None:
    """Turn a catalog entry into an item, None for seasons and the like."""
    if not isinstance(item, dict):
        return None
    media = MEDIA_TYPES.get(str(item.get("type")))
    item_id = item.get("id")
    if media is None or not item_id:
        return None

    title = str(item.get("title") or item_id)
    episode = None
    if item.get("type") == "ASSET/EPISODE":
        if series := item.get("seriesName"):
            title = str(series)
        season = _number(item.get("seasonNumber"))
        number = _number(item.get("number"))
        code = f"S{season}:E{number}" if season and number else ""
        name = str(item.get("episodeName") or "")
        episode = " ".join(part for part in (code, name) if part) or None

    progress = minutes_left = None
    if with_progress and (
        runtime := _number(_dig(item, "duration", "durationSeconds"))
    ):
        position = min(_number(item.get("streamPosition")), runtime)
        progress = round(100 * position / runtime)
        minutes_left = round((runtime - position) / 60)

    slug = str(item.get("slug") or "")
    return WatchItem(
        id=str(item_id),
        title=title,
        type=media,
        url=f"{BASE_URL}/watch/asset{slug}" if slug.startswith("/") else BASE_URL,
        image=_image(item.get("images"), "landscape", "scene169", "titleArt169"),
        poster=_image(item.get("images"), "titleArt34", "nonTitleArt34"),
        episode=episode,
        progress=progress,
        minutes_left=minutes_left,
    )


def rail_items(sections: Any, link_id: str | None) -> list[Any]:
    """Return the items of one rail, or of every rail when link_id is None."""
    rails = _dig(sections, "rails")
    values = rails.values() if isinstance(rails, dict) else []
    items: list[Any] = []
    for rail in values:
        if not isinstance(rail, dict):
            continue
        if link_id is None or rail.get("linkId") == link_id:
            items += rail.get("items") or []
    return items


def create_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Create a session that keeps SkyShowtime's cookies out of the shared one."""
    # The cookies are handled by hand, so the jar only has to stay empty
    return async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())


class SkyShowtimeProvider(Provider):
    """SkyShowtime, read with the sign-in of one account and profile."""

    key = "skyshowtime"
    name = "SkyShowtime"
    # A private website with a sign-in: keep the number of visits low
    update_interval = timedelta(minutes=30)

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        country: str,
        profile_id: str | None,
        run_in_executor: Callable[..., Awaitable[Any]],
    ) -> None:
        """Initialize the provider. The country is the account's territory."""
        self._session = session
        self._username = username
        self._password = password
        self._country = country.upper()
        self._profile_id = profile_id
        self._run = run_in_executor
        self._cookie = ""
        self._token = ""
        self._rails_seen: dict[str, Counter[str]] = {}

    async def async_check(self) -> None:
        """Raise an error when the account can't be read."""
        await self.async_get_profiles()

    async def async_get_profiles(self) -> tuple[list[Profile], str | None]:
        """Sign in and return the profiles, with the one to use by default."""
        await self._sign_in()
        profiles = await self._personas()
        if not profiles:
            raise ProviderError("SkyShowtime returned no profiles")
        default = next((p for p in profiles if p.type_is_adult), profiles[0])
        return [Profile(p.id, p.name) for p in profiles], default.id

    async def async_fetch(self) -> WatchData:
        """Read Continue Watching and the watchlist."""
        try:
            return await self._fetch()
        except ProviderAuthError:
            # The session or token may just have expired; sign in once more
            self._cookie = self._token = ""
            return await self._fetch()

    def diagnostics(self) -> dict[str, Any]:
        """Return the item types of each list, never the titles."""
        return {
            "territory": self._country,
            "lists": {name: dict(types) for name, types in self._rails_seen.items()},
        }

    async def _fetch(self) -> WatchData:
        await self._authenticate()
        watchlist = rail_items(
            await self._section(WATCHLIST_SLUG, WATCHLIST_FILTERS), WATCHLIST_RAIL
        )
        continue_watching = rail_items(
            await self._section(CONTINUE_WATCHING_SLUG, CONTINUE_WATCHING_FILTERS), None
        )
        self._rails_seen = {
            "watchlist": Counter(str(_dig(i, "type")) for i in watchlist),
            "continue_watching": Counter(
                str(_dig(i, "type")) for i in continue_watching
            ),
        }
        return WatchData(
            continue_watching=self._parse(continue_watching, with_progress=True),
            watchlist=self._parse(watchlist, with_progress=False),
        )

    @staticmethod
    def _parse(items: list[Any], *, with_progress: bool) -> list[WatchItem]:
        parsed: dict[str, WatchItem] = {}
        for item in items:
            if watch_item := parse_item(item, with_progress=with_progress):
                parsed.setdefault(watch_item.id, watch_item)
        return list(parsed.values())

    # Authentication

    async def _authenticate(self) -> None:
        if not self._cookie:
            await self._sign_in()
        if self._token:
            return
        profiles = await self._personas()
        ids = {profile.id for profile in profiles}
        if self._profile_id and self._profile_id not in ids:
            raise ProviderAuthError("The chosen SkyShowtime profile is gone")
        persona = self._profile_id or next(iter(ids), "")
        self._token = await self._user_token(persona)

    async def _sign_in(self) -> None:
        """Sign in with e-mail and password and keep the session cookies."""
        ott = self._ott()
        del ott["X-SkyOTT-Device"]
        del ott["X-SkyOTT-Platform"]
        body = urlencode(
            {
                "userIdentifier": self._username,
                "password": self._password,
                "rememberMe": "true",
                "isWeb": "true",
            }
        )
        try:
            text, _, cookies = await self._request(
                "POST",
                LOGIN_URL,
                headers={
                    **ott,
                    "Accept": "application/vnd.siren+json",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data=body,
            )
        except SkyShowtimeHttpError as err:
            if err.status in (400, 401, 403):
                raise ProviderAuthError("SkyShowtime rejected the sign-in") from None
            raise
        if _dig(self._json(text), "properties", "eventType") != "success":
            raise ProviderAuthError("Wrong e-mail or password")
        self._cookie = "; ".join(f"{name}={value}" for name, value in cookies.items())
        if not self._cookie:
            raise ProviderError("SkyShowtime started no session")

    async def _personas(self) -> list[_Persona]:
        text, _, _ = await self._request(
            "POST",
            PERSONAS_URL,
            headers={**self._ott(), "Content-Type": "application/json"},
            data="",
            cookie=True,
        )
        return [
            _Persona(
                id=str(item["id"]),
                name=str(item.get("displayName") or item["id"]),
                type=str(item.get("type") or ""),
            )
            for item in _dig(self._json(text), "personas") or []
            if item.get("id")
        ]

    async def _user_token(self, persona_id: str) -> str:
        body = json.dumps(
            {
                "auth": {
                    "authScheme": "MESSO",
                    "authIssuer": "NOWTV",
                    "personaId": persona_id,
                    "provider": "SKYSHOWTIME",
                    "providerTerritory": self._country,
                    "proposition": "SKYSHOWTIME",
                },
                "device": {
                    "type": "COMPUTER",
                    "platform": "PC",
                    "id": "home-assistant-watch-hub",
                    "drmDeviceId": "UNKNOWN",
                },
            }
        )
        # The token request carries no x-skyott headers, so none are signed
        text, _, _ = await self._request(
            "POST",
            TOKENS_URL,
            headers={
                "Accept": "application/vnd.tokens.v1+json",
                "Content-Type": "application/vnd.tokens.v1+json",
            },
            data=body,
            cookie=True,
            signed=True,
        )
        token = _dig(self._json(text), "userToken")
        if not isinstance(token, str) or not token:
            raise ProviderAuthError("SkyShowtime gave no user token")
        return token

    async def _section(self, slug: str, filters: tuple[str, ...]) -> Any:
        query = [
            ("partition_id", "no-partition"),
            ("template", "sections"),
            ("segment", "all_premium_users"),
            ("slug", slug),
            *(("filter", name) for name in filters),
        ]
        text, _, _ = await self._request(
            "GET",
            f"{SECTIONS_URL}?{urlencode(query)}",
            headers={**self._ott(), "X-SkyOTT-UserToken": self._token},
            signed=True,
        )
        return self._json(text)

    # Requests

    def _ott(self) -> dict[str, str]:
        return {
            "X-SkyOTT-ActiveTerritory": self._country,
            "X-SkyOTT-Device": "COMPUTER",
            "X-SkyOTT-Language": f"{self._country.lower()}-{self._country}",
            "X-SkyOTT-Platform": "PC",
            "X-SkyOTT-Proposition": "SKYSHOWTIME",
            "X-SkyOTT-Provider": "SKYSHOWTIME",
            "X-SkyOTT-Territory": self._country,
        }

    @staticmethod
    def _json(text: str) -> Any:
        try:
            return json.loads(text)
        except ValueError:
            raise ProviderError("SkyShowtime sent no JSON") from None

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        data: str | None = None,
        cookie: bool = False,
        signed: bool = False,
    ) -> tuple[str, int, dict[str, str]]:
        send = {"User-Agent": USER_AGENT, "Accept": "application/json", **headers}
        if cookie and self._cookie:
            send["Cookie"] = self._cookie
        if signed:
            send["x-sky-signature"] = sky_signature(
                method, urlsplit(url).path, send, data or ""
            )
        try:
            async with self._session.request(
                method, url, headers=send, data=data, timeout=TIMEOUT
            ) as response:
                if response.status == 401:
                    raise ProviderAuthError("SkyShowtime doesn't accept the sign-in")
                if response.status >= 400:
                    raise SkyShowtimeHttpError(response.status)
                text = await response.text(errors="replace")
                cookies = {name: m.value for name, m in response.cookies.items()}
                return text, response.status, cookies
        except (aiohttp.ClientError, TimeoutError) as err:
            # "from None": the message can hold an address with a token
            raise ProviderError(
                f"SkyShowtime could not be reached ({type(err).__name__})"
            ) from None


@dataclass(slots=True)
class _Persona:
    """A profile as the personas endpoint returns it."""

    id: str
    name: str
    type: str

    @property
    def type_is_adult(self) -> bool:
        return self.type.casefold() == "adult"
