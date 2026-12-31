"""Config flow and options flow for Car Charging Scheduler."""

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util
import probatio

from .const import (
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
    DATA_KEYS,
    DEFAULT_BOOST_SOC,
    DEFAULT_CHARGING_EFFICIENCY,
    DEFAULT_EMERGENCY_SOC,
    DEFAULT_POWER_LIMIT_SCALE,
    DEFAULT_PRICE_ATTRIBUTE,
    DEFAULT_PRICE_ENTITY_ID,
    DEFAULT_PRICE_UNIT,
    DOMAIN,
    OPTION_KEYS,
    PRICE_UNITS,
)
from .coordinator import CarChargingSchedulerConfigEntry
from .prices import finite_float, parse_prices

_NUMERIC_DOMAINS = ("sensor", "number", "input_number")


def _price_attribute_error(
    hass: HomeAssistant, entity_id: Any, attribute: str, price_unit: str
) -> str | None:
    if not attribute.strip():
        return "price_attribute_missing"
    state = hass.states.get(str(entity_id)) if entity_id else None
    if state is None or state.state in ("unknown", "unavailable"):
        return None
    if attribute not in state.attributes:
        return None
    parsed = parse_prices(state.attributes[attribute], price_unit, dt_util.utcnow())
    if parsed.issues & {"invalid_attribute", "malformed_rows"}:
        return "price_attribute_invalid"
    return None


def _numeric_entity_error(
    hass: HomeAssistant, entity_id: Any, domains: tuple[str, ...]
) -> str | None:
    if not entity_id:
        return "entity_not_found"
    entity = str(entity_id)
    state = hass.states.get(entity)
    if state is None or entity.split(".", 1)[0] not in domains:
        return "entity_not_found"
    if (
        state.state not in ("unknown", "unavailable")
        and finite_float(state.state) is None
    ):
        return "entity_not_numeric"
    return None


def _required_entity_error(
    hass: HomeAssistant, entity_id: Any, domains: tuple[str, ...], error: str
) -> str | None:
    if not entity_id:
        return error
    entity = str(entity_id)
    state = hass.states.get(entity)
    if state is None or entity.split(".", 1)[0] not in domains:
        return error
    return None


def _settings_error(user_input: Mapping[str, Any]) -> dict[str, str]:
    emergency = float(user_input[CONF_EMERGENCY_SOC])
    boost = float(user_input[CONF_BOOST_SOC])
    if not (0 <= emergency <= 100 and 0 <= boost <= 100 and emergency <= boost):
        return {CONF_BOOST_SOC: "soc_levels_invalid"}
    capacity = float(user_input[CONF_BATTERY_CAPACITY_KWH])
    power = float(user_input[CONF_CHARGE_POWER_KW])
    efficiency = float(user_input[CONF_CHARGING_EFFICIENCY])
    scale = float(user_input[CONF_POWER_LIMIT_SCALE])
    if not (capacity > 0 and power > 0 and 0 < efficiency <= 1 and scale > 0):
        return {CONF_BATTERY_CAPACITY_KWH: "battery_values_invalid"}
    return {}


def _select(
    options: list[str], key: str
) -> selector.Selector[selector.SelectSelectorConfig]:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[{"value": option, "label": option} for option in options],
            translation_key=key,
        )
    )


def _entity_selector(
    domains: tuple[str, ...],
) -> selector.Selector[selector.EntitySelectorConfig]:
    return selector.EntitySelector(selector.EntitySelectorConfig(domain=list(domains)))


def _data_schema(defaults: Mapping[str, Any]) -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(
                CONF_PRICE_ENTITY_ID,
                description={
                    "suggested_value": defaults.get(
                        CONF_PRICE_ENTITY_ID, DEFAULT_PRICE_ENTITY_ID
                    )
                },
            ): _entity_selector(("sensor",)),
            probatio.Required(
                CONF_PRICE_ATTRIBUTE,
                default=defaults.get(CONF_PRICE_ATTRIBUTE, DEFAULT_PRICE_ATTRIBUTE),
            ): selector.TextSelector(),
            probatio.Required(
                CONF_SOC_ENTITY_ID,
                description=(
                    {"suggested_value": defaults.get(CONF_SOC_ENTITY_ID)}
                    if defaults.get(CONF_SOC_ENTITY_ID) is not None
                    else None
                ),
            ): _entity_selector(_NUMERIC_DOMAINS),
            probatio.Required(
                CONF_TARGET_SOC_ENTITY_ID,
                description=(
                    {"suggested_value": defaults.get(CONF_TARGET_SOC_ENTITY_ID)}
                    if defaults.get(CONF_TARGET_SOC_ENTITY_ID) is not None
                    else None
                ),
            ): _entity_selector(_NUMERIC_DOMAINS),
            probatio.Required(
                CONF_CONNECTED_ENTITY_ID,
                description=(
                    {"suggested_value": defaults.get(CONF_CONNECTED_ENTITY_ID)}
                    if defaults.get(CONF_CONNECTED_ENTITY_ID) is not None
                    else None
                ),
            ): _entity_selector(("binary_sensor", "input_boolean")),
            probatio.Required(
                CONF_POWER_LIMIT_ENTITY_ID,
                description=(
                    {"suggested_value": defaults.get(CONF_POWER_LIMIT_ENTITY_ID)}
                    if defaults.get(CONF_POWER_LIMIT_ENTITY_ID) is not None
                    else None
                ),
            ): _entity_selector(("number",)),
            probatio.Required(
                CONF_THRESHOLD_ENTITY_ID,
                description=(
                    {"suggested_value": defaults.get(CONF_THRESHOLD_ENTITY_ID)}
                    if defaults.get(CONF_THRESHOLD_ENTITY_ID) is not None
                    else None
                ),
            ): _entity_selector(_NUMERIC_DOMAINS),
        }
    )


def _options_schema(defaults: Mapping[str, Any]) -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(
                CONF_PRICE_UNIT,
                default=defaults.get(CONF_PRICE_UNIT, DEFAULT_PRICE_UNIT),
            ): _select(list(PRICE_UNITS), CONF_PRICE_UNIT),
            probatio.Required(
                CONF_EMERGENCY_SOC,
                default=defaults.get(CONF_EMERGENCY_SOC, DEFAULT_EMERGENCY_SOC),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=100,
                    step=1,
                    unit_of_measurement="%",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            probatio.Required(
                CONF_BOOST_SOC,
                default=defaults.get(CONF_BOOST_SOC, DEFAULT_BOOST_SOC),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=100,
                    step=1,
                    unit_of_measurement="%",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            probatio.Required(
                CONF_BATTERY_CAPACITY_KWH,
                description=(
                    {"suggested_value": defaults.get(CONF_BATTERY_CAPACITY_KWH)}
                    if defaults.get(CONF_BATTERY_CAPACITY_KWH) is not None
                    else None
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.1,
                    max=500,
                    step=0.1,
                    unit_of_measurement="kWh",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            probatio.Required(
                CONF_CHARGE_POWER_KW,
                description=(
                    {"suggested_value": defaults.get(CONF_CHARGE_POWER_KW)}
                    if defaults.get(CONF_CHARGE_POWER_KW) is not None
                    else None
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.1,
                    max=100,
                    step=0.1,
                    unit_of_measurement="kW",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            probatio.Required(
                CONF_CHARGING_EFFICIENCY,
                default=defaults.get(
                    CONF_CHARGING_EFFICIENCY, DEFAULT_CHARGING_EFFICIENCY
                ),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.01,
                    max=1,
                    step=0.01,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            probatio.Required(
                CONF_POWER_LIMIT_SCALE,
                default=defaults.get(CONF_POWER_LIMIT_SCALE, DEFAULT_POWER_LIMIT_SCALE),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.01,
                    max=100,
                    step=0.01,
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
        }
    )


def _merged_schema(defaults: Mapping[str, Any]) -> probatio.Schema:
    return probatio.Schema(
        {**_data_schema(defaults).schema, **_options_schema(defaults).schema}
    )


def _full_error(hass: HomeAssistant, user_input: Mapping[str, Any]) -> dict[str, str]:
    price_entity = user_input.get(CONF_PRICE_ENTITY_ID)
    if not price_entity:
        errors = {CONF_PRICE_ENTITY_ID: "entity_not_found"}
    else:
        entity = str(price_entity)
        state = hass.states.get(entity)
        if state is None or not entity.startswith("sensor."):
            errors = {CONF_PRICE_ENTITY_ID: "entity_not_found"}
        else:
            errors = {}
    if not errors:
        if (
            error := _price_attribute_error(
                hass,
                price_entity,
                str(user_input.get(CONF_PRICE_ATTRIBUTE, "")),
                str(user_input.get(CONF_PRICE_UNIT, DEFAULT_PRICE_UNIT)),
            )
        ) is not None:
            errors[CONF_PRICE_ATTRIBUTE] = error
    if not errors:
        for key in (CONF_SOC_ENTITY_ID, CONF_TARGET_SOC_ENTITY_ID):
            if (
                error := _numeric_entity_error(
                    hass, user_input.get(key), _NUMERIC_DOMAINS
                )
            ) is not None:
                errors[key] = error
        if (
            not errors
            and (
                error := _numeric_entity_error(
                    hass, user_input.get(CONF_THRESHOLD_ENTITY_ID), _NUMERIC_DOMAINS
                )
            )
            is not None
        ):
            errors[CONF_THRESHOLD_ENTITY_ID] = (
                "threshold_required" if error == "entity_not_found" else error
            )
        if (
            not errors
            and (
                error := _required_entity_error(
                    hass,
                    user_input.get(CONF_CONNECTED_ENTITY_ID),
                    ("binary_sensor", "input_boolean"),
                    "connected_entity_required",
                )
            )
            is not None
        ):
            errors[CONF_CONNECTED_ENTITY_ID] = error
        if (
            not errors
            and (
                error := _required_entity_error(
                    hass,
                    user_input.get(CONF_POWER_LIMIT_ENTITY_ID),
                    ("number",),
                    "power_limit_entity_required",
                )
            )
            is not None
        ):
            errors[CONF_POWER_LIMIT_ENTITY_ID] = error
    if not errors:
        errors = _settings_error(user_input)
    return errors


class CarChargingSchedulerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the Car Charging Scheduler setup flow."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the single setup form."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _full_error(self.hass, user_input)
            if not errors:
                return self.async_create_entry(
                    title="Car Charging Scheduler",
                    data={
                        key: user_input[key] for key in DATA_KEYS if key in user_input
                    },
                    options={
                        key: user_input[key] for key in OPTION_KEYS if key in user_input
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=_merged_schema(user_input or {}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: CarChargingSchedulerConfigEntry,
    ) -> OptionsFlow:
        """Create the options flow."""
        return CarChargingSchedulerOptionsFlow(config_entry)


class CarChargingSchedulerOptionsFlow(OptionsFlow):
    """Edit the tunable options; saving reloads the entry."""

    def __init__(self, config_entry: CarChargingSchedulerConfigEntry) -> None:
        """Keep the entry to read current options from."""
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the options form."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _settings_error(user_input)
            if not errors:
                return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(
                user_input if user_input is not None else self._entry.options
            ),
            errors=errors,
        )
