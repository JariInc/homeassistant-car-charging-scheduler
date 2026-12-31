"""Shared fixtures and helpers for Car Charging Scheduler tests."""

import json
from pathlib import Path

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.car_charging_scheduler.const import (
    CONF_BATTERY_CAPACITY_KWH,
    CONF_BOOST_SOC,
    CONF_CHARGE_POWER_KW,
    CONF_CHARGING_EFFICIENCY,
    CONF_CONNECTED_ENTITY_ID,
    CONF_EMERGENCY_SOC,
    CONF_POWER_LIMIT_ENTITY_ID,
    CONF_POWER_LIMIT_SCALE,
    CONF_PRICE_ATTRIBUTE,
    CONF_PRICE_ENTITY_ID,
    CONF_PRICE_UNIT,
    CONF_SOC_ENTITY_ID,
    CONF_TARGET_SOC_ENTITY_ID,
    CONF_THRESHOLD_ENTITY_ID,
    DOMAIN,
)

FIXTURES = Path(__file__).parent / "fixtures"

MOCK_DATA = {
    CONF_PRICE_ENTITY_ID: "sensor.nordpool_predict_fi_price",
    CONF_PRICE_ATTRIBUTE: "forecast",
    CONF_SOC_ENTITY_ID: "sensor.car_soc",
    CONF_TARGET_SOC_ENTITY_ID: "sensor.car_target_soc",
    CONF_CONNECTED_ENTITY_ID: "binary_sensor.car_connected",
    CONF_POWER_LIMIT_ENTITY_ID: "number.charger_power_limit",
    CONF_THRESHOLD_ENTITY_ID: "sensor.threshold_price",
}

MOCK_OPTIONS = {
    CONF_PRICE_UNIT: "cent",
    CONF_EMERGENCY_SOC: 20.0,
    CONF_BOOST_SOC: 40.0,
    CONF_BATTERY_CAPACITY_KWH: 80.0,
    CONF_CHARGE_POWER_KW: 10.0,
    CONF_CHARGING_EFFICIENCY: 1.0,
    CONF_POWER_LIMIT_SCALE: 1.0,
}


def load_forecast(name: str) -> list[dict[str, object]]:
    """Load a captured forecast attribute payload."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def mock_entry() -> MockConfigEntry:
    """A configured Car Charging Scheduler entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Car Charging Scheduler",
        data=dict(MOCK_DATA),
        options=dict(MOCK_OPTIONS),
        version=1,
    )
