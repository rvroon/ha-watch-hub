"""Diagnostics, without credentials."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import WatchHubConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WatchHubConfigEntry
) -> dict[str, Any]:
    """Return what helps to find a problem.

    Lists what to include, so nothing of the config entry gets in by accident.
    """
    coordinator = entry.runtime_data
    return {
        "service": coordinator.provider.key,
        "last_update_success": coordinator.last_update_success,
        "last_error": str(coordinator.last_exception or "") or None,
        "continue_watching": len(coordinator.data.continue_watching),
        "watchlist": len(coordinator.data.watchlist),
        "details": coordinator.provider.diagnostics(),
    }
