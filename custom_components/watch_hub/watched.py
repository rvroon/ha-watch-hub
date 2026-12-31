"""Know when each title in Continue Watching was last watched.

Some services tell. For the others Watch Hub remembers when the progress or the
episode of a title changed, or when it was added to the list. What was on the list
before that is not known.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .providers.base import WatchItem

# A service sometimes leaves a title out for a while. That it returns doesn't mean
# that it was watched.
FORGET_AFTER = 30 * 24 * 60 * 60
SAVE_DELAY = 1


class WatchTimes:
    """When the titles of every service last changed."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.watched")
        # By config entry and by id of the title. Each holds:
        # - episode and progress: how far it was the last time
        # - changed: when that changed, None when it didn't since the first time
        # - estimate: when it was watched, going by its place on the list
        # - missing: since when it is not on the list, if so
        self._entries: dict[str, dict[str, dict[str, Any]]] = {}

    async def async_load(self) -> None:
        """Load what was known before."""
        self._entries = await self._store.async_load() or {}

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(lambda: self._entries, SAVE_DELAY)

    @callback
    def async_update(self, entry_id: str, items: list[WatchItem]) -> list[WatchItem]:
        """Note what changed in new lists, and return them with the times.

        A time that comes from the service itself is kept.
        """
        # An empty list can also be a hiccup of the service
        if not items:
            return items
        now = time.time()
        first = entry_id not in self._entries
        titles = self._entries.setdefault(entry_id, {})
        changed = first
        for item in items:
            title = titles.get(item.id)
            if title is None:
                titles[item.id] = {
                    "episode": item.episode,
                    "progress": item.progress,
                    "changed": None if first else now,
                }
                changed = True
                continue
            if title.pop("missing", None):
                changed = True
            if (title["episode"], title["progress"]) != (item.episode, item.progress):
                title |= {
                    "episode": item.episode,
                    "progress": item.progress,
                    "changed": now,
                }
                changed = True

        on_list = {item.id for item in items}
        for item_id in titles.keys() - on_list:
            if "missing" not in titles[item_id]:
                titles[item_id]["missing"] = now
                changed = True
            elif now - titles[item_id]["missing"] >= FORGET_AFTER:
                del titles[item_id]
                changed = True
        if self._estimate(titles, items):
            changed = True
        if changed:
            self._save()

        return [
            item
            if item.last_watched
            else replace(
                item,
                last_watched=titles[item.id]["changed"]
                or titles[item.id].get("estimate"),
            )
            for item in items
        ]

    @staticmethod
    def _estimate(titles: dict[str, dict[str, Any]], items: list[WatchItem]) -> bool:
        """Give titles of which nothing is known the time of their neighbour.

        Services put what was watched last first. This happens once for a title, as
        it would otherwise move along when its neighbour is watched again.
        """
        estimated = False
        for index, item in enumerate(items):
            title = titles[item.id]
            if item.last_watched or title["changed"] or "estimate" in title:
                continue
            # First the title below, as this one was watched after that
            for step, others in ((1, items[index + 1 :]), (-1, items[:index][::-1])):
                known = next(
                    (
                        (distance, other.last_watched)
                        for distance, other in enumerate(others, 1)
                        if other.last_watched
                    ),
                    None,
                )
                if known:
                    title["estimate"] = known[1] + step * known[0]
                    estimated = True
                    break
        return estimated

    @callback
    def forget_entry(self, entry_id: str) -> None:
        """Forget everything about a service that was removed."""
        if self._entries.pop(entry_id, None):
            self._save()


DATA_WATCHED: HassKey[WatchTimes] = HassKey(f"{DOMAIN}_watched")
