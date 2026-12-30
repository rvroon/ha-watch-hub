"""Find titles on IMDb and look up their rating.

The IMDb id of a title comes from the first of these that knows it:
1. the service itself (Plex),
2. Wikidata, by the id the title has at the service,
3. a search by title on TMDB, only when the outcome is unambiguous.

The ratings are in a file that IMDb publishes every day. It is kept on disk and
only the ratings of the titles on the lists are kept in memory.
"""

from __future__ import annotations

import asyncio
import gzip
import logging
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .providers.base import Provider, WatchData, WatchItem, release_year

_LOGGER = logging.getLogger(__name__)

NAME = "IMDb ratings"
SERVICE = "imdb"

TMDB_URL = "https://api.themoviedb.org/3"
WIKIDATA_URL = "https://query.wikidata.org/sparql"
RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
RATINGS_FILE = "title.ratings.tsv.gz"

TIMEOUT = aiohttp.ClientTimeout(total=60)
DAY = 24 * 60 * 60
# A new title may be missing from Wikidata and TMDB at first
RETRY_AFTER = 7 * DAY
# After a failed download, don't try again with every update
RATINGS_RETRY_AFTER = 60 * 60
WIKIDATA_BATCH = 100
PARALLEL_SEARCHES = 5
SAVE_DELAY = 10

# How sure to be when a title isn't on the service according to TMDB
FEW_VOTES = 100
# How many titles to look at in detail for one title on a list
MAX_CANDIDATES = 10
MAX_OTHER_NAMES = 3
# Raise this when titles have to be matched again after an update
RULES = 2

_SEASON_RE = re.compile(r"\s+[-\u2013]\s+\w+\s+\d{1,2}$")
_IMDB_ID_RE = re.compile(r"tt\d{5,12}")
_CATALOG_ID_RE = re.compile(r"[\w.-]{1,100}", re.ASCII)


class LookupFailed(Exception):
    """A website could not be read right now. Never holds the address."""


class InvalidKeyError(LookupFailed):
    """TMDB doesn't accept the key."""


@dataclass(frozen=True, slots=True)
class Rating:
    """The rating of one title."""

    value: float
    votes: int


@dataclass(frozen=True, slots=True)
class Candidate:
    """A title on TMDB that may be the one on the list."""

    year: int | None
    votes: int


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


# --- Websites ----------------------------------------------------------------


async def _get_json(
    session: aiohttp.ClientSession, site: str, url: str, **kwargs: Any
) -> Any:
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
        return await _get_json(
            self._session, "TMDB", f"{TMDB_URL}/{path}", params=params, headers=headers
        )

    async def async_check(self) -> None:
        """Raise an error when the key doesn't work."""
        await self._get("configuration")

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
            [match] = found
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
        return _valid_id(ids.get("imdb_id"))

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


def _valid_id(value: Any) -> str | None:
    text = str(value or "")
    return text if _IMDB_ID_RE.fullmatch(text) else None


async def async_wikidata_ids(
    session: aiohttp.ClientSession, catalog_ids: set[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """Return the IMDb id by Wikidata property and id at the service."""
    found: dict[tuple[str, str], set[str]] = {}
    wanted = sorted(key for key in catalog_ids if _CATALOG_ID_RE.fullmatch(key[1]))
    for start in range(0, len(wanted), WIKIDATA_BATCH):
        values = " ".join(
            f'(wdt:{name} "{value}")'
            for name, value in wanted[start : start + WIKIDATA_BATCH]
        )
        answer = await _get_json(
            session,
            "Wikidata",
            WIKIDATA_URL,
            params={
                "query": "SELECT ?property ?id ?imdb WHERE { "
                f"VALUES (?property ?id) {{ {values} }} "
                "?title ?property ?id; wdt:P345 ?imdb. }"
            },
            headers={"Accept": "application/sparql-results+json"},
        )
        try:
            for row in answer["results"]["bindings"]:
                key = (row["property"]["value"].rsplit("/", 1)[1], row["id"]["value"])
                if imdb_id := _valid_id(row["imdb"]["value"]):
                    found.setdefault(key, set()).add(imdb_id)
        except (IndexError, KeyError, TypeError):
            raise LookupFailed("Wikidata sent an unknown answer") from None
    return {key: next(iter(ids)) for key, ids in found.items() if len(ids) == 1}


# --- Ratings file ------------------------------------------------------------


def _read_ratings(path: Path, wanted: set[str]) -> dict[str, Rating]:
    """Read the ratings of these titles. The file holds over a million others."""
    ratings: dict[str, Rating] = {}
    with gzip.open(path, "rt", encoding="utf-8") as file:
        if not next(file, "").startswith("tconst\t"):
            raise ValueError("Not a ratings file")
        for line in file:
            imdb_id, _, rest = line.partition("\t")
            if imdb_id in wanted:
                value, votes = rest.split("\t")
                ratings[imdb_id] = Rating(float(value), int(votes))
    return ratings


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_suffix(".new")
    new.write_bytes(content)
    # Read it before it replaces a file that works
    _read_ratings(new, set())
    new.replace(path)


def _age(path: Path) -> float:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return float("inf")


# --- Everything together -----------------------------------------------------


class ImdbRatings:
    """Adds IMDb ids and ratings to the lists of all services."""

    def __init__(self, hass: HomeAssistant, key: str) -> None:
        """Initialize."""
        self._hass = hass
        self._session = async_get_clientsession(hass)
        language = hass.config.language
        if hass.config.country and "-" not in language:
            language = f"{language}-{hass.config.country}"
        self._tmdb = Tmdb(self._session, key, language, hass.config.country)
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.imdb")
        self._path = Path(hass.config.cache_path(DOMAIN, RATINGS_FILE))
        # By title: the IMDb id or None, and when it was looked up
        self._matches: dict[str, dict[str, Any]] = {}
        self._ratings: dict[str, Rating | None] = {}
        self._ratings_read = 0.0
        self._ratings_failed = float("-inf")
        self._lock = asyncio.Lock()
        self._key_refused = False

    async def async_load(self) -> None:
        """Load the titles that were found before."""
        stored = await self._store.async_load() or {}
        if stored.get("rules") == RULES:
            self._matches = stored["matches"]

    # Lists

    def apply(self, data: WatchData, provider: Provider) -> WatchData:
        """Return the lists with everything that is known by now."""
        return WatchData(
            continue_watching=[
                self._apply(item, provider) for item in data.continue_watching
            ],
            watchlist=[self._apply(item, provider) for item in data.watchlist],
        )

    def _apply(self, item: WatchItem, provider: Provider) -> WatchItem:
        imdb_id = self._known_id(item, provider)
        rating = self._ratings.get(imdb_id) if imdb_id else None
        return replace(
            item,
            imdb_id=imdb_id,
            imdb_rating=rating.value if rating else None,
            imdb_votes=rating.votes if rating else None,
        )

    def _known_id(self, item: WatchItem, provider: Provider) -> str | None:
        return _valid_id(item.imdb_id) or self._matches.get(
            _match_key(item, provider), {}
        ).get("id")

    async def async_update(self, data: WatchData, provider: Provider) -> None:
        """Look up what isn't known yet.

        Raises InvalidKeyError when TMDB needs another key. Anything else that
        goes wrong is tried again with the next update.
        """
        items = [*data.continue_watching, *data.watchlist]
        # One service at a time: they share the ratings and many titles
        async with self._lock:
            try:
                await self._find_ids(items, provider)
            finally:
                ids = {self._known_id(item, provider) for item in items}
                await self._update_ratings({imdb_id for imdb_id in ids if imdb_id})

    # Ids

    async def _find_ids(self, items: list[WatchItem], provider: Provider) -> None:
        now = time.time()
        missing: dict[str, WatchItem] = {}
        for item in items:
            key = _match_key(item, provider)
            known = self._matches.get(key)
            if _valid_id(item.imdb_id) or (
                known and (known["id"] or now - known["checked"] < RETRY_AFTER)
            ):
                continue
            missing[key] = item
        if not missing:
            return

        catalog_ids = {
            key: catalog_id
            for key, item in missing.items()
            if (catalog_id := _catalog_key(item, provider))
        }
        try:
            found = await async_wikidata_ids(self._session, set(catalog_ids.values()))
        except LookupFailed as err:
            _LOGGER.debug("Titles could not be looked up by id: %s", err)
            found = {}
        for key, catalog_id in catalog_ids.items():
            if imdb_id := found.get(catalog_id):
                self._remember(key, imdb_id)
                del missing[key]

        searches = asyncio.Semaphore(PARALLEL_SEARCHES)

        async def search(key: str, item: WatchItem) -> None:
            async with searches:
                # A new key reloads the entry, which starts afresh
                if self._key_refused:
                    return
                try:
                    imdb_id = await self._tmdb.async_find(item, provider.tmdb_names)
                except InvalidKeyError:
                    self._key_refused = True
                    raise
                except (AttributeError, KeyError, TypeError, ValueError):
                    raise LookupFailed("TMDB sent an unknown answer") from None
                self._remember(key, imdb_id)

        errors = [
            result
            for result in await asyncio.gather(
                *(search(key, item) for key, item in missing.items()),
                return_exceptions=True,
            )
            if isinstance(result, BaseException)
        ]
        for error in errors:
            if not isinstance(error, LookupFailed) or isinstance(
                error, InvalidKeyError
            ):
                raise error
        if errors:
            _LOGGER.debug("%s titles not looked up: %s", len(errors), errors[0])

    def _remember(self, key: str, imdb_id: str | None) -> None:
        self._matches[key] = {"id": imdb_id, "checked": time.time()}
        self._store.async_delay_save(
            lambda: {"rules": RULES, "matches": self._matches}, SAVE_DELAY
        )

    # Ratings

    async def _update_ratings(self, wanted: set[str]) -> None:
        if not wanted:
            return
        run = self._hass.async_add_executor_job
        try:
            age = await run(_age, self._path)
            if (
                age > DAY
                and time.monotonic() - self._ratings_failed > RATINGS_RETRY_AFTER
            ):
                try:
                    await self._download()
                    age = 0
                except (LookupFailed, OSError, EOFError, ValueError) as err:
                    # Yesterday's ratings are fine too
                    self._ratings_failed = time.monotonic()
                    _LOGGER.warning("New IMDb ratings could not be read: %s", err)
            if age == float("inf"):
                return
            written = time.time() - age
            if self._ratings.keys() >= wanted and written <= self._ratings_read:
                return
            wanted |= self._ratings.keys()
            started = time.time()
            ratings = await run(_read_ratings, self._path, wanted)
        except (OSError, EOFError, ValueError) as err:
            _LOGGER.warning("The IMDb ratings could not be read: %s", err)
            return
        self._ratings = {imdb_id: ratings.get(imdb_id) for imdb_id in wanted}
        self._ratings_read = started

    async def _download(self) -> None:
        try:
            async with self._session.get(RATINGS_URL, timeout=TIMEOUT) as response:
                if response.status != 200:
                    raise LookupFailed(f"IMDb answered with HTTP {response.status}")
                content = await response.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise LookupFailed(
                f"IMDb could not be reached ({type(err).__name__})"
            ) from None
        await self._hass.async_add_executor_job(_write, self._path, content)

    def diagnostics(self) -> dict[str, Any]:
        """Return how much was found, not which titles."""
        found = sum(1 for match in self._matches.values() if match["id"])
        return {
            "titles_found": found,
            "titles_not_found": len(self._matches) - found,
            "ratings": sum(1 for rating in self._ratings.values() if rating),
            "services_on_tmdb": dict(self._tmdb.services.most_common(30)),
        }


def _catalog_key(item: WatchItem, provider: Provider) -> tuple[str, str] | None:
    name = provider.wikidata_properties.get(item.type)
    return (name, item.catalog_id) if name and item.catalog_id else None


def _match_key(item: WatchItem, provider: Provider) -> str:
    if catalog_key := _catalog_key(item, provider):
        return ":".join(catalog_key)
    return f"{item.type}:{normalize(item.title)}:{item.year or ''}"


DATA_IMDB: HassKey[ImdbRatings] = HassKey(f"{DOMAIN}_imdb")
