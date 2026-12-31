"""What the services that are read over the web have in common."""

from __future__ import annotations

import json
import re
import time
from abc import abstractmethod
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from http.cookies import CookieError, SimpleCookie
from typing import Any, ClassVar, override

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from yarl import URL

from ..const import CONF_COOKIES
from .base import Provider, ProviderAuthError, ProviderError, WatchData, WatchItem

TIMEOUT = aiohttp.ClientTimeout(total=30)
# Some websites serve another page, without the data, to browsers they don't know
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
)

UNAUTHORIZED = 401
FORBIDDEN = 403

_ISO_TIME_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:")
_FIELD_RE = re.compile(r"[A-Za-z_][A-Za-z_]{0,39}")


class HttpError(ProviderError):
    """A service answered with an error status."""

    def __init__(self, service: str, status: int) -> None:
        """Initialize the error."""
        super().__init__(f"{service} answered with HTTP {status}")
        self.status = status


@dataclass(slots=True)
class Profile:
    """Someone who watches with the account."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class Answer:
    """What a website sent back."""

    status: int
    text: str = field(repr=False)
    url: URL = field(repr=False)


# --- Reading answers ---------------------------------------------------------


def dig(value: Any, *path: str) -> Any:
    """Follow keys through objects, None when one of them is missing."""
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def dicts(value: Any) -> list[dict[str, Any]]:
    """Return the objects of a list, whatever the value turns out to be."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def number(value: Any) -> int:
    """Return a positive whole number, 0 for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return int(value) if value > 0 else 0


def timestamp(value: Any) -> float | None:
    """Read a time in seconds or milliseconds, or an ISO one, as seconds."""
    if isinstance(value, str) and _ISO_TIME_RE.match(value):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        # Without a zone it is most likely UTC
        value = (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()
    elif isinstance(value, str) and value.isdecimal():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    seconds = value / 1000 if value > 100_000_000_000 else value
    # Anything outside 2000 and tomorrow is something else, such as a length
    return seconds if 946_684_800 < seconds < time.time() + 86_400 else None


def with_times(items: list[WatchItem], times: dict[str, float]) -> list[WatchItem]:
    """Return the titles with when they were last watched, by id."""
    return [replace(item, last_watched=times.get(item.id)) for item in items]


def time_fields(entries: list[Any]) -> dict[str, Any]:
    """Tell which fields hold a time, to find out if a service tells the last one.

    This is for the diagnostics, so it has the names of fields and no values.
    """
    found: dict[str, list[float]] = {}

    def walk(value: Any, path: str, times: dict[str, float]) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                # Leaves out keys that are an id
                name = key if _FIELD_RE.fullmatch(str(key)) else "*"
                walk(child, f"{path}.{name}" if path else name, times)
        elif isinstance(value, list):
            for child in value:
                walk(child, f"{path}[]", times)
        elif (seconds := timestamp(value)) is not None:
            times.setdefault(path, seconds)

    for entry in entries:
        times: dict[str, float] = {}
        walk(entry, "", times)
        for path, seconds in times.items():
            found.setdefault(path, []).append(seconds)
    recently = time.time() - 30 * 86_400
    return {
        path: {
            "titles": len(times),
            "of": len(entries),
            "different": len(set(times)),
            "last_30_days": sum(1 for seconds in times if seconds > recently),
            "newest_first": times == sorted(times, reverse=True),
        }
        for path, times in sorted(found.items())
    }


def episode_label(season: Any, episode: Any, title: Any) -> str | None:
    """Return a label like "S2:E3 Pilot", with the parts that are known."""
    season, episode = number(season), number(episode)
    code = f"S{season}:E{episode}" if season and episode else ""
    return " ".join(str(part) for part in (code, title) if part) or None


def parse_json(service: str, text: str) -> Any:
    """Read JSON. Raises ProviderError when it is something else."""
    try:
        return json.loads(text)
    except ValueError:
        # "from None": the error carries the text, which can hold tokens
        raise ProviderError(f"{service} sent no JSON") from None


# --- Requests ----------------------------------------------------------------


async def send(
    session: aiohttp.ClientSession, service: str, method: str, url: str, **kwargs: Any
) -> Answer:
    """Send a request. Raises ProviderError when there is no answer."""
    try:
        async with session.request(method, url, timeout=TIMEOUT, **kwargs) as response:
            text = await response.text(errors="replace")
            return Answer(response.status, text, response.url)
    except (aiohttp.ClientError, TimeoutError) as err:
        # "from None": the message can hold an address with a token
        raise ProviderError(
            f"{service} could not be reached ({type(err).__name__})"
        ) from None


def _is_json_object(text: str) -> bool:
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


def check_status(
    service: str, answer: Answer, sign_in_again: Collection[int] = (UNAUTHORIZED,)
) -> None:
    """Raise an error for a status that means one.

    Home Assistant stops updating after a ProviderAuthError, until the user signs
    in again. A 403 can also come from a firewall in front of a service, for
    example after too many requests. That one sends a page and not JSON, and goes
    away by itself.
    """
    status = answer.status
    if status in sign_in_again and (
        status != FORBIDDEN or _is_json_object(answer.text)
    ):
        raise ProviderAuthError(f"{service} doesn't accept the session")
    if status >= 400:
        raise HttpError(service, status)


# --- Cookies and sessions ----------------------------------------------------


def read_cookies(text: str) -> dict[str, str]:
    """Read cookies from a Cookie header or a JSON export of a browser extension.

    Raises ValueError when it is a JSON export that can't be read.
    """
    text = text.strip()
    if text.startswith("["):
        try:
            return {str(c["name"]): str(c["value"]) for c in json.loads(text)}
        except KeyError, TypeError, ValueError:
            raise ValueError("Not a cookie export") from None
    if text.lower().startswith("cookie:"):
        text = text[7:]
    cookies: dict[str, str] = {}
    for part in text.replace("\n", ";").split(";"):
        name, separator, value = part.strip().partition("=")
        if separator:
            cookies[name.strip()] = value.strip()
    return cookies


def cookie_header(cookies: dict[str, str]) -> str:
    """Return cookies the way a browser sends them."""
    return "; ".join(f"{name}={value}" for name, value in cookies.items())


def plain_session(
    hass: HomeAssistant, max_header_size: int = 8190
) -> aiohttp.ClientSession:
    """Create a session that keeps no cookies, and none in the shared one."""
    return async_create_clientsession(
        hass,
        cookie_jar=aiohttp.DummyCookieJar(),
        max_line_size=max_header_size,
        max_field_size=max_header_size,
    )


def cookie_session(
    hass: HomeAssistant, cookies: dict[str, str], domain: str
) -> aiohttp.ClientSession:
    """Create a session of its own, for a website that renews its cookies."""
    jar = aiohttp.CookieJar(quote_cookie=False)
    for name, value in cookies.items():
        cookie: SimpleCookie = SimpleCookie()
        try:
            cookie[name] = value
        except CookieError:
            continue
        # The jar only sends them to this domain and its subdomains, over https
        cookie[name]["domain"] = domain
        cookie[name]["path"] = "/"
        cookie[name]["secure"] = True
        jar.update_cookies(cookie, URL(f"https://www.{domain}"))
    return async_create_clientsession(
        hass,
        cookie_jar=jar,
        # These websites send longer headers than aiohttp accepts by default
        max_line_size=32768,
        max_field_size=32768,
    )


# --- Providers ---------------------------------------------------------------


class WebProvider(Provider):
    """A service that is read with a session of the user's account."""

    # A private website or app: keep the number of visits low
    update_interval = timedelta(minutes=30)
    # The field of the config entry that holds the sign-in
    credentials: ClassVar[str] = CONF_COOKIES
    # Whether to choose a profile while adding the service
    has_profiles: ClassVar[bool] = True

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Initialize the provider."""
        self._session = session

    def detach(self) -> None:
        """Let go of the session, when the provider was only used to try it."""
        self._session.detach()

    @staticmethod
    def parse_credentials(text: str) -> Any:
        """Read what the user pasted. Raises ValueError when it isn't complete."""
        raise NotImplementedError

    async def async_get_profiles(self) -> tuple[list[Profile], str]:
        """Return the profiles of the account, and the id of the one to suggest."""
        raise NotImplementedError


class TokenProvider(WebProvider):
    """A service that trades the cookies for a token, which lasts shorter."""

    _token = ""

    @abstractmethod
    async def _sign_in(self) -> None:
        """Get a new token."""

    @abstractmethod
    async def _fetch(self) -> WatchData:
        """Read both lists with the token."""

    @override
    async def async_fetch(self) -> WatchData:
        """Read both lists, with a new token when the old one is refused."""
        if self._token:
            try:
                return await self._fetch()
            except ProviderAuthError:
                pass
            except HttpError as err:
                if err.status != FORBIDDEN:
                    raise
            self._token = ""
        await self._sign_in()
        return await self._fetch()
