"""Sensor and binary sensor rendering tests."""

from datetime import timedelta

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.car_charging_scheduler.const import CONF_PRICE_UNIT
from tests.conftest import MOCK_OPTIONS
from tests.test_coordinator import (
    POWER,
    T0,
    mock_number_service,
    set_states,
)


async def setup_entry(hass, mock_entry):
    calls = mock_number_service(hass)
    set_states(hass)
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    ids = {
        entity.unique_id.removeprefix(f"{mock_entry.entry_id}-"): entity.entity_id
        for entity in er.async_entries_for_config_entry(registry, mock_entry.entry_id)
    }
    return mock_entry.runtime_data.coordinator, ids, calls


async def test_mode_and_binary_sensors_render_plan_and_command(
    hass, mock_entry, monkeypatch
) -> None:
    monkeypatch.setattr(dt_util, "utcnow", lambda: T0)
    _, ids, calls = await setup_entry(hass, mock_entry)
    assert ids == {
        "mode": "sensor.car_charging_scheduler_mode",
        "charging": "binary_sensor.car_charging_scheduler_charging",
    }
    mode = hass.states.get(ids["mode"])
    charging = hass.states.get(ids["charging"])

    assert mode.state == "normal"
    assert mode.attributes["connected"] is True
    assert mode.attributes["desired_charging"] is True
    assert mode.attributes["soc"] == 50.0
    assert mode.attributes["target_soc"] == 80.0
    assert mode.attributes["target_soc_stale"] is False
    assert mode.attributes["energy_needed_kwh"] == 24.0
    assert mode.attributes["current_price"] == 10.0
    assert mode.attributes["threshold_price"] == 20.0
    assert mode.attributes["price_unit"] == "c/kWh"
    assert mode.attributes["plan_available"] is True
    assert mode.attributes["unavailable_inputs"] == []
    assert mode.attributes["shortfall_kwh"] == 0.0
    assert mode.attributes["planned_cost_eur"] == 4.2
    assert len(mode.attributes["slots"]) == 3
    first = mode.attributes["slots"][0]
    assert first["start"] == T0.isoformat()
    assert first["end"] == (T0 + timedelta(hours=1)).isoformat()
    assert first["price"] == 10.0
    assert first["energy_kwh"] == 10.0
    assert first["cost_eur"] == 1.0
    assert first["phase"] == "normal"
    assert mode.attributes["last_update"]

    assert charging.state == "on"
    assert charging.attributes["power_limit_entity_id"] == POWER
    assert charging.attributes["power_limit_value"] == 0.0
    assert charging.attributes["desired_power_limit_value"] == 10000.0
    assert charging.attributes["last_command"]["value"] == 10000.0
    assert "at" in charging.attributes["last_command"]
    assert charging.attributes["last_command_error"] is None
    assert len(calls) == 1

    # Reload with EUR units: sensor attributes use the new unit scale.
    hass.config_entries.async_update_entry(
        mock_entry, options={**MOCK_OPTIONS, CONF_PRICE_UNIT: "eur"}
    )
    await hass.async_block_till_done()
    mode = hass.states.get(ids["mode"])
    assert mode.attributes["price_unit"] == "€/kWh"
    assert mode.attributes["current_price"] == 10.0
    assert mode.attributes["slots"][0]["price"] == 10.0


async def test_mode_unknown_binary_unknown_and_none_attributes(
    hass, mock_entry, monkeypatch
) -> None:
    monkeypatch.setattr(dt_util, "utcnow", lambda: T0)
    coordinator, ids, _ = await setup_entry(hass, mock_entry)
    set_states(hass, connected="on", soc="unknown")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    mode = hass.states.get(ids["mode"])
    charging = hass.states.get(ids["charging"])
    assert mode.state == "unknown"
    assert charging.state == "unknown"
    assert mode.attributes["unavailable_inputs"] == ["soc"]
    assert charging.attributes["last_command"] is not None  # previous command retained


async def test_mode_sensor_without_prices_or_commands_has_none_attributes(
    hass, mock_entry, monkeypatch
) -> None:
    monkeypatch.setattr(dt_util, "utcnow", lambda: T0)
    mock_number_service(hass)
    set_states(
        hass,
        price_state="unavailable",
        threshold="unavailable",
        connected="on",
        power_limit="0",
    )
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    mode = hass.states.get("sensor.car_charging_scheduler_mode")
    charging = hass.states.get("binary_sensor.car_charging_scheduler_charging")
    assert mode.state == "normal"
    assert mode.attributes["current_price"] is None
    assert mode.attributes["threshold_price"] is None
    assert mode.attributes["slots"] == []
    assert mode.attributes["planned_cost_eur"] is None
    assert mode.attributes["unavailable_inputs"] == ["price"]
    assert charging.state == "off"
    assert charging.attributes["last_command"] is None
    assert charging.attributes["last_command_error"] is None


async def test_unplugged_sensor_states_and_no_slots(
    hass, mock_entry, monkeypatch
) -> None:
    monkeypatch.setattr(dt_util, "utcnow", lambda: T0)
    mock_number_service(hass)
    set_states(hass, connected="off")
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    mode = hass.states.get("sensor.car_charging_scheduler_mode")
    charging = hass.states.get("binary_sensor.car_charging_scheduler_charging")
    assert mode.state == "unplugged"
    assert mode.attributes["connected"] is False
    assert charging.state == "off"
