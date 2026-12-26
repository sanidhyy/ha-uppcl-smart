"""Binary sensor platform for UPPCL Smart Meter."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import UppclConfigEntry
from .coordinator import UppclDataCoordinator, UppclSnapshot
from .sensor import _device_info


@dataclass(frozen=True, kw_only=True)
class UppclBinarySensorDescription(BinarySensorEntityDescription):
    """Describe one UPPCL binary sensor."""

    value_fn: Callable[[UppclSnapshot], bool | None]
    attrs_fn: Callable[[UppclSnapshot], dict[str, Any]] | None = None


BINARY_SENSORS: tuple[UppclBinarySensorDescription, ...] = (
    UppclBinarySensorDescription(
        key="net_exporter_latest_day",
        translation_key="net_exporter_latest_day",
        value_fn=lambda s: (
            s.latest_day.export_kwh > s.latest_day.import_kwh
            if s.latest_day
            and s.latest_day.export_kwh is not None
            and s.latest_day.import_kwh is not None
            else None
        ),
        attrs_fn=lambda s: (
            {
                "measure_date": s.latest_day.day.isoformat(),
                "net_kwh": s.latest_day.net_kwh,
            }
            if s.latest_day
            else {}
        ),
    ),
    UppclBinarySensorDescription(
        key="active_downtime",
        translation_key="active_downtime",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.active_downtime,
        attrs_fn=lambda s: (
            {"message": s.downtime_message} if s.downtime_message else {}
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: UppclConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up UPPCL Smart Meter binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        UppclBinarySensorEntity(coordinator, desc) for desc in BINARY_SENSORS
    )


class UppclBinarySensorEntity(
    CoordinatorEntity[UppclDataCoordinator], BinarySensorEntity
):
    """Represent one UPPCL Smart Meter binary sensor."""

    _attr_has_entity_name = True
    entity_description: UppclBinarySensorDescription

    def __init__(
        self,
        coordinator: UppclDataCoordinator,
        description: UppclBinarySensorDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        base_id = coordinator.connection_id or coordinator.device_id or "meter"
        self._attr_unique_id = f"{base_id}_{description.key}"
        self._attr_device_info = _device_info(coordinator)

    @property
    def is_on(self) -> bool | None:
        """Return the binary sensor state."""
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return optional attributes."""
        if self.coordinator.data is None or self.entity_description.attrs_fn is None:
            return None
        attrs = self.entity_description.attrs_fn(self.coordinator.data)
        return attrs or None
