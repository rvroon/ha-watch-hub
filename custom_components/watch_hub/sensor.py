"""Sensors with the size of the lists."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, override

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import WatchHubConfigEntry, WatchHubCoordinator
from .providers.base import WatchData, WatchItem

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class WatchHubSensorDescription(SensorEntityDescription):
    """Describes a list."""

    items: Callable[[WatchData], list[WatchItem]]


SENSORS = (
    WatchHubSensorDescription(
        key="continue_watching",
        translation_key="continue_watching",
        state_class=SensorStateClass.MEASUREMENT,
        items=lambda data: data.continue_watching,
    ),
    WatchHubSensorDescription(
        key="watchlist",
        translation_key="watchlist",
        state_class=SensorStateClass.MEASUREMENT,
        items=lambda data: data.watchlist,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WatchHubConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    async_add_entities(
        WatchHubSensor(entry.runtime_data, description) for description in SENSORS
    )


class WatchHubSensor(CoordinatorEntity[WatchHubCoordinator], SensorEntity):
    """The number of titles on a list."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"titles"})
    entity_description: WatchHubSensorDescription

    def __init__(
        self, coordinator: WatchHubCoordinator, description: WatchHubSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer=coordinator.provider.name,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    @override
    def native_value(self) -> int:
        """Return the number of titles."""
        return len(self.entity_description.items(self.coordinator.data))

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the first titles, for templates and notifications."""
        items = self.entity_description.items(self.coordinator.data)
        return {"titles": [item.title for item in items[:10]]}
