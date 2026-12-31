"""Coordinator pipeline tests: state reads, retention, fail-safes and actuation."""

from datetime import UTC, datetime, timedelta
import logging
from typing import Any, cast

from homeassistant.core import ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest

from custom_components.car_charging_scheduler.const import (
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BOOST_SOC,
    CONF_CHARGE_POWER_KW,
    CONF_CHARGING_EFFICIENCY,
    CONF_EMERGENCY_SOC,
)
from custom_components.car_charging_scheduler.controller import async_apply
from custom_components.car_charging_scheduler.coordinator import (
    CarChargingSchedulerCoordinator,
    target_store,
)
from tests.conftest import MOCK_OPTIONS

T0 = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
LOGGER = "custom_components.car_charging_scheduler"
PRICE = "sensor.nordpool_predict_fi_price"
SOC = "sensor.car_soc"
TARGET = "sensor.car_target_soc"
CONNECTED = "binary_sensor.car_connected"
POWER = "number.charger_power_limit"
THRESHOLD = "sensor.threshold_price"


def forecast(
    now: datetime = T0, values: tuple[float, ...] = (10.0, 20.0, 30.0)
) -> list[dict[str, object]]:
    return [
        {"timestamp": (now + timedelta(hours=index)).isoformat(), "value": value}
        for index, value in enumerate(values)
    ]


def set_states(
    hass,
    *,
    price_state: str = "5.0",
    forecast_rows: object | None = None,
    soc: str = "50",
    target: str = "80",
    threshold: str = "20",
    connected: str = "on",
    power_limit: str = "0",
) -> None:
    """Publish all configured external entity states."""
    rows = forecast() if forecast_rows is None else forecast_rows
    hass.states.async_set(PRICE, price_state, {"forecast": rows})
    hass.states.async_set(SOC, soc)
    hass.states.async_set(TARGET, target)
    hass.states.async_set(THRESHOLD, threshold)
    hass.states.async_set(CONNECTED, connected)
    hass.states.async_set(POWER, power_limit)


def mock_number_service(hass, *, fail: list[bool] | None = None) -> list[ServiceCall]:
    """Register number.set_value that records calls and optionally updates state."""
    calls: list[ServiceCall] = []
    fail_flag = fail if fail is not None else [False]

    async def handler(call):
        calls.append(call)
        if fail_flag[0]:
            raise HomeAssistantError("boom")
        hass.states.async_set(call.data["entity_id"], str(call.data["value"]))

    hass.services.async_register("number", "set_value", handler)
    return calls


def make_coordinator(hass, mock_entry, monkeypatch, **option_changes):
    mock_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_entry, options={**MOCK_OPTIONS, **option_changes}
    )
    monkeypatch.setattr(dt_util, "utcnow", lambda: T0)
    return CarChargingSchedulerCoordinator(hass, mock_entry)


async def poll(coordinator, monkeypatch, moment: datetime = T0):
    monkeypatch.setattr(dt_util, "utcnow", lambda: moment)
    await coordinator.async_load()
    await coordinator.async_refresh()
    return coordinator.data


async def test_unplugged_short_circuits_and_warning_rearms(
    hass, mock_entry, monkeypatch, caplog
) -> None:
    calls = mock_number_service(hass)
    set_states(hass, connected="off", price_state="unavailable", target="unknown")
    hass.states.async_set(SOC, "unknown")
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "unplugged"
    assert data.desired_charging is False
    assert data.unavailable_inputs == ()
    assert data.current_price is None
    assert calls == []
    assert "Connected entity" not in caplog.text

    hass.states.async_set(CONNECTED, "unknown")
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "unplugged"
    assert data.unavailable_inputs == ("connected",)
    assert caplog.text.count("Connected entity") == 1

    hass.states.async_set(CONNECTED, "off")
    await poll(coordinator, monkeypatch)
    hass.states.async_set(CONNECTED, "unknown")
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("Connected entity") == 2

    # Missing connected entity takes the same unplugged path (None state).
    hass.states.async_remove(CONNECTED)
    await poll(coordinator, monkeypatch)
    assert coordinator.data.unavailable_inputs == ("connected",)


async def test_normal_schedule_actuates_idempotently_and_turns_off(
    hass, mock_entry, monkeypatch
) -> None:
    calls = mock_number_service(hass)
    set_states(hass)
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)
    data = await poll(coordinator, monkeypatch)

    assert data.mode == "normal"
    assert data.desired_charging is True
    assert data.desired_power_limit_value == 10000.0
    assert data.power_limit_value == 0.0
    assert len(data.slots) == 3
    assert data.planned_cost_eur == pytest.approx(4.2)
    assert data.shortfall_kwh == 0.0
    assert data.last_command is not None
    assert data.last_command.value == 10000.0
    assert data.last_command_error is None
    assert len(calls) == 1
    assert calls[0].data["value"] == 10000.0

    # State now matches desired: no second service call, last command retained.
    data = await poll(coordinator, monkeypatch)
    assert data.power_limit_value == 10000.0
    assert len(calls) == 1
    assert coordinator._warned == set()

    # Reaching the target writes 0 W to pause.
    hass.states.async_set(SOC, "80")
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "idle"
    assert data.desired_power_limit_value == 0.0
    assert calls[-1].data["value"] == 0.0
    assert data.last_command.value == 0.0

    # Unplugged also turns off / stays 0.
    calls_len = len(calls)
    hass.states.async_set(CONNECTED, "off")
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "unplugged"
    assert len(calls) == calls_len  # already 0 W


async def test_service_failure_is_recorded_warned_once_and_retried(
    hass, mock_entry, monkeypatch, caplog
) -> None:
    fail = [True]
    calls = mock_number_service(hass, fail=fail)
    set_states(hass)
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)

    data = await poll(coordinator, monkeypatch)
    assert data.last_command is not None
    assert data.last_command.value == 10000.0
    assert data.last_command_error is not None and "boom" in data.last_command_error
    assert len(calls) == 1
    assert caplog.text.count("Setting power limit") == 1

    await poll(coordinator, monkeypatch)
    assert len(calls) == 2  # retried because state still differs
    assert caplog.text.count("Setting power limit") == 1  # once per failure streak

    fail[0] = False
    data = await poll(coordinator, monkeypatch)
    assert hass.states.get(POWER).state == "10000.0"
    assert data.last_command_error is None
    assert len(calls) == 3
    data = await poll(coordinator, monkeypatch)
    assert data.power_limit_value == 10000.0

    # Force a new failure after recovery: warning re-arms.
    fail[0] = True
    hass.states.async_set(POWER, "0")
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("Setting power limit") == 2


async def test_power_limit_unavailable_skips_command_and_records_input(
    hass, mock_entry, monkeypatch, caplog
) -> None:
    calls = mock_number_service(hass)
    set_states(hass, power_limit="unavailable")
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "normal"
    assert data.last_command is None
    assert data.last_command_error == f"{POWER} is unavailable"
    assert "power_limit" in data.unavailable_inputs
    assert calls == []
    assert caplog.text.count("Power limit entity") == 1

    await poll(coordinator, monkeypatch)
    assert caplog.text.count("Power limit entity") == 1

    hass.states.async_set(POWER, "0")
    data = await poll(coordinator, monkeypatch)
    assert data.last_command_error is None
    assert "power_limit" not in data.unavailable_inputs
    assert len(calls) == 1


async def test_target_retention_store_flush_cold_start_and_corrupt_store(
    hass, mock_entry, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.DEBUG, logger=LOGGER)
    mock_number_service(hass)
    set_states(hass, connected="off", target="80")
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)
    await poll(coordinator, monkeypatch)
    await coordinator.async_flush()
    store = target_store(hass, mock_entry.entry_id)
    assert await store.async_load() == {"target_soc": 80.0}

    # Unavailable target while connected uses the retained value.
    set_states(
        hass,
        connected="on",
        target="unavailable",
        soc="50",
    )
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "normal"
    assert data.target_soc == 80.0
    assert data.target_soc_stale is True
    assert "target_soc" in data.unavailable_inputs
    assert caplog.text.count("using retained target") == 1
    assert "no retained target" not in caplog.text

    # A new coordinator loads the persisted target before its first refresh.
    second = CarChargingSchedulerCoordinator(hass, mock_entry)
    await second.async_load()
    assert second._target_retained == 80.0
    data = await poll(second, monkeypatch)
    assert data.target_soc == 80.0
    assert data.target_soc_stale is True
    # A second stale tick in the same outage does not log the debug line again.
    await poll(second, monkeypatch)

    # Target recovers: stale flag clears, debug warning re-arms.
    hass.states.async_set(TARGET, "70")
    data = await poll(second, monkeypatch)
    assert data.target_soc == 70.0
    assert data.target_soc_stale is False
    assert "target_soc" not in data.unavailable_inputs

    hass.states.async_set(TARGET, "unavailable")
    await poll(second, monkeypatch)
    assert caplog.text.count("using retained target") == 3

    # Available-but-invalid target fails safe without overwriting retained.
    hass.states.async_set(TARGET, "bad")
    data = await poll(second, monkeypatch)
    assert data.mode is None
    assert data.target_soc is None
    assert data.target_soc_stale is False
    assert data.unavailable_inputs == ("target_soc",)
    assert second._target_retained == 70.0
    assert caplog.text.count("invalid value") == 1

    # Unavailable target while unplugged warns nothing and clears nothing.
    hass.states.async_set(CONNECTED, "off")
    hass.states.async_set(TARGET, "unavailable")
    data = await poll(second, monkeypatch)
    assert data.mode == "unplugged"

    # Corrupt store is ignored with a warning.
    await store.async_save(cast(Any, ["not-a-dict"]))
    third = CarChargingSchedulerCoordinator(hass, mock_entry)
    await third.async_load()
    assert third._target_retained is None
    assert "Ignoring malformed stored target SoC" in caplog.text

    await store.async_save({"target_soc": 150.0})
    fourth = CarChargingSchedulerCoordinator(hass, mock_entry)
    await fourth.async_load()
    assert fourth._target_retained is None

    # Flush without a valid target does not write.
    await fourth.async_flush()


async def test_target_missing_without_retained_blocks_emergency_and_warns(
    hass, mock_entry, monkeypatch, caplog
) -> None:
    calls = mock_number_service(hass)
    set_states(
        hass,
        soc="10",
        target="unavailable",
    )
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)
    data = await poll(coordinator, monkeypatch)
    assert data.mode is None
    assert data.desired_charging is False
    assert data.unavailable_inputs == ("target_soc",)
    assert caplog.text.count("no retained target") == 1
    assert calls == []

    hass.states.async_remove(TARGET)
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("no retained target") == 1

    # Valid target unblocks emergency and clears the warning key.
    hass.states.async_set(TARGET, "80")
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "emergency"
    assert data.desired_charging is True
    assert len(calls) == 1

    # Target missing while unplugged: no target warning and cache untouched.
    hass.states.async_set(CONNECTED, "off")
    hass.states.async_remove(TARGET)
    await poll(coordinator, monkeypatch)
    assert coordinator._target_retained == 80.0


async def test_current_soc_unavailable_and_out_of_range_warns_and_rearms(
    hass, mock_entry, monkeypatch, caplog
) -> None:
    calls = mock_number_service(hass)
    set_states(hass, soc="unknown")
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)
    data = await poll(coordinator, monkeypatch)
    assert data.mode is None
    assert data.soc is None
    assert data.unavailable_inputs == ("soc",)
    assert data.energy_needed_kwh is None
    assert calls == []
    assert caplog.text.count("Current SoC entity") == 1

    hass.states.async_set(SOC, "150")
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("Current SoC entity") == 1

    hass.states.async_set(SOC, "50")
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "normal"
    assert data.soc == 50.0

    hass.states.async_set(SOC, "unavailable")
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("Current SoC entity") == 2


async def test_unavailable_threshold_affects_only_boost(
    hass, mock_entry, monkeypatch, caplog
) -> None:
    calls = mock_number_service(hass)
    set_states(hass, soc="30", threshold="unavailable")
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "boost"
    assert data.desired_charging is False
    assert data.plan_available is False
    assert data.unavailable_inputs == ("threshold_price",)
    assert data.threshold_price is None
    assert caplog.text.count("Threshold price entity") == 1
    assert calls == []

    # Normal mode ignores the missing threshold and clears its warning key.
    hass.states.async_set(SOC, "50")
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "normal"
    assert data.unavailable_inputs == ()
    assert data.threshold_price is None

    # Return to boost: warning re-arms.
    hass.states.async_set(SOC, "30")
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("Threshold price entity") == 2


async def test_price_input_issues_and_modes(
    hass, mock_entry, monkeypatch, caplog
) -> None:
    calls = mock_number_service(hass)
    set_states(hass, soc="50")
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)

    # Empty list: planner reports price unavailable in normal mode.
    hass.states.async_set(PRICE, "5.0", {"forecast": []})
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "normal"
    assert data.desired_charging is False
    assert data.plan_available is False
    assert data.unavailable_inputs == ("price",)
    assert data.shortfall_kwh == 24.0
    assert data.current_price is None
    assert caplog.text.count("no usable slots") == 1

    # Missing attribute.
    hass.states.async_set(PRICE, "5.0", {})
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("is missing its attribute") == 1

    # Invalid attribute type.
    hass.states.async_set(PRICE, "5.0", {"forecast": "not-a-list"})
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("is not a list") == 1

    # Malformed rows are skipped and reported; no usable slots remain.
    hass.states.async_set(
        PRICE,
        "5.0",
        {"forecast": [{"timestamp": "bad", "value": 1}, "bad"]},
    )
    await poll(coordinator, monkeypatch)
    assert caplog.text.count("has malformed rows") == 1

    # Unavailable price entity state.
    hass.states.async_set(PRICE, "unavailable", {})
    await poll(coordinator, monkeypatch)
    assert "is missing its attribute" in caplog.text

    # Unplugged suppresses price parse warnings and re-arms them later.
    hass.states.async_set(CONNECTED, "off")
    hass.states.async_set(PRICE, "5.0", {"forecast": "not-a-list"})
    caplog.clear()
    await poll(coordinator, monkeypatch)
    assert "is not a list" not in caplog.text

    # Missing price entity (None state) behaves as missing attribute.
    hass.states.async_remove(PRICE)
    hass.states.async_set(CONNECTED, "on")
    await poll(coordinator, monkeypatch)
    assert "is missing its attribute" in caplog.text

    # Emergency still charges when price/threshold are unavailable.
    set_states(hass, soc="10", target="80")
    hass.states.async_set(PRICE, "unavailable", {})
    hass.states.async_set(THRESHOLD, "unavailable")
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "emergency"
    assert data.desired_charging is True
    assert data.plan_available is True
    assert calls and calls[-1].data["value"] == 10000.0


async def test_threshold_invalid_and_missing_states(
    hass, mock_entry, monkeypatch
) -> None:
    mock_number_service(hass)
    set_states(hass, soc="30", threshold="not-a-number")
    coordinator = make_coordinator(hass, mock_entry, monkeypatch)
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "boost"
    assert data.unavailable_inputs == ("threshold_price",)
    assert data.threshold_price is None

    hass.states.async_remove(THRESHOLD)
    data = await poll(coordinator, monkeypatch)
    assert data.mode == "boost"
    assert data.unavailable_inputs == ("threshold_price",)


async def test_eur_price_unit_conversion_and_power_scale(
    hass, mock_entry, monkeypatch
) -> None:
    mock_number_service(hass)
    set_states(hass)
    coordinator = make_coordinator(
        hass,
        mock_entry,
        monkeypatch,
        **{
            "price_unit": "eur",
            CONF_BATTERY_CAPACITY_KWH: 80,
            CONF_CHARGE_POWER_KW: 10,
            CONF_CHARGING_EFFICIENCY: 1.0,
            "power_limit_scale": 3.0,
            CONF_BOOST_SOC: 40,
            CONF_EMERGENCY_SOC: 20,
        },
    )
    data = await poll(coordinator, monkeypatch)
    assert data.current_price == 10.0
    assert data.threshold_price == 20.0
    assert data.desired_power_limit_value == 30000.0
    assert data.price_unit == "eur"


async def test_controller_apply_returns_results_directly(hass) -> None:
    calls = mock_number_service(hass)
    unavailable = await async_apply(hass, POWER, None, 100.0)
    assert unavailable.attempted is False
    assert unavailable.error == f"{POWER} is unavailable"
    assert unavailable.service_failed is False

    unchanged = await async_apply(hass, POWER, 100.0, 100.0)
    assert unchanged.attempted is False
    assert unchanged.error is None
    assert calls == []

    applied = await async_apply(hass, POWER, 0.0, 100.0)
    assert applied.attempted is True
    assert applied.value == 100.0
    assert applied.error is None
    assert len(calls) == 1

    # TimeoutError is also caught and reported as a service failure.
    async def timeout_handler(call):
        raise TimeoutError("slow")

    hass.services.async_register("number", "set_value", timeout_handler)
    failed = await async_apply(hass, POWER, 0.0, 200.0)
    assert failed.attempted is True
    assert failed.service_failed is True
    assert failed.error is not None and "slow" in failed.error
