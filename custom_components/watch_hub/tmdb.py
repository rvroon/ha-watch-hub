"""Find titles and their latest episode on TMDB."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any

import aiohttp
from homeassistant.util import dt as dt_util

from .providers.base import WatchItem, release_year

NAME = "TMDB"
SERVICE = "tmdb"

TMDB_URL = "https://api.themoviedb.org/3"
TIMEOUT = aiohttp.ClientTimeout(total=60)

# How sure to be when a title isn't on the service according to TMDB
FEW_VOTES = 100
# How many titles to look at in detail for one title on a list
MAX_CANDIDATES = 10
MAX_OTHER_NAMES = 3

_SEASON_RE = re.compile(r"\s+[-\u2013]\s+\w+\s+(\d{1,2})$")
_IMDB_ID_RE = re.compile(r"tt\d{5,12}")


class LookupFailed(Exception):
    """A website could not be read right now. Never holds the address."""


class InvalidKeyError(LookupFailed):
    """TMDB doesn't accept the key."""


@dataclass(frozen=True, slots=True)
class Candidate:
    """A title on TMDB that may be the one on the list."""

    year: int | None
    votes: int


@dataclass(frozen=True, slots=True)
class Episode:
    """The latest episode of a series."""

    season: int
    aired: str  # ISO date


# --- Matching ----------------------------------------------------------------


def normalize(title: str) -> str:
    """Reduce a title to what two spellings of it have in common."""
    text = unicodedata.normalize("NFKD", title.casefold().replace("&", " and "))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub("['\u2019`]", "", text)
    return " ".join(re.findall(r"\w+", text))


def search_title(item: WatchItem) -> str:
    """Return the title without the season, as in "Butterfly - Season 1"."""
    if item.type == "movie":
        return item.title
    return _SEASON_RE.sub("", item.title) or item.title


def season_number(item: WatchItem) -> int | None:
    """Return the season, for a service that lists each season on its own."""
    match = _SEASON_RE.search(item.title) if item.type == "show" else None
    return int(match[1]) if match else None


def near_year(item: WatchItem, found: dict[int, Candidate]) -> dict[int, Candidate]:
    """Leave out the titles of another year, when the service tells the year."""
    if not item.year:
        return found
    near = {
        key: candidate
        for key, candidate in found.items()
        if candidate.year and abs(candidate.year - item.year) <= 1
    }
    # The year of a series can be that of a later season
    return near if near or item.type == "movie" else found


def choose(
    found: dict[int, Candidate], on_service: set[int], this_year: int
) -> int | None:
    """Return the TMDB id of the only title it can be, None when in doubt."""
    if here := {key: found[key] for key in found.keys() & on_service}:
        found = here
    elif len(found) == 1 and next(iter(found.values())).votes < FEW_VOTES:
        # Hardly known and not on the service: probably just the same name
        return None
    if len(found) > 1:
        # Most names were used before by something hardly anyone has seen. A
        # recent title has few votes too, so that one stays in the running.
        most = max(candidate.votes for candidate in found.values())
        found = {
            key: candidate
            for key, candidate in found.items()
            if candidate.votes * 50 >= most
            or (candidate.year and candidate.year >= this_year - 1)
        }
    return next(iter(found)) if len(found) == 1 else None


def _names(value: Any) -> set[str]:
    """Return every title in a part of an answer of TMDB."""
    if isinstance(value, list):
        return {name for part in value for name in _names(part)}
    if not isinstance(value, dict):
        return set()
    titles = (
        value.get(key) for key in ("title", "name", "original_title", "original_name")
    )
    return {normalize(title) for title in titles if isinstance(title, str) and title}


# --- The website ----------------------------------------------------------------


async def get_json(
    session: aiohttp.ClientSession, site: str, url: str, **kwargs: Any
) -> Any:
    """Read an answer. Raises LookupFailed when that isn't possible."""
    try:
        async with session.get(url, timeout=TIMEOUT, **kwargs) as response:
            if response.status == 401:
                raise InvalidKeyError(f"{site} doesn't accept the key")
            if response.status != 200:
                raise LookupFailed(f"{site} answered with HTTP {response.status}")
            return await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        # "from None": the message can hold the address with the key
        raise LookupFailed(f"{site} could not be read ({type(err).__name__})") from None


class Tmdb:
    """The few parts of the TMDB API that Watch Hub needs."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        key: str,
        language: str = "en-US",
        country: str | None = None,
    ) -> None:
        """Initialize. Takes an API key as well as a read access token."""
        self._session = session
        self._key = key
        self._languages = tuple(dict.fromkeys((language, "en-US")))
        self._country = country
        # The services TMDB mentions, to check that their names are right
        self.services: Counter[str] = Counter()

    async def _get(self, path: str, **params: str) -> Any:
        headers = {"Accept": "application/json"}
        if len(self._key) > 40:
            headers["Authorization"] = f"Bearer {self._key}"
        else:
            params["api_key"] = self._key
        return await get_json(
            self._session, "TMDB", f"{TMDB_URL}/{path}", params=params, headers=headers
        )

    async def async_check(self) -> None:
        """Raise an error when the key doesn't work."""
        await self._get("configuration")

    async def async_show_id(self, imdb_id: str) -> int | None:
        """Return the TMDB id of a series on IMDb."""
        answer = await self._get(f"find/{imdb_id}", external_source="imdb_id")
        try:
            return next((int(show["id"]) for show in answer["tv_results"]), None)
        except KeyError, TypeError, ValueError:
            raise LookupFailed("TMDB sent an unknown answer") from None

    async def async_last_episode(self, show_id: int) -> Episode | None:
        """Return the last episode that aired, None when there is none."""
        answer = await self._get(f"tv/{show_id}")
        try:
            if not (last := answer["last_episode_to_air"]):
                return None
            season, aired = int(last["season_number"]), last["air_date"]
        except KeyError, TypeError, ValueError:
            raise LookupFailed("TMDB sent an unknown answer") from None
        # Season 0 holds the specials
        return Episode(season, str(aired)) if season and aired else None

    async def async_find(
        self, item: WatchItem, service_names: tuple[str, ...] = ()
    ) -> str | None:
        """Search a title and return its IMDb id."""
        kind = "movie" if item.type == "movie" else "tv"
        title = search_title(item)
        if not (wanted := normalize(title)):
            return None

        # A service can show the local or the English title
        results: dict[int, Candidate] = {}
        found: dict[int, Candidate] = {}
        for language in self._languages:
            answer = await self._get(f"search/{kind}", query=title, language=language)
            for result in answer.get("results") or []:
                date = result.get("release_date") or result.get("first_air_date")
                candidate = Candidate(
                    release_year(date), int(result.get("vote_count") or 0)
                )
                results.setdefault(int(result["id"]), candidate)
                if wanted in _names(result):
                    found[int(result["id"])] = candidate

        details: dict[int, dict[str, Any]] = {}

        async def load(keys: list[int]) -> None:
            for key in keys:
                details[key] = await self._get(
                    f"{kind}/{key}",
                    append_to_response="external_ids,watch/providers,"
                    "alternative_titles,translations",
                )

        if not found:
            # TMDB also searches titles in other languages and other spellings,
            # but doesn't tell which one it found
            await load(list(results)[:MAX_OTHER_NAMES])
            found = {
                key: results[key]
                for key, detail in details.items()
                if wanted in _other_names(detail)
            }
        if not (found := near_year(item, found)):
            return None

        most_known = sorted(found, key=lambda key: found[key].votes, reverse=True)
        found = {key: found[key] for key in most_known[:MAX_CANDIDATES]}
        await load([key for key in found if key not in details])
        if item.year and len(found) == 1:
            match: int | None = next(iter(found))
        else:
            on_service = {
                key for key in found if self._is_on(details[key], service_names)
            }
            if not service_names or not self._country:
                # Can't tell, so don't hold it against the title
                on_service = set(found)
            match = choose(found, on_service, dt_util.utcnow().year)
        if match is None:
            return None
        ids = details[match].get("external_ids") or {}
        return valid_id(ids.get("imdb_id"))

    def _is_on(self, detail: dict[str, Any], service_names: tuple[str, ...]) -> bool:
        """Tell if a service has the title in this country, says JustWatch."""
        countries = (detail.get("watch/providers") or {}).get("results") or {}
        offers = countries.get(self._country) or {}
        names = {
            str(offer.get("provider_name"))
            for way in ("flatrate", "ads", "free")
            for offer in offers.get(way) or []
        }
        self.services.update(names)
        wanted = tuple(normalize(name) for name in service_names)
        # "Netflix Standard with Ads" is Netflix, but "HBO Max Amazon Channel"
        # is sold by another service
        return any(
            f"{normalize(name)} ".startswith(tuple(f"{want} " for want in wanted))
            and "channel" not in name.casefold()
            for name in names
        )


def _other_names(detail: dict[str, Any]) -> set[str]:
    other = detail.get("alternative_titles") or {}
    translations = (detail.get("translations") or {}).get("translations") or []
    return _names(other.get("titles") or other.get("results") or []) | _names(
        [translation.get("data") for translation in translations]
    )


def valid_id(value: Any) -> str | None:
    """Return the value when it is an IMDb id."""
    text = str(value or "")
    return text if _IMDB_ID_RE.fullmatch(text) else None
