"""Config flow and options flow tests plus validation helpers."""

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.car_charging_scheduler.config_flow import (
    _full_error,
    _numeric_entity_error,
    _price_attribute_error,
    _required_entity_error,
    _settings_error,
)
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
from tests.conftest import MOCK_DATA, MOCK_OPTIONS
from tests.test_coordinator import (
    CONNECTED,
    POWER,
    PRICE,
    SOC,
    TARGET,
    THRESHOLD,
    forecast,
)

USER_INPUT = {**MOCK_DATA, **MOCK_OPTIONS}


def set_entities(hass, **overrides) -> None:
    defaults = {
        PRICE: ("5.0", {"forecast": forecast()}),
        SOC: ("50", {}),
        TARGET: ("80", {}),
        CONNECTED: ("off", {}),
        POWER: ("0", {}),
        THRESHOLD: ("20", {}),
    }
    defaults.update(overrides)
    for entity_id, (state, attributes) in defaults.items():
        hass.states.async_set(entity_id, state, attributes)


async def start_flow(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def test_form_creates_entry(hass) -> None:
    set_entities(hass)
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Car Charging Scheduler"
    assert result["data"] == MOCK_DATA
    assert result["options"] == MOCK_OPTIONS
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.data[CONF_PRICE_ENTITY_ID] == PRICE


async def test_form_accepts_unknown_and_unavailable_source_entities(hass) -> None:
    set_entities(
        hass,
        **{
            PRICE: ("unavailable", {}),
            SOC: ("unknown", {}),
            TARGET: ("unavailable", {}),
            THRESHOLD: ("unknown", {}),
        },
    )
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY

    # Missing price attribute is also accepted fail-safe; unknown entity states
    # don't trigger numeric errors.
    set_entities(hass, **{PRICE: ("5.0", {})})
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_form_reports_field_errors(hass) -> None:
    set_entities(hass)
    hass.states.async_set(PRICE, "5.0", {"forecast": forecast()})

    # Missing price entity.
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_PRICE_ENTITY_ID: "sensor.missing"}
    )
    assert result["errors"] == {CONF_PRICE_ENTITY_ID: "entity_not_found"}

    # Blank attribute.
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_PRICE_ATTRIBUTE: "  "}
    )
    assert result["errors"] == {CONF_PRICE_ATTRIBUTE: "price_attribute_missing"}

    # Invalid attribute shape.
    hass.states.async_set(PRICE, "5.0", {"forecast": "not-a-list"})
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["errors"] == {CONF_PRICE_ATTRIBUTE: "price_attribute_invalid"}

    # Malformed rows also fail validation.
    hass.states.async_set(
        PRICE, "5.0", {"forecast": [{"timestamp": "bad", "value": 1}]}
    )
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["errors"] == {CONF_PRICE_ATTRIBUTE: "price_attribute_invalid"}
    hass.states.async_set(PRICE, "5.0", {"forecast": forecast()})

    # SoC entity missing and non-numeric.
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_SOC_ENTITY_ID: "sensor.missing"}
    )
    assert result["errors"] == {CONF_SOC_ENTITY_ID: "entity_not_found"}
    hass.states.async_set(SOC, "bad")
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["errors"] == {CONF_SOC_ENTITY_ID: "entity_not_numeric"}
    hass.states.async_set(SOC, "50")

    # Target entity missing.
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, CONF_TARGET_SOC_ENTITY_ID: "sensor.missing"}
    )
    assert result["errors"] == {CONF_TARGET_SOC_ENTITY_ID: "entity_not_found"}

    # Threshold missing and non-numeric.
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_THRESHOLD_ENTITY_ID: "sensor.missing"},
    )
    assert result["errors"] == {CONF_THRESHOLD_ENTITY_ID: "threshold_required"}
    hass.states.async_set(THRESHOLD, "bad")
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["errors"] == {CONF_THRESHOLD_ENTITY_ID: "entity_not_numeric"}
    hass.states.async_set(THRESHOLD, "20")

    # Connected and power-limit entity missing.
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_CONNECTED_ENTITY_ID: "binary_sensor.missing"},
    )
    assert result["errors"] == {CONF_CONNECTED_ENTITY_ID: "connected_entity_required"}
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_POWER_LIMIT_ENTITY_ID: "number.missing"},
    )
    assert result["errors"] == {
        CONF_POWER_LIMIT_ENTITY_ID: "power_limit_entity_required"
    }

    # Settings errors.
    result = await start_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**USER_INPUT, CONF_EMERGENCY_SOC: 50, CONF_BOOST_SOC: 40},
    )
    assert result["errors"] == {CONF_BOOST_SOC: "soc_levels_invalid"}


def test_validation_helpers_cover_domain_and_edge_cases(hass) -> None:
    set_entities(hass)
    hass.states.async_set("sensor.connected", "on")
    hass.states.async_set("sensor.charger_limit", "10")
    hass.states.async_set(SOC, "not-number")

    assert _numeric_entity_error(hass, None, ("sensor",)) == "entity_not_found"
    assert _numeric_entity_error(hass, PRICE, ("number",)) == "entity_not_found"
    assert _numeric_entity_error(hass, SOC, ("sensor",)) == "entity_not_numeric"
    assert _numeric_entity_error(hass, PRICE, ("sensor",)) is None
    assert (
        _required_entity_error(
            hass, None, ("binary_sensor", "input_boolean"), "connected_entity_required"
        )
        == "connected_entity_required"
    )
    assert (
        _required_entity_error(
            hass, CONNECTED, ("sensor",), "connected_entity_required"
        )
        == "connected_entity_required"
    )
    assert (
        _required_entity_error(
            hass,
            CONNECTED,
            ("binary_sensor", "input_boolean"),
            "connected_entity_required",
        )
        is None
    )

    assert _price_attribute_error(hass, PRICE, " ", "cent") == "price_attribute_missing"
    hass.states.async_set(PRICE, "unavailable", {})
    assert _price_attribute_error(hass, PRICE, "forecast", "cent") is None
    hass.states.async_set(PRICE, "5.0", {})
    assert _price_attribute_error(hass, PRICE, "forecast", "cent") is None
    hass.states.async_set(
        PRICE, "5.0", {"forecast": [{"timestamp": "bad", "value": 1}]}
    )
    assert (
        _price_attribute_error(hass, PRICE, "forecast", "cent")
        == "price_attribute_invalid"
    )
    hass.states.async_set(PRICE, "5.0", {"forecast": forecast()})
    assert _price_attribute_error(hass, PRICE, "forecast", "eur") is None

    assert _full_error(hass, {}) == {CONF_PRICE_ENTITY_ID: "entity_not_found"}
    assert _full_error(
        hass,
        {**USER_INPUT, CONF_PRICE_ENTITY_ID: "binary_sensor.car_connected"},
    ) == {CONF_PRICE_ENTITY_ID: "entity_not_found"}
    assert _full_error(
        hass,
        {
            **USER_INPUT,
            CONF_SOC_ENTITY_ID: "binary_sensor.car_connected",
            CONF_PRICE_ENTITY_ID: PRICE,
        },
    ) == {CONF_SOC_ENTITY_ID: "entity_not_found"}
    assert _full_error(
        hass,
        {
            **USER_INPUT,
            CONF_CONNECTED_ENTITY_ID: CONNECTED,
            CONF_POWER_LIMIT_ENTITY_ID: POWER,
            CONF_SOC_ENTITY_ID: SOC,
        },
    ) == {CONF_SOC_ENTITY_ID: "entity_not_numeric"}
    hass.states.async_set(SOC, "50")
    assert _full_error(
        hass,
        {
            **USER_INPUT,
            CONF_CONNECTED_ENTITY_ID: CONNECTED,
            CONF_POWER_LIMIT_ENTITY_ID: "sensor.charger_limit",
        },
    ) == {CONF_POWER_LIMIT_ENTITY_ID: "power_limit_entity_required"}
    assert (
        _full_error(
            hass,
            {
                **USER_INPUT,
                CONF_CONNECTED_ENTITY_ID: CONNECTED,
                CONF_POWER_LIMIT_ENTITY_ID: POWER,
            },
        )
        == {}
    )

    assert _settings_error(
        {
            CONF_EMERGENCY_SOC: 20,
            CONF_BOOST_SOC: 40,
            CONF_BATTERY_CAPACITY_KWH: 0,
            CONF_CHARGE_POWER_KW: 10,
            CONF_CHARGING_EFFICIENCY: 0.9,
            CONF_POWER_LIMIT_SCALE: 1,
        }
    ) == {CONF_BATTERY_CAPACITY_KWH: "battery_values_invalid"}
    assert _settings_error(
        {
            CONF_EMERGENCY_SOC: 20,
            CONF_BOOST_SOC: 40,
            CONF_BATTERY_CAPACITY_KWH: 80,
            CONF_CHARGE_POWER_KW: 10,
            CONF_CHARGING_EFFICIENCY: 1.1,
            CONF_POWER_LIMIT_SCALE: 1,
        }
    ) == {CONF_BATTERY_CAPACITY_KWH: "battery_values_invalid"}
    assert _settings_error(
        {
            CONF_EMERGENCY_SOC: 20,
            CONF_BOOST_SOC: 40,
            CONF_BATTERY_CAPACITY_KWH: 80,
            CONF_CHARGE_POWER_KW: 0,
            CONF_CHARGING_EFFICIENCY: 0.9,
            CONF_POWER_LIMIT_SCALE: 1,
        }
    ) == {CONF_BATTERY_CAPACITY_KWH: "battery_values_invalid"}
    assert _settings_error(
        {
            CONF_EMERGENCY_SOC: 20,
            CONF_BOOST_SOC: 40,
            CONF_BATTERY_CAPACITY_KWH: 80,
            CONF_CHARGE_POWER_KW: 10,
            CONF_CHARGING_EFFICIENCY: 0.9,
            CONF_POWER_LIMIT_SCALE: 0,
        }
    ) == {CONF_BATTERY_CAPACITY_KWH: "battery_values_invalid"}


async def test_options_flow_creates_valid_entry_and_reports_errors(
    hass, mock_entry
) -> None:
    mock_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(mock_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**MOCK_OPTIONS, CONF_PRICE_UNIT: "eur"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_PRICE_UNIT] == "eur"

    result = await hass.config_entries.options.async_init(mock_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**MOCK_OPTIONS, CONF_EMERGENCY_SOC: 50, CONF_BOOST_SOC: 40},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_BOOST_SOC: "soc_levels_invalid"}

    result = await hass.config_entries.options.async_init(mock_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            **MOCK_OPTIONS,
            CONF_BATTERY_CAPACITY_KWH: 80,
            CONF_CHARGE_POWER_KW: 10,
            CONF_CHARGING_EFFICIENCY: 0.9,
            CONF_POWER_LIMIT_SCALE: 1,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
