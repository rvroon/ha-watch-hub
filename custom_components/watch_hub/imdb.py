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
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .providers.base import Provider, WatchData, WatchItem
from .tmdb import (
    TIMEOUT,
    InvalidKeyError,
    LookupFailed,
    Tmdb,
    get_json,
    normalize,
    valid_id,
)

_LOGGER = logging.getLogger(__name__)

NAME = "IMDb ratings"
SERVICE = "imdb"

WIKIDATA_URL = "https://query.wikidata.org/sparql"
RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
RATINGS_FILE = "title.ratings.tsv.gz"

DAY = 24 * 60 * 60
# A new title may be missing from Wikidata and TMDB at first
RETRY_AFTER = 7 * DAY
# After a failed download, don't try again with every update
RATINGS_RETRY_AFTER = 60 * 60
WIKIDATA_BATCH = 100
PARALLEL_SEARCHES = 5
SAVE_DELAY = 10

# Raise this when titles have to be matched again after an update
RULES = 2

_CATALOG_ID_RE = re.compile(r"[\w.-]{1,100}", re.ASCII)


@dataclass(frozen=True, slots=True)
class Rating:
    """The rating of one title."""

    value: float
    votes: int


# --- Wikidata ----------------------------------------------------------------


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
        answer = await get_json(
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
                if imdb_id := valid_id(row["imdb"]["value"]):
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
        self.tmdb = Tmdb(self._session, key, language, hass.config.country)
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
        return valid_id(item.imdb_id) or self._matches.get(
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
            if valid_id(item.imdb_id) or (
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
                    imdb_id = await self.tmdb.async_find(item, provider.tmdb_names)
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
            "services_on_tmdb": dict(self.tmdb.services.most_common(30)),
        }


def _catalog_key(item: WatchItem, provider: Provider) -> tuple[str, str] | None:
    name = provider.wikidata_properties.get(item.type)
    return (name, item.catalog_id) if name and item.catalog_id else None


def _match_key(item: WatchItem, provider: Provider) -> str:
    if catalog_key := _catalog_key(item, provider):
        return ":".join(catalog_key)
    return f"{item.type}:{normalize(item.title)}:{item.year or ''}"


DATA_IMDB: HassKey[ImdbRatings] = HassKey(f"{DOMAIN}_imdb")
