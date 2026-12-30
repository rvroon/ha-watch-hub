"""Diagnostics, without credentials."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_SERVICE
from .coordinator import WatchHubConfigEntry
from .imdb import DATA_IMDB
from .tmdb import SERVICE


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WatchHubConfigEntry
) -> dict[str, Any]:
    """Return what helps to find a problem.

    Lists what to include, so nothing of the config entry gets in by accident.
    """
    if entry.data[CONF_SERVICE] == SERVICE:
        return {"service": SERVICE, "details": hass.data[DATA_IMDB].diagnostics()}

    coordinator = entry.runtime_data
    items = [*coordinator.data.continue_watching, *coordinator.data.watchlist]
    return {
        "service": coordinator.provider.key,
        "last_update_success": coordinator.last_update_success,
        "last_error": str(coordinator.last_exception or "") or None,
        "continue_watching": len(coordinator.data.continue_watching),
        "watchlist": len(coordinator.data.watchlist),
        "seen": coordinator.seen.diagnostics(entry.entry_id, coordinator.data),
        "imdb": {
            "with_year": sum(1 for item in items if item.year),
            "with_catalog_id": sum(1 for item in items if item.catalog_id),
            "found": sum(1 for item in items if item.imdb_id),
            "rated": sum(1 for item in items if item.imdb_rating),
        },
        "details": coordinator.provider.diagnostics(),
    }
