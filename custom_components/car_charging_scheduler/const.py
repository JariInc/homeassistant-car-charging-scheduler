"""Constants for the Car Charging Scheduler integration."""

from enum import StrEnum
from zoneinfo import ZoneInfo

DOMAIN = "car_charging_scheduler"
TIME_ZONE = "Europe/Helsinki"
HELSINKI = ZoneInfo(TIME_ZONE)
NAME = "Car Charging Scheduler"


class Mode(StrEnum):
    """Charging decision modes; the values double as sensor state and translation keys."""

    UNPLUGGED = "unplugged"
    IDLE = "idle"
    EMERGENCY = "emergency"
    BOOST = "boost"
    NORMAL = "normal"


MODES = tuple(mode.value for mode in Mode)

# Entity wiring lives in entry.data; tunable behaviour lives in entry.options.
CONF_PRICE_ENTITY_ID = "price_entity_id"
CONF_PRICE_ATTRIBUTE = "price_attribute"
CONF_SOC_ENTITY_ID = "soc_entity_id"
CONF_TARGET_SOC_ENTITY_ID = "target_soc_entity_id"
CONF_CONNECTED_ENTITY_ID = "connected_entity_id"
CONF_POWER_LIMIT_ENTITY_ID = "charger_power_limit_entity_id"
CONF_THRESHOLD_ENTITY_ID = "threshold_price_entity_id"
DATA_KEYS = (
    CONF_PRICE_ENTITY_ID,
    CONF_PRICE_ATTRIBUTE,
    CONF_SOC_ENTITY_ID,
    CONF_TARGET_SOC_ENTITY_ID,
    CONF_CONNECTED_ENTITY_ID,
    CONF_POWER_LIMIT_ENTITY_ID,
    CONF_THRESHOLD_ENTITY_ID,
)

CONF_PRICE_UNIT = "price_unit"
CONF_EMERGENCY_SOC = "emergency_soc"
CONF_BOOST_SOC = "boost_soc"
CONF_BATTERY_CAPACITY_KWH = "battery_capacity_kwh"
CONF_CHARGE_POWER_KW = "charge_power_kw"
CONF_CHARGING_EFFICIENCY = "charging_efficiency"
CONF_POWER_LIMIT_SCALE = "power_limit_scale"
OPTION_KEYS = (
    CONF_PRICE_UNIT,
    CONF_EMERGENCY_SOC,
    CONF_BOOST_SOC,
    CONF_BATTERY_CAPACITY_KWH,
    CONF_CHARGE_POWER_KW,
    CONF_CHARGING_EFFICIENCY,
    CONF_POWER_LIMIT_SCALE,
)

DEFAULT_PRICE_ENTITY_ID = "sensor.nordpool_predict_fi_price"
DEFAULT_PRICE_ATTRIBUTE = "forecast"

PRICE_UNIT_EUR = "eur"
PRICE_UNIT_CENT = "cent"
PRICE_UNITS = (PRICE_UNIT_EUR, PRICE_UNIT_CENT)
DEFAULT_PRICE_UNIT = PRICE_UNIT_CENT

DEFAULT_EMERGENCY_SOC = 20.0
DEFAULT_BOOST_SOC = 40.0
DEFAULT_CHARGING_EFFICIENCY = 0.9
DEFAULT_POWER_LIMIT_SCALE = 1.0

HORIZON_HOURS = 48
