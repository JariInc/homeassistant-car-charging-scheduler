"""The Car Charging Scheduler integration."""

from homeassistant.config_entries import ConfigEntryNotReady
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback

from .const import (
    CONF_CONNECTED_ENTITY_ID,
    CONF_POWER_LIMIT_ENTITY_ID,
    CONF_PRICE_ENTITY_ID,
    CONF_SOC_ENTITY_ID,
    CONF_TARGET_SOC_ENTITY_ID,
    CONF_THRESHOLD_ENTITY_ID,
)
from .coordinator import (
    CarChargingSchedulerConfigEntry,
    CarChargingSchedulerCoordinator,
    CarChargingSchedulerRuntimeData,
    target_store,
)

PLATFORMS = (Platform.SENSOR, Platform.BINARY_SENSOR)


@callback
def _noop() -> None:
    """Keep the 60 s coordinator schedule alive even if all entities are disabled."""


_ALLOWED_DOMAINS: dict[str, tuple[str, ...]] = {
    CONF_PRICE_ENTITY_ID: ("sensor",),
    CONF_SOC_ENTITY_ID: ("sensor", "number", "input_number"),
    CONF_TARGET_SOC_ENTITY_ID: ("sensor", "number", "input_number"),
    CONF_CONNECTED_ENTITY_ID: ("binary_sensor", "input_boolean"),
    CONF_POWER_LIMIT_ENTITY_ID: ("number",),
    CONF_THRESHOLD_ENTITY_ID: ("sensor", "number", "input_number"),
}


async def async_setup_entry(
    hass: HomeAssistant, entry: CarChargingSchedulerConfigEntry
) -> bool:
    """Set up the coordinator and forward entity platforms."""
    _require_entities(hass, entry)
    coordinator = CarChargingSchedulerCoordinator(hass, entry)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = CarChargingSchedulerRuntimeData(coordinator)
    entry.async_on_unload(coordinator.async_add_listener(_noop))
    entry.async_on_unload(coordinator.async_flush)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_on_options_change))
    return True


def _require_entities(
    hass: HomeAssistant, entry: CarChargingSchedulerConfigEntry
) -> None:
    """Raise ConfigEntryNotReady until required entities exist in their domains."""
    for key, domains in _ALLOWED_DOMAINS.items():
        entity_id = str(entry.data[key])
        state = hass.states.get(entity_id)
        domain = entity_id.split(".", 1)[0]
        if state is None or domain not in domains:
            raise ConfigEntryNotReady(
                f"Waiting for {entity_id} ({', '.join(domains)} entity)"
            )


async def async_unload_entry(
    hass: HomeAssistant, entry: CarChargingSchedulerConfigEntry
) -> bool:
    """Unload the entity platforms."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: CarChargingSchedulerConfigEntry
) -> None:
    """Delete the stored retained target SoC with the entry."""
    await target_store(hass, entry.entry_id).async_remove()


async def _async_reload_on_options_change(
    hass: HomeAssistant, entry: CarChargingSchedulerConfigEntry
) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
