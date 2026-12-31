"""Coordinator: 60 s tick, live entity reads, target retention, planning and actuation."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any, TypedDict

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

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
    DEFAULT_BOOST_SOC,
    DEFAULT_CHARGING_EFFICIENCY,
    DEFAULT_EMERGENCY_SOC,
    DEFAULT_POWER_LIMIT_SCALE,
    DEFAULT_PRICE_ATTRIBUTE,
    DEFAULT_PRICE_UNIT,
    DOMAIN,
)
from .controller import CommandRecord, async_apply
from .planner import ChargingDecision, PlanSlot, decide
from .prices import ParsedPrices, finite_float, parse_prices, price_to_eur

_LOGGER = logging.getLogger(__name__)

_TARGET_STORE_VERSION = 1
_SAVE_DELAY_SECONDS = 15
_REFRESH_INTERVAL = timedelta(seconds=60)

_PRICE_ISSUE_MESSAGES = {
    "missing_attribute": "Price input %s.%s is missing its attribute; normal/boost charging paused",
    "invalid_attribute": "Price input %s.%s is not a list; normal/boost charging paused",
    "malformed_rows": "Price input %s.%s has malformed rows; invalid rows skipped",
}
_TARGET_WARNING_KEYS = (
    "target_soc_stale",
    "target_soc_unavailable",
    "target_soc_invalid",
)


class _StoredTarget(TypedDict):
    target_soc: float | None


@dataclass(frozen=True, slots=True)
class ChargingData:
    """Result set published to the entities after each tick."""

    mode: str | None
    desired_charging: bool
    desired_power_limit_value: float
    connected: bool | None
    soc: float | None
    target_soc: float | None
    target_soc_stale: bool
    energy_needed_kwh: float | None
    current_price: float | None
    threshold_price: float | None
    price_unit: str
    plan_available: bool
    unavailable_inputs: tuple[str, ...]
    shortfall_kwh: float
    planned_cost_eur: float | None
    slots: tuple[PlanSlot, ...]
    updated: datetime
    power_limit_entity_id: str
    power_limit_value: float | None
    last_command: CommandRecord | None
    last_command_error: str | None


@dataclass(frozen=True, slots=True)
class CarChargingSchedulerRuntimeData:
    """`entry.runtime_data`."""

    coordinator: CarChargingSchedulerCoordinator


CarChargingSchedulerConfigEntry = ConfigEntry[CarChargingSchedulerRuntimeData]


def target_store(hass: HomeAssistant, entry_id: str) -> Store[_StoredTarget]:
    """Where the last valid target SoC is persisted; deleted with the entry."""
    return Store(hass, _TARGET_STORE_VERSION, f"{DOMAIN}_{entry_id}_target")


def _numeric_state(hass: HomeAssistant, entity_id: str) -> float | None:
    state = hass.states.get(entity_id)
    if state is None or state.state in ("unknown", "unavailable"):
        return None
    return finite_float(state.state)


def _option_float(options: Mapping[str, Any], key: str, default: float) -> float:
    return float(options.get(key, default))


class CarChargingSchedulerCoordinator(DataUpdateCoordinator[ChargingData]):
    """Evaluate the charging schedule and drive the power-limit number every 60 s."""

    def __init__(
        self, hass: HomeAssistant, entry: CarChargingSchedulerConfigEntry
    ) -> None:
        """Read the entry wiring and configure the 60 s coordinator."""
        self.entry = entry
        self._price_entity_id = str(entry.data[CONF_PRICE_ENTITY_ID])
        self._price_attribute = str(
            entry.data.get(CONF_PRICE_ATTRIBUTE, DEFAULT_PRICE_ATTRIBUTE)
        )
        self._soc_entity_id = str(entry.data[CONF_SOC_ENTITY_ID])
        self._target_soc_entity_id = str(entry.data[CONF_TARGET_SOC_ENTITY_ID])
        self._connected_entity_id = str(entry.data[CONF_CONNECTED_ENTITY_ID])
        self._power_limit_entity_id = str(entry.data[CONF_POWER_LIMIT_ENTITY_ID])
        self._threshold_entity_id = str(entry.data[CONF_THRESHOLD_ENTITY_ID])
        self._store = target_store(hass, entry.entry_id)
        self._loaded = False
        self._target_retained: float | None = None
        self._warned: set[str] = set()
        self._last_command: CommandRecord | None = None
        self._last_command_error: str | None = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=_REFRESH_INTERVAL,
        )

    async def async_load(self) -> None:
        """Restore the retained target SoC before the first refresh."""
        if self._loaded:
            return
        self._loaded = True
        stored = await self._store.async_load()
        if stored is None:
            return
        raw = stored.get("target_soc") if isinstance(stored, dict) else None
        value = finite_float(raw)
        if value is None or not 0 <= value <= 100:
            _LOGGER.warning("Ignoring malformed stored target SoC: %s", stored)
            return
        self._target_retained = value

    async def async_flush(self) -> None:
        """Write a pending target save on unload."""
        if self._target_retained is not None:
            await self._store.async_save(self._state())

    def _state(self) -> _StoredTarget:
        return {"target_soc": self._target_retained}

    def _warn_once(self, key: str, message: str, *args: object) -> None:
        if key in self._warned:
            return
        self._warned.add(key)
        _LOGGER.warning(message, *args)

    def _debug_once(self, key: str, message: str, *args: object) -> None:
        if key in self._warned:
            return
        self._warned.add(key)
        _LOGGER.debug(message, *args)

    def _sync_warning(
        self, active: bool, key: str, message: str, *args: object
    ) -> None:
        if active:
            self._warn_once(key, message, *args)
        else:
            self._warned.discard(key)

    def _sync_target_warnings(
        self,
        target_kind: str,
        target_stale: bool,
        connected: bool | None,
    ) -> None:
        if target_kind == "valid":
            for key in _TARGET_WARNING_KEYS:
                self._warned.discard(key)
            return
        if connected is not True:
            return
        if target_kind == "unavailable" and target_stale:
            self._warned.discard("target_soc_unavailable")
            self._warned.discard("target_soc_invalid")
            self._debug_once(
                "target_soc_stale",
                "Target SoC entity %s is unavailable; using retained target %.1f%%",
                self._target_soc_entity_id,
                self._target_retained,
            )
        elif target_kind == "unavailable":
            self._warned.discard("target_soc_stale")
            self._warned.discard("target_soc_invalid")
            self._sync_warning(
                True,
                "target_soc_unavailable",
                "Target SoC entity %s is unavailable and no retained target exists; charging paused",
                self._target_soc_entity_id,
            )
        else:
            self._warned.discard("target_soc_stale")
            self._warned.discard("target_soc_unavailable")
            self._sync_warning(
                True,
                "target_soc_invalid",
                "Target SoC entity %s has an invalid value; charging paused",
                self._target_soc_entity_id,
            )

    def _sync_input_warnings(self, unavailable: set[str]) -> None:
        price_label = f"{self._price_entity_id}.{self._price_attribute}"
        self._sync_warning(
            "connected" in unavailable,
            "input:connected",
            "Connected entity %s is unavailable; charging paused",
            self._connected_entity_id,
        )
        self._sync_warning(
            "soc" in unavailable,
            "input:soc",
            "Current SoC entity %s is unavailable or invalid; charging paused",
            self._soc_entity_id,
        )
        self._sync_warning(
            "price" in unavailable,
            "input:price",
            "Price input %s has no usable slots; normal/boost charging paused",
            price_label,
        )
        self._sync_warning(
            "threshold_price" in unavailable,
            "input:threshold_price",
            "Threshold price entity %s is unavailable or invalid; boost charging paused",
            self._threshold_entity_id,
        )
        self._sync_warning(
            "power_limit" in unavailable,
            "input:power_limit",
            "Power limit entity %s is unavailable; charging commands skipped",
            self._power_limit_entity_id,
        )

    def _update_target(self, connected: bool | None) -> tuple[float | None, bool, str]:
        """Read target, update the retained value when valid, and sync target warnings."""
        state = self.hass.states.get(self._target_soc_entity_id)
        raw_state = None if state is None else state.state
        if raw_state is None or raw_state in ("unknown", "unavailable"):
            target_kind = "unavailable"
            effective = self._target_retained
            stale = effective is not None
        else:
            numeric = finite_float(raw_state)
            if numeric is not None and 0 <= numeric <= 100:
                target_kind = "valid"
                effective = numeric
                stale = False
                if self._target_retained != numeric:
                    self._target_retained = numeric
                    self._store.async_delay_save(self._state, _SAVE_DELAY_SECONDS)
            else:
                target_kind = "invalid"
                effective = None
                stale = False
        self._sync_target_warnings(target_kind, stale, connected)
        return effective, stale, target_kind

    async def _async_update_data(self) -> ChargingData:
        now = dt_util.utcnow()
        price_unit = str(self.entry.options.get(CONF_PRICE_UNIT, DEFAULT_PRICE_UNIT))

        connected_state = self.hass.states.get(self._connected_entity_id)
        if connected_state is None:
            connected: bool | None = None
        elif connected_state.state == "on":
            connected = True
        elif connected_state.state == "off":
            connected = False
        else:
            connected = None

        soc = _numeric_state(self.hass, self._soc_entity_id)
        if soc is not None and not 0 <= soc <= 100:
            soc = None

        threshold_raw = _numeric_state(self.hass, self._threshold_entity_id)
        threshold_price = (
            None if threshold_raw is None else price_to_eur(threshold_raw, price_unit)
        )

        price_state = self.hass.states.get(self._price_entity_id)
        if price_state is None or price_state.state in ("unknown", "unavailable"):
            attribute_value: object = None
        else:
            attribute_value = price_state.attributes.get(self._price_attribute)
        parsed = parse_prices(attribute_value, price_unit, now)
        self._sync_price_issues(parsed, connected)

        target_soc, target_stale, _target_kind = self._update_target(connected)

        emergency_soc = _option_float(
            self.entry.options, CONF_EMERGENCY_SOC, DEFAULT_EMERGENCY_SOC
        )
        boost_soc = _option_float(self.entry.options, CONF_BOOST_SOC, DEFAULT_BOOST_SOC)
        capacity_kwh = _option_float(self.entry.options, CONF_BATTERY_CAPACITY_KWH, 0.0)
        charge_power_kw = _option_float(self.entry.options, CONF_CHARGE_POWER_KW, 0.0)
        efficiency = _option_float(
            self.entry.options, CONF_CHARGING_EFFICIENCY, DEFAULT_CHARGING_EFFICIENCY
        )
        power_limit_scale = _option_float(
            self.entry.options, CONF_POWER_LIMIT_SCALE, DEFAULT_POWER_LIMIT_SCALE
        )

        decision: ChargingDecision = decide(
            now=now,
            soc=soc,
            target_soc=target_soc,
            target_soc_stale=target_stale,
            connected=connected,
            emergency_soc=emergency_soc,
            boost_soc=boost_soc,
            capacity_kwh=capacity_kwh,
            charge_power_kw=charge_power_kw,
            efficiency=efficiency,
            power_limit_scale=power_limit_scale,
            price_slots=parsed.slots,
            current_price=parsed.current_price,
            threshold_price=threshold_price,
        )

        power_limit_value = _numeric_state(self.hass, self._power_limit_entity_id)
        unavailable = set(decision.unavailable_inputs)
        if power_limit_value is None:
            unavailable.add("power_limit")
        unavailable_inputs = tuple(sorted(unavailable))
        self._sync_input_warnings(unavailable)

        result = await async_apply(
            self.hass,
            self._power_limit_entity_id,
            power_limit_value,
            decision.desired_power_limit_value,
        )
        updated = dt_util.now()
        if result.attempted and result.value is not None:
            self._last_command = CommandRecord(updated, result.value)
        if result.service_failed:
            self._last_command_error = result.error
            self._warn_once(
                "command_failed",
                "Setting power limit %s to %s W failed: %s",
                self._power_limit_entity_id,
                decision.desired_power_limit_value,
                result.error,
            )
        elif result.error is not None:
            self._last_command_error = result.error
            self._warned.discard("command_failed")
        else:
            self._last_command_error = None
            self._warned.discard("command_failed")

        return ChargingData(
            mode=decision.mode,
            desired_charging=decision.desired_charging,
            desired_power_limit_value=decision.desired_power_limit_value,
            connected=connected,
            soc=soc,
            target_soc=target_soc,
            target_soc_stale=target_stale,
            energy_needed_kwh=decision.energy_needed_kwh,
            current_price=parsed.current_price,
            threshold_price=threshold_price,
            price_unit=price_unit,
            plan_available=decision.plan_available,
            unavailable_inputs=unavailable_inputs,
            shortfall_kwh=decision.shortfall_kwh,
            planned_cost_eur=decision.planned_cost_eur,
            slots=decision.slots,
            updated=updated,
            power_limit_entity_id=self._power_limit_entity_id,
            power_limit_value=power_limit_value,
            last_command=self._last_command,
            last_command_error=self._last_command_error,
        )

    def _sync_price_issues(self, parsed: ParsedPrices, connected: bool | None) -> None:
        for issue, message in _PRICE_ISSUE_MESSAGES.items():
            active = connected is True and issue in parsed.issues
            self._sync_warning(
                active,
                f"price_issue:{issue}",
                message,
                self._price_entity_id,
                self._price_attribute,
            )
