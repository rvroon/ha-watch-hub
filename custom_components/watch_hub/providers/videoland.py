"""Read Continue Watching and the watchlist from Videoland.

Videoland has no public API. This does what its website does: with the cookies of
a browser session it asks Videoland's account service for a signature of the user,
trades that for a token of one profile, and reads the home page and "Mijn
kijklijst" as the layout API returns them. All of it was learned from the website.

The cookies come from the config entry. Never log them, the signature or the token.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, ClassVar, Self, override
from urllib.parse import urlencode, urlsplit

import aiohttp
from homeassistant.core import HomeAssistant

from ..const import CONF_COOKIES, CONF_DEVICE_ID, CONF_PROFILE_ID
from .base import ProviderAuthError, ProviderError, WatchData, WatchItem
from .web import (
    FORBIDDEN,
    UNAUTHORIZED,
    USER_AGENT,
    Profile,
    TokenProvider,
    check_status,
    cookie_header,
    dicts,
    dig,
    parse_json,
    plain_session,
    read_cookies,
    send,
    time_fields,
)

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://v2.videoland.com"
ACCOUNT_URL = "https://gigya-merge.videoland.com/accounts.getAccountInfo"
TOKEN_URL = "https://front-auth.videoland.bedrock.tech/v2/platforms/m6group_web/getJwt"
USERS_URL = "https://users.videoland.bedrock.tech/v2/platforms/m6group_web/users"
LAYOUT_URL = (
    "https://layout.videoland.bedrock.tech/front/v1/rtlnl/m6group_web/main/token-web-31"
)
IMAGE_URL = "https://images-fio.videoland.bedrock.tech/v2/images"

# Public values of the website, the same for every visitor
CUSTOMER = "rtlnl"
ACCOUNT_KEY = "4_hRanGnYDFjdiZQfh-ghhhg"
IMAGE_SALT = "nrVX5U7ws9KdNHpbnBV1kQe6nK"

# The cookie that holds the login token
SESSION_COOKIE = f"glt_{ACCOUNT_KEY}"

WATCHLIST_PAGE = "frontspace/bookmarks"
HOME_PAGE = "alias/home"
# Blocks are told apart by where their titles come from, as their names can change
WATCHLIST_FEED = "feature.bookmarks_by_user"
CONTINUE_WATCHING_FEED = "feature.recommended_videos_by_user"
SEASON_FEED = "feature.videos_by_season_by_program"
# How many pages of titles to ask for in each block: 8 titles each on the
# watchlist, 4 on the home page
TITLE_PAGES = 10

PARALLEL_LOOKUPS = 4

# The account service answers errors with HTTP 200 and a code. Those that start
# with 403 are about the session, except for this one: too many requests.
RATE_LIMITED = 403048
# Videoland's own status for a token that is no longer valid
TOKEN_EXPIRED = 498


def create_device_id() -> str:
    """Return an id for Home Assistant, in the format of the website."""
    return f"_luid_{uuid.uuid4()}"


def parse_cookies(text: str) -> dict[str, str]:
    """Read cookies from a Cookie header or a JSON export of a browser extension.

    Raises ValueError when the session cookie is missing.
    """
    cookies = read_cookies(text)
    if not cookies.get(SESSION_COOKIE):
        raise ValueError("The Videoland session cookie is missing")
    return cookies


def image_url(image_id: Any, width: int, height: int) -> str | None:
    """Return the address of an image. The image service only takes signed ones."""
    if not image_id:
        return None
    query = urlencode(
        {
            "blur": 0,
            "fit": "scale_crop",
            "format": "auto",
            "height": height,
            "interlace": 1,
            "optimize": "high",
            "width": width,
        }
    )
    url = f"{IMAGE_URL}/{image_id}/raw?{query}"
    signed = f"{urlsplit(url).path}?{query}{IMAGE_SALT}"
    return f"{url}&hash={hashlib.sha1(signed.encode()).hexdigest()}"


def _feed(item: Any) -> str:
    """Return where the site got a title from."""
    path = ("itemContent", "action", "analytics", "tealium", "from")
    return str(dig(item, *path) or "")


def _blocks(page: Any) -> list[tuple[str, list[dict[str, Any]]]]:
    """Return the feed and the titles of each block of a page."""
    blocks = []
    for block in dicts(dig(page, "blocks")):
        if items := dicts(dig(block, "content", "items")):
            blocks.append((next(filter(None, map(_feed, items)), ""), items))
    return blocks


def feed_items(page: Any, feed: str) -> list[dict[str, Any]]:
    """Return the titles of the first block with this feed.

    Videoland leaves out a block without titles.
    """
    return next((items for name, items in _blocks(page) if name == feed), [])


def _unstarted_first_episode(item: dict[str, Any]) -> tuple[str, str] | None:
    """Return the ids of the program and the video, None for anything else.

    It can be the first episode of any season: the entry doesn't tell which.
    """
    content = dig(item, "itemContent")
    target = dig(content, "action", "target", "value_layout")
    program_id, video_id = dig(target, "parent", "id"), dig(target, "id")
    if (
        dig(target, "type") == "video"
        and program_id
        and video_id
        and dig(content, "progress") == 0
        and str(dig(content, "extraTitle") or "").startswith("1. ")
    ):
        return str(program_id), str(video_id)
    return None


def in_first_season(page: Any, video_id: str) -> bool:
    """Tell from the page of a program if a video is in its first season.

    Says no when that isn't certain.
    """
    seasons: list[tuple[int | None, set[str]]] = []
    for block in dicts(dig(page, "blocks")):
        items = dicts(dig(block, "content", "items"))
        if any(_feed(item) == SEASON_FEED for item in items):
            number = re.search(r"\d+", str(dig(block, "content", "title", "long")))
            path = ("itemContent", "action", "target", "value_layout", "id")
            ids = {str(dig(item, *path)) for item in items}
            seasons.append((int(number[0]) if number else None, ids))
    if len(seasons) < 2:
        return True
    numbers = [number for number, _ in seasons if number is not None]
    if len(numbers) < len(seasons):
        return False
    first = min(numbers)
    return any(number == first and video_id in ids for number, ids in seasons)


def _minutes(text: Any) -> int | None:
    """Read a duration such as "47min" or "1uur05min"."""
    hours, separator, minutes = str(text or "").replace(" ", "").rpartition("uur")
    minutes = minutes.removesuffix("min")
    if (separator and not hours.isdecimal()) or not (minutes or separator):
        return None
    if minutes and not minutes.isdecimal():
        return None
    return int(hours or 0) * 60 + int(minutes or 0)


def parse_item(item: Any) -> WatchItem | None:
    """Turn an entry of a page into an item, None for anything but a title.

    An entry of Continue Watching is a video, one on the watchlist a program. That
    a program is a film only shows on its own page, see VideolandProvider.
    """
    content = dig(item, "itemContent")
    target = dig(content, "action", "target", "value_layout")
    kind, target_id = dig(target, "type"), dig(target, "id")
    if kind not in ("program", "video") or not target_id:
        return None
    target_id = str(target_id)
    slug = str(dig(target, "seo") or "")

    media, item_id = "show", target_id
    episode = progress = minutes_left = None
    if kind == "program":
        url = f"{BASE_URL}/{slug}-p_{target_id}"
    else:
        program = dig(target, "parent")
        program_id = str(dig(program, "id") or "")
        url = (
            f"{BASE_URL}/{dig(program, 'seo') or ''}-p_{program_id}"
            f"/{slug}-c_{target_id.removeprefix('clip_')}"
        )
        # Such as "3. Marriage Of Figaro". The season isn't told.
        episode = str(dig(content, "extraTitle") or "") or None
        if episode is None:
            media = "movie"
            # The id a film has on the watchlist
            item_id = program_id or target_id
        watched = dig(content, "progress")
        if isinstance(watched, int | float):
            progress = min(max(round(watched), 0), 100)
            if minutes := _minutes(dig(content, "highlight")):
                minutes_left = round(minutes * (100 - progress) / 100)

    images = dig(content, "image", "idsByRatio")
    return WatchItem(
        id=item_id,
        title=str(dig(content, "title") or slug or target_id),
        type=media,
        url=url,
        image=image_url(dig(images, "16:9"), 800, 450),
        poster=image_url(dig(images, "2:3"), 512, 768),
        episode=episode,
        progress=progress,
        minutes_left=minutes_left,
    )


class VideolandProvider(TokenProvider):
    """Videoland, read with the session of one account and profile."""

    key = "videoland"
    name = "Videoland"
    tmdb_names: ClassVar = ("Videoland",)

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cookies: dict[str, str],
        device_id: str,
        profile_id: str | None,
    ) -> None:
        """Initialize the provider."""
        super().__init__(session)
        self._login_token = cookies.get(SESSION_COOKIE, "")
        self._cookie = cookie_header(cookies)
        self._device_id = device_id
        self._profile_id = profile_id
        self._user_id = ""
        # "movie" or "show" by the id of a program, to look each up only once
        self._types: dict[str, str] = {}
        self._types_unknown = 0
        # Whether a video is the very first episode of a series, by its id
        self._first_episodes: dict[str, bool] = {}
        self._not_started = 0
        self._blocks_seen: dict[str, list[str]] = {}

    @override
    @classmethod
    def create(cls, hass: HomeAssistant, data: Mapping[str, Any]) -> Self:
        """Create the provider with the data of a config entry."""
        return cls(
            plain_session(hass),
            data[CONF_COOKIES],
            data[CONF_DEVICE_ID],
            data.get(CONF_PROFILE_ID),
        )

    parse_credentials = staticmethod(parse_cookies)

    @override
    async def async_get_profiles(self) -> tuple[list[Profile], str]:
        """Return the profiles of the account, and the first one to suggest."""
        await self._sign_in()
        answer = await self._get(f"{USERS_URL}/{self._user_id}/profiles")
        profiles = [
            Profile(str(item["uid"]), str(item.get("username") or item["uid"]))
            for item in dicts(answer)
            if item.get("uid")
        ]
        if not profiles:
            raise ProviderError("Videoland returned no profiles")
        return profiles, profiles[0].id

    @override
    def diagnostics(self) -> dict[str, Any]:
        """Return the size of each block by its feed, never the titles."""
        return {
            "blocks": self._blocks_seen,
            "types": dict(Counter(self._types.values())),
            "types_unknown": self._types_unknown,
            "not_started": self._not_started,
        }

    @override
    async def _fetch(self) -> WatchData:
        watchlist_page = await self._page(WATCHLIST_PAGE, TITLE_PAGES)
        home_page = await self._page(HOME_PAGE, TITLE_PAGES)
        self._blocks_seen = {
            name: [f"{feed}: {len(items)}" for feed, items in _blocks(page)]
            for name, page in (("watchlist", watchlist_page), ("home", home_page))
        }
        watching = feed_items(home_page, CONTINUE_WATCHING_FEED)
        self.time_fields = time_fields(watching)
        continue_watching = self._parse(await self._without_not_started(watching))
        for item in continue_watching:
            if item.type == "movie":
                self._types[item.id] = "movie"
        return WatchData(
            continue_watching=continue_watching,
            watchlist=await self._with_types(
                self._parse(feed_items(watchlist_page, WATCHLIST_FEED))
            ),
        )

    @staticmethod
    def _parse(items: list[dict[str, Any]]) -> list[WatchItem]:
        parsed: dict[str, WatchItem] = {}
        for item in items:
            if watch_item := parse_item(item):
                parsed.setdefault(watch_item.id, watch_item)
        return list(parsed.values())

    async def _without_not_started(
        self, items: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Leave out series of which nothing was watched yet.

        Videoland mixes them with what is being watched. The first episode of a later
        season stays, as that is the next one to watch.
        """
        candidates = {
            ids[1]: ids[0] for item in items if (ids := _unstarted_first_episode(item))
        }
        lookups = asyncio.Semaphore(PARALLEL_LOOKUPS)

        async def look_up(video_id: str, program_id: str) -> None:
            async with lookups:
                try:
                    page = await self._page(f"program/{program_id}", 1)
                except ProviderError as err:
                    # The title stays on the list. The next update tries again.
                    _LOGGER.debug("The season of a title wasn't found: %s", err)
                    return
            self._first_episodes[video_id] = in_first_season(page, video_id)

        await asyncio.gather(
            *(
                look_up(video_id, program_id)
                for video_id, program_id in candidates.items()
                if video_id not in self._first_episodes
            )
        )
        started = [
            item
            for item in items
            if not (ids := _unstarted_first_episode(item))
            or not self._first_episodes.get(ids[1])
        ]
        self._not_started = len(items) - len(started)
        return started

    async def _with_types(self, items: list[WatchItem]) -> list[WatchItem]:
        """Tell the films on the watchlist from the series."""
        lookups = asyncio.Semaphore(PARALLEL_LOOKUPS)

        async def look_up(program_id: str) -> None:
            async with lookups:
                try:
                    page = await self._page(f"program/{program_id}", 1)
                except ProviderError as err:
                    # Not worth losing the lists for. The next update tries again.
                    _LOGGER.debug("The type of a title wasn't found: %s", err)
                    return
            if blocks := _blocks(page):
                has_seasons = any(feed == SEASON_FEED for feed, _ in blocks)
                self._types[program_id] = "show" if has_seasons else "movie"

        await asyncio.gather(
            *(look_up(item.id) for item in items if item.id not in self._types)
        )
        self._types_unknown = sum(item.id not in self._types for item in items)
        return [
            replace(item, type=self._types.get(item.id, item.type)) for item in items
        ]

    # Requests

    @override
    async def _sign_in(self) -> None:
        """Trade the cookies for a token of the profile."""
        account = await self._request(
            "POST",
            ACCOUNT_URL,
            headers={"Cookie": self._cookie},
            data={
                "APIKey": ACCOUNT_KEY,
                "login_token": self._login_token,
                "authMode": "cookie",
                "format": "json",
            },
        )
        code = dig(account, "errorCode")
        if code:
            if code != RATE_LIMITED and str(code).startswith("403"):
                raise ProviderAuthError("Videoland doesn't accept the session")
            raise ProviderError(f"Videoland's account service gave error {code}")
        user_id, signature, timestamp = (
            str(dig(account, key) or "")
            for key in ("UID", "UIDSignature", "signatureTimestamp")
        )
        if not (user_id and signature and timestamp):
            raise ProviderError("Videoland's account service gave no signature")

        headers = {
            "X-Customer-Name": CUSTOMER,
            "X-Auth-device-id": self._device_id,
            "X-Auth-gigya-uid": user_id,
            "X-Auth-gigya-signature": signature,
            "X-Auth-gigya-signature-timestamp": timestamp,
        }
        if self._profile_id:
            headers["X-Auth-profile-id"] = self._profile_id
        token = dig(await self._request("GET", TOKEN_URL, headers=headers), "token")
        if not isinstance(token, str) or not token:
            raise ProviderError("Videoland gave no token")
        self._user_id, self._token = user_id, token

    async def _page(self, path: str, title_pages: int) -> Any:
        query = urlencode({"blockPage": 1, "nbPages": title_pages})
        page = await self._get(f"{LAYOUT_URL}/{path}/layout?{query}")
        if not isinstance(dig(page, "blocks"), list):
            raise ProviderError("Videoland sent a page without blocks")
        return page

    async def _get(self, url: str) -> Any:
        return await self._request(
            "GET",
            url,
            headers={
                "Authorization": f"Bearer {self._token}",
                "X-Customer-Name": CUSTOMER,
            },
        )

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        data: dict[str, str] | None = None,
    ) -> Any:
        send_headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Origin": BASE_URL,
            "Referer": f"{BASE_URL}/",
            **headers,
        }
        answer = await send(
            self._session, self.name, method, url, headers=send_headers, data=data
        )
        check_status(self.name, answer, (UNAUTHORIZED, FORBIDDEN, TOKEN_EXPIRED))
        return parse_json(self.name, answer.text)
