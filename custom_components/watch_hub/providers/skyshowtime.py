"""Read Continue Watching and the watchlist from SkyShowtime.

SkyShowtime has no public API. This does what its website does: with the cookies
of a browser session it asks for a user token and reads the two personal lists
its app reads. The endpoints, the signing scheme and the built-in app key were
learned from the Kodi add-on plugin.video.skyott, see THIRD_PARTY_NOTICES.md;
none of its code is used here.

Signing in with e-mail and password isn't used, because SkyShowtime answers an
automated sign-in with a captcha. The requests still need an HMAC signature that
SkyShowtime's own apps carry; the key is the same for every install, not a secret
of the user's, but SkyShowtime may change it, and then this stops working. See
skyshowtime_signature.py.

The cookies come from the config entry. Never log them, or the token.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Self, override
from urllib.parse import urlencode, urlsplit

import aiohttp
from homeassistant.const import CONF_COUNTRY
from homeassistant.core import HomeAssistant

from ..const import CONF_COOKIES, CONF_PROFILE_ID
from .base import (
    ProviderError,
    WatchData,
    WatchItem,
    release_year,
)
from .skyshowtime_signature import sky_signature
from .web import (
    FORBIDDEN,
    UNAUTHORIZED,
    USER_AGENT,
    Profile,
    TokenProvider,
    check_status,
    cookie_header,
    dig,
    episode_label,
    number,
    parse_json,
    plain_session,
    read_cookies,
    send,
    time_fields,
    timestamp,
)

BASE_URL = "https://www.skyshowtime.com"
PERSONAS_URL = "https://web.clients.skyshowtime.com/bff/personas/v2"
TOKENS_URL = "https://ovp.skyshowtime.com/auth/throttled/tokens"
SECTIONS_URL = "https://web.clients.skyshowtime.com/bff/sections/v1/personalised"

# The language of a country, where its code isn't that of the country
LANGUAGES = {
    "AD": "ca",
    "AL": "sq",
    "BA": "bs",
    "CZ": "cs",
    "DK": "da",
    "ME": "sr",
    "NO": "nb",
    "RS": "sr",
    "SE": "sv",
    "SI": "sl",
    "XK": "sq",
}

# A cookie that only a signed-in session has, to catch an obviously wrong paste
SESSION_COOKIES = ("skyUMV", "idsessionstate")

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


def parse_cookies(text: str) -> dict[str, str]:
    """Read cookies from a Cookie header or a JSON export of a browser extension.

    Raises ValueError when the session cookie is missing.
    """
    cookies = read_cookies(text)
    if not any(cookies.get(name) for name in SESSION_COOKIES):
        raise ValueError("The SkyShowtime session cookie is missing")
    return cookies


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
        episode = episode_label(
            item.get("seasonNumber"), item.get("number"), item.get("episodeName")
        )

    progress = minutes_left = None
    if with_progress and (runtime := number(dig(item, "duration", "durationSeconds"))):
        position = min(number(item.get("streamPosition")), runtime)
        progress = round(100 * position / runtime)
        minutes_left = round((runtime - position) / 60)

    slug = str(item.get("slug") or "")
    return WatchItem(
        id=str(item_id),
        title=title,
        type=media,
        # The year of an episode isn't that of the series
        year=(
            release_year(item.get("year"))
            if item.get("type") != "ASSET/EPISODE"
            else None
        ),
        url=f"{BASE_URL}/watch/asset{slug}" if slug.startswith("/") else BASE_URL,
        image=_image(item.get("images"), "landscape", "scene169", "titleArt169"),
        poster=_image(item.get("images"), "titleArt34", "nonTitleArt34"),
        episode=episode,
        progress=progress,
        minutes_left=minutes_left,
        last_watched=timestamp(item.get("timestamp")) if with_progress else None,
    )


def rail_items(sections: Any, link_id: str | None) -> list[Any]:
    """Return the items of one rail, or of every rail when link_id is None."""
    items: list[Any] = []
    for rail in (dig(sections, "rails") or {}).values():
        if not isinstance(rail, dict):
            continue
        if link_id is None or rail.get("linkId") == link_id:
            items += rail.get("items") or []
    return items


class SkyShowtimeProvider(TokenProvider):
    """SkyShowtime, read with the session of one account and profile."""

    key = "skyshowtime"
    name = "SkyShowtime"
    tmdb_names: ClassVar = ("SkyShowtime",)

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cookies: dict[str, str],
        country: str,
        profile_id: str | None,
    ) -> None:
        """Initialize the provider. The country is the account's territory."""
        super().__init__(session)
        self._cookie = cookie_header(cookies)
        self._country = country.upper()
        self._profile_id = profile_id
        self._rails_seen: dict[str, Counter[str]] = {}

    @override
    @classmethod
    def create(cls, hass: HomeAssistant, data: Mapping[str, Any]) -> Self:
        """Create the provider with the data of a config entry."""
        return cls(
            plain_session(hass),
            data[CONF_COOKIES],
            data[CONF_COUNTRY],
            data.get(CONF_PROFILE_ID),
        )

    parse_credentials = staticmethod(parse_cookies)

    @override
    async def async_get_profiles(self) -> tuple[list[Profile], str]:
        """Return the profiles, with the one to use by default."""
        profiles = await self._personas()
        if not profiles:
            raise ProviderError("SkyShowtime returned no profiles")
        default = next((p for p in profiles if p.is_adult), profiles[0])
        return [Profile(p.id, p.name) for p in profiles], default.id

    @override
    def tv_url(self, item: WatchItem) -> str | None:
        """Return a link of the apps, as those of the website open the home screen.

        The format is that of Peacock, which has the same apps.
        """
        path, _, last = item.url.removeprefix(f"{BASE_URL}/").rpartition("/")
        if not path.startswith("watch/asset/") or not last:
            return None
        if item.type == "movie" or "/episodes/" in path:
            data = {"pvid": last, "type": "PROGRAMME", "action": "PLAY"}
        else:
            data = {"providerSeriesId": last, "type": "SERIES", "action": "PDP"}
        compact = json.dumps(data, separators=(",", ":"))
        return f"{BASE_URL}/deeplink?{urlencode({'deeplinkData': compact})}"

    def diagnostics(self) -> dict[str, Any]:
        """Return the item types of each list, never the titles."""
        return {
            "territory": self._country,
            "lists": {name: dict(types) for name, types in self._rails_seen.items()},
        }

    @override
    async def _fetch(self) -> WatchData:
        my_stuff = await self._section(WATCHLIST_SLUG, WATCHLIST_FILTERS)
        home = await self._section(CONTINUE_WATCHING_SLUG, CONTINUE_WATCHING_FILTERS)
        # One without rails can be an empty list, but not both
        if not any(isinstance(dig(page, "rails"), dict) for page in (my_stuff, home)):
            raise ProviderError("SkyShowtime sent the lists in an unknown form")
        watchlist = rail_items(my_stuff, WATCHLIST_RAIL)
        continue_watching = rail_items(home, None)
        self.time_fields = time_fields(continue_watching)
        self._rails_seen = {
            "watchlist": Counter(str(dig(i, "type")) for i in watchlist),
            "continue_watching": Counter(
                str(dig(i, "type")) for i in continue_watching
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

    # Requests

    async def _personas(self) -> list[_Persona]:
        text = await self._request(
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
            for item in dig(parse_json(self.name, text), "personas") or []
            if item.get("id")
        ]

    @override
    async def _sign_in(self) -> None:
        body = json.dumps(
            {
                "auth": {
                    "authScheme": "MESSO",
                    "authIssuer": "NOWTV",
                    "personaId": self._profile_id or "",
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
        text = await self._request(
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
        token = dig(parse_json(self.name, text), "userToken")
        if not isinstance(token, str) or not token:
            raise ProviderError("SkyShowtime gave no user token")
        self._token = token

    async def _section(self, slug: str, filters: tuple[str, ...]) -> Any:
        query = [
            ("partition_id", "no-partition"),
            ("template", "sections"),
            ("segment", "all_premium_users"),
            ("slug", slug),
            *(("filter", name) for name in filters),
        ]
        text = await self._request(
            "GET",
            f"{SECTIONS_URL}?{urlencode(query)}",
            headers={**self._ott(), "X-SkyOTT-UserToken": self._token},
            signed=True,
        )
        return parse_json(self.name, text)

    def _ott(self) -> dict[str, str]:
        language = LANGUAGES.get(self._country, self._country.lower())
        return {
            "X-SkyOTT-ActiveTerritory": self._country,
            "X-SkyOTT-Device": "COMPUTER",
            "X-SkyOTT-Language": f"{language}-{self._country}",
            "X-SkyOTT-Platform": "PC",
            "X-SkyOTT-Proposition": "SKYSHOWTIME",
            "X-SkyOTT-Provider": "SKYSHOWTIME",
            "X-SkyOTT-Territory": self._country,
        }

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        data: str | None = None,
        cookie: bool = False,
        signed: bool = False,
    ) -> str:
        send_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            **headers,
        }
        if cookie:
            send_headers["Cookie"] = self._cookie
        if signed:
            send_headers["x-sky-signature"] = sky_signature(
                method, urlsplit(url).path, send_headers, data or ""
            )
        answer = await send(
            self._session, self.name, method, url, headers=send_headers, data=data
        )
        check_status(self.name, answer, (UNAUTHORIZED, FORBIDDEN))
        return answer.text


@dataclass(slots=True)
class _Persona:
    """A profile as the personas endpoint returns it."""

    id: str
    name: str
    type: str

    @property
    def is_adult(self) -> bool:
        return self.type.casefold() == "adult"
