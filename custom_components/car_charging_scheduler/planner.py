"""Pure charging decision planner: mode selection and 48-hour cheapest-slot planning.

No Home Assistant imports and no I/O. The coordinator feeds live states and prices in and
publishes the resulting ``ChargingDecision``.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from .const import Mode
from .prices import PriceSlot

# Re-export the pure price slot datatype shipped by prices.py.
__all__ = ["ChargingDecision", "PlanSlot", "PriceSlot", "decide"]


@dataclass(frozen=True, slots=True)
class PlanSlot:
    """One reported charging slot, with grid energy (kWh) and EUR cost."""

    start: datetime
    end: datetime
    price: float
    energy_kwh: float
    cost_eur: float
    phase: str


@dataclass(frozen=True, slots=True)
class ChargingDecision:
    """The complete pure decision for one 60 s tick."""

    mode: str | None
    desired_charging: bool
    desired_power_limit_value: float
    slots: tuple[PlanSlot, ...]
    planned_cost_eur: float | None
    shortfall_kwh: float
    energy_needed_kwh: float | None
    plan_available: bool
    unavailable_inputs: tuple[str, ...]


def _watts(charge_power_kw: float, power_limit_scale: float) -> float:
    return float(round(charge_power_kw * 1000 * power_limit_scale))


def _battery_needed(delta_soc: float, capacity_kwh: float) -> float:
    return max(0.0, delta_soc) * capacity_kwh / 100


def _grid_needed(delta_soc: float, capacity_kwh: float, efficiency: float) -> float:
    return _battery_needed(delta_soc, capacity_kwh) / efficiency


def _issues(target_soc_stale: bool, *inputs: str) -> tuple[str, ...]:
    issues = set(inputs)
    if target_soc_stale:
        issues.add("target_soc")
    return tuple(sorted(issues))


def decide(
    *,
    now: datetime,
    soc: float | None,
    target_soc: float | None,
    target_soc_stale: bool,
    connected: bool | None,
    emergency_soc: float,
    boost_soc: float,
    capacity_kwh: float,
    charge_power_kw: float,
    efficiency: float,
    power_limit_scale: float,
    price_slots: Sequence[PriceSlot],
    current_price: float | None,
    threshold_price: float | None,
) -> ChargingDecision:
    """Choose the mode and desired power limit for this tick."""
    charging_watts = _watts(charge_power_kw, power_limit_scale)
    zero = 0.0

    if connected is not True:
        return ChargingDecision(
            mode=Mode.UNPLUGGED.value,
            desired_charging=False,
            desired_power_limit_value=zero,
            slots=(),
            planned_cost_eur=None,
            shortfall_kwh=0.0,
            energy_needed_kwh=None,
            plan_available=False,
            unavailable_inputs=("connected",) if connected is None else (),
        )

    soc_invalid = soc is None or not 0 <= soc <= 100
    target_invalid = target_soc is None or not 0 <= target_soc <= 100
    if soc_invalid or target_invalid:
        return ChargingDecision(
            mode=None,
            desired_charging=False,
            desired_power_limit_value=zero,
            slots=(),
            planned_cost_eur=None,
            shortfall_kwh=0.0,
            energy_needed_kwh=None,
            plan_available=False,
            unavailable_inputs=_issues(
                target_soc_stale,
                *(("soc",) if soc_invalid else ()),
                *(("target_soc",) if target_invalid else ()),
            ),
        )

    assert soc is not None and target_soc is not None
    stale_target_issue = target_soc_stale
    current_slot = next(
        (slot for slot in price_slots if slot.start <= now < slot.end), None
    )
    energy_needed = _grid_needed(target_soc - soc, capacity_kwh, efficiency)

    if soc >= target_soc:
        return ChargingDecision(
            mode=Mode.IDLE.value,
            desired_charging=False,
            desired_power_limit_value=zero,
            slots=(),
            planned_cost_eur=None,
            shortfall_kwh=0.0,
            energy_needed_kwh=0.0,
            plan_available=True,
            unavailable_inputs=_issues(stale_target_issue),
        )

    emergency_boundary = min(emergency_soc, target_soc)
    boost_boundary = min(boost_soc, target_soc)

    if soc < emergency_boundary:
        slots: tuple[PlanSlot, ...] = ()
        planned_cost: float | None = None
        if current_slot is not None and current_price is not None:
            remaining_hours = (
                current_slot.end - max(now, current_slot.start)
            ).total_seconds() / 3600
            grid_available = charge_power_kw * remaining_hours
            grid_needed = _grid_needed(
                emergency_boundary - soc, capacity_kwh, efficiency
            )
            grid_used = min(grid_available, grid_needed)
            slot = PlanSlot(
                max(current_slot.start, now),
                current_slot.end,
                current_price,
                grid_used,
                current_price * grid_used,
                Mode.EMERGENCY.value,
            )
            slots = (slot,)
            planned_cost = slot.cost_eur
        return ChargingDecision(
            mode=Mode.EMERGENCY.value,
            desired_charging=True,
            desired_power_limit_value=charging_watts,
            slots=slots,
            planned_cost_eur=planned_cost,
            shortfall_kwh=0.0,
            energy_needed_kwh=energy_needed,
            plan_available=True,
            unavailable_inputs=_issues(stale_target_issue),
        )

    if soc < boost_boundary:
        price_missing = current_price is None
        threshold_missing = threshold_price is None
        plan_available = not (price_missing or threshold_missing)
        desired = (
            not price_missing
            and not threshold_missing
            and current_price < threshold_price
        )
        slots = ()
        planned_cost = None
        if desired and current_slot is not None and current_price is not None:
            remaining_hours = (
                current_slot.end - max(now, current_slot.start)
            ).total_seconds() / 3600
            grid_available = charge_power_kw * remaining_hours
            grid_needed = _grid_needed(boost_boundary - soc, capacity_kwh, efficiency)
            grid_used = min(grid_available, grid_needed)
            slot = PlanSlot(
                max(current_slot.start, now),
                current_slot.end,
                current_price,
                grid_used,
                current_price * grid_used,
                Mode.BOOST.value,
            )
            slots = (slot,)
            planned_cost = slot.cost_eur
        return ChargingDecision(
            mode=Mode.BOOST.value,
            desired_charging=desired,
            desired_power_limit_value=charging_watts if desired else zero,
            slots=slots,
            planned_cost_eur=planned_cost,
            shortfall_kwh=0.0,
            energy_needed_kwh=energy_needed,
            plan_available=plan_available,
            unavailable_inputs=_issues(
                stale_target_issue,
                *(("price",) if price_missing else ()),
                *(("threshold_price",) if threshold_missing else ()),
            ),
        )

    # Normal charging: cheapest slots over the clipped 48-hour price window.
    if not price_slots:
        return ChargingDecision(
            mode=Mode.NORMAL.value,
            desired_charging=False,
            desired_power_limit_value=zero,
            slots=(),
            planned_cost_eur=None,
            shortfall_kwh=_battery_needed(target_soc - soc, capacity_kwh),
            energy_needed_kwh=energy_needed,
            plan_available=False,
            unavailable_inputs=_issues(stale_target_issue, "price"),
        )

    remaining_batt = _battery_needed(target_soc - soc, capacity_kwh)
    selected: list[PlanSlot] = []
    total_cost = 0.0
    for slot in sorted(price_slots, key=lambda item: (item.price, item.start)):
        if remaining_batt <= 0:
            break
        duration_hours = (slot.end - max(slot.start, now)).total_seconds() / 3600
        batt_available = efficiency * charge_power_kw * duration_hours
        batt_used = min(batt_available, remaining_batt)
        grid_used = batt_used / efficiency
        cost = slot.price * grid_used
        selected.append(
            PlanSlot(
                max(slot.start, now),
                slot.end,
                slot.price,
                grid_used,
                cost,
                Mode.NORMAL.value,
            )
        )
        remaining_batt -= batt_used
        total_cost += cost

    slots = tuple(sorted(selected, key=lambda item: item.start))
    desired = any(slot.start <= now < slot.end for slot in selected)
    return ChargingDecision(
        mode=Mode.NORMAL.value,
        desired_charging=desired,
        desired_power_limit_value=charging_watts if desired else zero,
        slots=slots,
        planned_cost_eur=total_cost if slots else None,
        shortfall_kwh=max(0.0, remaining_batt),
        energy_needed_kwh=energy_needed,
        plan_available=True,
        unavailable_inputs=_issues(stale_target_issue),
    )
