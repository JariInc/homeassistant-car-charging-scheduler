"""Sensor entities for the Car Charging Scheduler integration."""

from typing import Any, NamedTuple, override

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_PRICE_UNIT,
    DEFAULT_PRICE_UNIT,
    DOMAIN,
    MODES,
    PRICE_UNIT_CENT,
    PRICE_UNIT_EUR,
)
from .coordinator import (
    CarChargingSchedulerConfigEntry,
    CarChargingSchedulerCoordinator,
    ChargingData,
)
from .planner import PlanSlot


class PriceUnit(NamedTuple):
    """How prices are shown on entities: unit label, factor from EUR/kWh, precision."""

    unit: str
    factor: float
    precision: int


_PRICE_UNITS = {
    PRICE_UNIT_EUR: PriceUnit("€/kWh", 1.0, 4),
    PRICE_UNIT_CENT: PriceUnit("c/kWh", 100.0, 2),
}


def price_unit(entry: CarChargingSchedulerConfigEntry) -> PriceUnit:
    """The display unit of the entry's prices."""
    return _PRICE_UNITS[entry.options.get(CONF_PRICE_UNIT, DEFAULT_PRICE_UNIT)]


def device_info(entry: CarChargingSchedulerConfigEntry) -> DeviceInfo:
    """The single device that holds all entities of one config entry."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)}, name="Car Charging Scheduler"
    )


def _display_price(value: float | None, prices: PriceUnit) -> float | None:
    return None if value is None else value * prices.factor


def _slot_attributes(slot: PlanSlot, prices: PriceUnit) -> dict[str, Any]:
    return {
        "start": slot.start.isoformat(),
        "end": slot.end.isoformat(),
        "price": _display_price(slot.price, prices),
        "energy_kwh": slot.energy_kwh,
        "cost_eur": slot.cost_eur,
        "phase": slot.phase,
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CarChargingSchedulerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the mode/plan sensor."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities([CarChargingSchedulerModeSensor(coordinator)])


class _BaseSensor(CoordinatorEntity[CarChargingSchedulerCoordinator]):
    """Shared device identity and price display unit."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: CarChargingSchedulerCoordinator) -> None:
        """Set the device identity and display price unit."""
        super().__init__(coordinator)
        self._prices = price_unit(coordinator.entry)
        self._attr_device_info = device_info(coordinator.entry)

    @property
    def data(self) -> ChargingData:
        return self.coordinator.data


class CarChargingSchedulerModeSensor(_BaseSensor, SensorEntity):
    """Enumeration of the current charging mode plus the complete plan as attributes."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(MODES)
    _attr_icon = "mdi:ev-station"
    _attr_translation_key = "mode"

    def __init__(self, coordinator: CarChargingSchedulerCoordinator) -> None:
        """Track the coordinator mode sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}-mode"

    @property
    @override
    def native_value(self) -> str | None:
        """The mode state, None while the decision cannot be made."""
        return self.data.mode

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.data
        return {
            "connected": data.connected,
            "desired_charging": data.desired_charging,
            "soc": data.soc,
            "target_soc": data.target_soc,
            "target_soc_stale": data.target_soc_stale,
            "energy_needed_kwh": data.energy_needed_kwh,
            "current_price": _display_price(data.current_price, self._prices),
            "threshold_price": _display_price(data.threshold_price, self._prices),
            "price_unit": self._prices.unit,
            "plan_available": data.plan_available,
            "unavailable_inputs": list(data.unavailable_inputs),
            "shortfall_kwh": data.shortfall_kwh,
            "planned_cost_eur": data.planned_cost_eur,
            "slots": [_slot_attributes(slot, self._prices) for slot in data.slots],
            "last_update": data.updated.isoformat(),
        }
