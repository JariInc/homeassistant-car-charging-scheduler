"""Desired-charging binary sensor and actuator command attributes."""

from typing import Any, override

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import (
    CarChargingSchedulerConfigEntry,
    CarChargingSchedulerCoordinator,
)
from .sensor import device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CarChargingSchedulerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the desired-charging binary sensor."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities([CarChargingSchedulerChargingSensor(coordinator)])


class CarChargingSchedulerChargingSensor(
    CoordinatorEntity[CarChargingSchedulerCoordinator], BinarySensorEntity
):
    """Whether the scheduler currently wants the charger on."""

    _attr_has_entity_name = True
    _attr_translation_key = "charging"
    _attr_icon = "mdi:ev-plug-type2"

    def __init__(self, coordinator: CarChargingSchedulerCoordinator) -> None:
        """Track the coordinator decision."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}-charging"
        self._attr_device_info = device_info(coordinator.entry)

    @property
    @override
    def is_on(self) -> bool | None:
        """Desired charging, or None while the decision cannot be made."""
        data = self.coordinator.data
        return None if data.mode is None else data.desired_charging

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        record = data.last_command
        return {
            "power_limit_entity_id": data.power_limit_entity_id,
            "power_limit_value": data.power_limit_value,
            "desired_power_limit_value": data.desired_power_limit_value,
            "last_command": None
            if record is None
            else {"at": record.at.isoformat(), "value": record.value},
            "last_command_error": data.last_command_error,
        }
