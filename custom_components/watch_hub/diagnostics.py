"""Diagnostics, without credentials."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .const import CONF_SERVICE
from .coordinator import WatchHubConfigEntry, WatchHubCoordinator
from .imdb import DATA_IMDB
from .tmdb import SERVICE


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WatchHubConfigEntry
) -> dict[str, Any]:
    """Return what helps to find a problem.

    Lists what to include, so nothing of the config entry gets in by accident.
    """
    details: dict[str, Any] = {
        "service": entry.data[CONF_SERVICE],
        "state": entry.state.value,
        "reason": entry.reason,
    }
    if entry.data[CONF_SERVICE] == SERVICE:
        if imdb := hass.data.get(DATA_IMDB):
            details["details"] = imdb.diagnostics()
        return details

    # Only there while the service is loaded, and diagnostics matter most when not
    coordinator: WatchHubCoordinator | None = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return details
    watching = coordinator.data.continue_watching
    items = [*watching, *coordinator.data.watchlist]
    return {
        **details,
        "last_update_success": coordinator.last_update_success,
        "last_error": str(coordinator.last_exception or "") or None,
        "continue_watching": len(watching),
        "last_watched": {
            "known": sum(1 for item in watching if item.last_watched),
            "fields_with_a_time": dict(coordinator.provider.time_fields),
        },
        "not_started": coordinator.not_started,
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
