"""Setup, unload, options reload and target store lifecycle."""

from datetime import UTC, datetime, timedelta

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.car_charging_scheduler.const import (
    CONF_CONNECTED_ENTITY_ID,
    CONF_PRICE_UNIT,
    DOMAIN,
)
from custom_components.car_charging_scheduler.coordinator import target_store
from tests.conftest import MOCK_DATA, MOCK_OPTIONS
from tests.test_coordinator import (
    POWER,
    T0,
    mock_number_service,
    set_states,
)


async def test_setup_unload_and_remove_deletes_target_store(
    hass, mock_entry, monkeypatch
) -> None:
    monkeypatch.setattr(dt_util, "utcnow", lambda: T0)
    calls = mock_number_service(hass)
    set_states(hass)
    mock_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_entry.runtime_data.coordinator
    assert coordinator.update_interval == timedelta(seconds=60)
    assert len(calls) == 1

    registry = er.async_get(hass)
    mode_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{mock_entry.entry_id}-mode"
    )
    charging_id = registry.async_get_entity_id(
        "binary_sensor", DOMAIN, f"{mock_entry.entry_id}-charging"
    )
    assert mode_id == "sensor.car_charging_scheduler_mode"
    assert charging_id == "binary_sensor.car_charging_scheduler_charging"
    assert hass.states.get(mode_id).state == "normal"
    assert hass.states.get(charging_id).state == "on"

    await coordinator.async_flush()
    store = target_store(hass, mock_entry.entry_id)
    assert await store.async_load() == {"target_soc": 80.0}

    assert await hass.config_entries.async_unload(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_entry.state is ConfigEntryState.NOT_LOADED

    assert await hass.config_entries.async_remove(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert await target_store(hass, mock_entry.entry_id).async_load() is None


async def test_setup_waits_for_missing_or_wrong_domain_entities(
    hass, mock_entry
) -> None:
    mock_number_service(hass)
    set_states(hass)
    hass.states.async_remove(POWER)
    mock_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_entry.entry_id)
    assert mock_entry.state is ConfigEntryState.SETUP_RETRY
    assert "Waiting for number.charger_power_limit" in (mock_entry.reason or "")

    assert await hass.config_entries.async_remove(mock_entry.entry_id)
    set_states(hass)
    hass.states.async_set("sensor.car_connected", "on")
    wrong = MockConfigEntry(
        domain=DOMAIN,
        title="Car Charging Scheduler",
        data={**MOCK_DATA, CONF_CONNECTED_ENTITY_ID: "sensor.car_connected"},
        options=dict(MOCK_OPTIONS),
        version=1,
    )
    wrong.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(wrong.entry_id)
    assert wrong.state is ConfigEntryState.SETUP_RETRY
    assert "binary_sensor, input_boolean" in (wrong.reason or "")


async def test_options_change_reloads_with_new_coordinator(
    hass, mock_entry, monkeypatch
) -> None:
    monkeypatch.setattr(dt_util, "utcnow", lambda: T0)
    mock_number_service(hass)
    set_states(hass)
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    before = mock_entry.runtime_data.coordinator

    hass.config_entries.async_update_entry(
        mock_entry, options={**MOCK_OPTIONS, CONF_PRICE_UNIT: "eur"}
    )
    await hass.async_block_till_done()

    after = mock_entry.runtime_data.coordinator
    assert after is not before
    assert after.data.price_unit == "eur"


async def test_unavailable_entities_do_not_block_setup(hass, mock_entry) -> None:
    mock_number_service(hass)
    set_states(
        hass,
        connected="off",
        price_state="unavailable",
        soc="unknown",
        target="unavailable",
        threshold="unknown",
    )
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_entry.state is ConfigEntryState.LOADED
    assert mock_entry.runtime_data.coordinator.data.mode == "unplugged"


async def test_coordinator_refreshes_every_60_seconds(
    hass, mock_entry, monkeypatch
) -> None:
    monkeypatch.setattr(dt_util, "utcnow", lambda: T0)
    calls = mock_number_service(hass)
    set_states(hass)
    mock_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()
    assert len(calls) == 1

    hass.states.async_set("sensor.car_soc", "80")
    async_fire_time_changed(hass, datetime.now(UTC) + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert calls[-1].data["value"] == 0.0
