"""Pure planner tests: mode precedence, energy math and cheapest-slot selection."""

from datetime import UTC, datetime, timedelta
import json

import pytest

from custom_components.car_charging_scheduler.const import Mode
from custom_components.car_charging_scheduler.planner import PriceSlot, decide
from custom_components.car_charging_scheduler.prices import parse_prices
from tests.conftest import FIXTURES, load_forecast

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


def price_slot(hour: float, price: float, duration: float = 1.0) -> PriceSlot:
    start = NOW + timedelta(hours=hour)
    return PriceSlot(start, start + timedelta(hours=duration), price)


def run(**overrides: object):
    params: dict[str, object] = {
        "now": NOW,
        "soc": 50.0,
        "target_soc": 80.0,
        "target_soc_stale": False,
        "connected": True,
        "emergency_soc": 20.0,
        "boost_soc": 40.0,
        "capacity_kwh": 80.0,
        "charge_power_kw": 10.0,
        "efficiency": 1.0,
        "power_limit_scale": 1.0,
        "price_slots": (price_slot(0, 0.10), price_slot(1, 0.50)),
        "current_price": 0.10,
        "threshold_price": 0.20,
    }
    params.update(overrides)
    return decide(**params)  # type: ignore[arg-type]


def test_unplugged_short_circuits_and_reports_connected_issue() -> None:
    off = run(connected=False, soc=None, target_soc=None)
    assert off.mode == Mode.UNPLUGGED
    assert off.desired_charging is False
    assert off.desired_power_limit_value == 0.0
    assert off.plan_available is False
    assert off.unavailable_inputs == ()

    unavailable = run(connected=None)
    assert unavailable.mode == Mode.UNPLUGGED
    assert unavailable.unavailable_inputs == ("connected",)


def test_invalid_soc_or_target_returns_unknown_and_zero() -> None:
    for overrides, expected in (
        ({"soc": None}, ("soc",)),
        ({"soc": 101.0}, ("soc",)),
        ({"target_soc": None}, ("target_soc",)),
        ({"target_soc": -1.0}, ("target_soc",)),
        ({"soc": None, "target_soc": None}, ("soc", "target_soc")),
        (
            {"soc": None, "target_soc": None, "target_soc_stale": True},
            ("soc", "target_soc"),
        ),
    ):
        result = run(**overrides)
        assert result.mode is None
        assert result.desired_charging is False
        assert result.energy_needed_kwh is None
        assert result.plan_available is False
        assert result.unavailable_inputs == expected


def test_idle_when_target_is_reached() -> None:
    result = run(soc=80.0, target_soc=80.0, target_soc_stale=True)
    assert result.mode == Mode.IDLE
    assert result.desired_charging is False
    assert result.energy_needed_kwh == 0.0
    assert result.plan_available is True
    assert result.unavailable_inputs == ("target_soc",)


def test_emergency_charges_regardless_of_price_and_caps_current_slot() -> None:
    result = run(
        soc=10.0,
        target_soc=80.0,
        efficiency=0.9,
        charge_power_kw=11.0,
        power_limit_scale=3.0,
        price_slots=(price_slot(0, 0.10, duration=1.0),),
        current_price=0.10,
    )
    assert result.mode == Mode.EMERGENCY
    assert result.desired_charging is True
    assert result.desired_power_limit_value == 33000.0
    # 10% of 80 kWh = 8 kWh into battery, /0.9 grid energy; capped by 1 h at 11 kW = 11 kWh.
    assert result.energy_needed_kwh == pytest.approx(70.0 * 80.0 / 100.0 / 0.9)
    assert len(result.slots) == 1
    assert result.slots[0].phase == Mode.EMERGENCY
    assert result.slots[0].energy_kwh == pytest.approx(8.0 / 0.9)
    assert result.slots[0].cost_eur == pytest.approx(0.10 * (8.0 / 0.9))
    assert result.planned_cost_eur == result.slots[0].cost_eur
    assert result.plan_available is True


def test_emergency_without_price_data_still_charges() -> None:
    result = run(
        soc=10.0,
        price_slots=(),
        current_price=None,
        threshold_price=None,
    )
    assert result.mode == Mode.EMERGENCY
    assert result.desired_charging is True
    assert result.slots == ()
    assert result.planned_cost_eur is None
    assert result.plan_available is True
    assert result.unavailable_inputs == ()


def test_boost_charges_only_below_threshold_and_caps_to_boost_boundary() -> None:
    result = run(
        soc=30.0,
        target_soc=80.0,
        boost_soc=40.0,
        threshold_price=0.20,
        price_slots=(price_slot(0, 0.10, duration=1.0),),
        current_price=0.10,
    )
    assert result.mode == Mode.BOOST
    assert result.desired_charging is True
    assert result.desired_power_limit_value == 10000.0
    # 10% of 80 kWh = 8 kWh battery; at eta=1, 1 h at 10 kW can deliver it.
    assert result.slots[0].phase == Mode.BOOST
    assert result.slots[0].energy_kwh == 8.0
    assert result.planned_cost_eur == 0.80

    equal = run(
        soc=30.0,
        threshold_price=0.10,
        current_price=0.10,
        price_slots=(price_slot(0, 0.10),),
    )
    assert equal.mode == Mode.BOOST
    assert equal.desired_charging is False
    assert equal.slots == ()
    assert equal.plan_available is True


def test_boost_target_below_boost_level_uses_target_boundary() -> None:
    result = run(
        soc=30.0,
        target_soc=35.0,
        boost_soc=40.0,
        threshold_price=0.20,
        current_price=0.10,
        price_slots=(price_slot(0, 0.10, duration=1.0),),
    )
    assert result.mode == Mode.BOOST
    assert result.slots[0].energy_kwh == 4.0  # 5% of 80 kWh


def test_boost_missing_inputs_are_reported_and_disable_charging() -> None:
    missing_price = run(soc=30.0, current_price=None, threshold_price=0.2)
    assert missing_price.desired_charging is False
    assert missing_price.plan_available is False
    assert missing_price.unavailable_inputs == ("price",)

    missing_threshold = run(soc=30.0, current_price=0.1, threshold_price=None)
    assert missing_threshold.desired_charging is False
    assert missing_threshold.plan_available is False
    assert missing_threshold.unavailable_inputs == ("threshold_price",)

    both = run(soc=30.0, current_price=None, threshold_price=None)
    assert both.unavailable_inputs == ("price", "threshold_price")

    no_slot = run(soc=30.0, price_slots=(), current_price=0.1, threshold_price=0.2)
    assert no_slot.desired_charging is True
    assert no_slot.slots == ()
    assert no_slot.planned_cost_eur is None
    assert no_slot.plan_available is True


def test_normal_plan_picks_cheapest_slots_caps_last_and_prefers_earlier_ties() -> None:
    result = run(
        soc=50.0,
        target_soc=80.0,
        price_slots=(
            price_slot(0, 0.30),
            price_slot(1, 0.10),
            price_slot(2, 0.20),
            price_slot(3, 0.50),
        ),
        current_price=0.30,
    )
    assert result.mode == Mode.NORMAL
    assert (
        result.desired_charging is True
    )  # current slot is selected for its last 4 kWh
    # Needed 24 kWh (30% of 80); cheapest slots 1,2 and 4 kWh from slot 0.
    assert [slot.start.hour for slot in result.slots] == [12, 13, 14]
    assert [slot.energy_kwh for slot in result.slots] == [4.0, 10.0, 10.0]
    assert result.planned_cost_eur == pytest.approx(0.30 * 4 + 0.10 * 10 + 0.20 * 10)
    assert result.shortfall_kwh == 0.0
    assert result.unavailable_inputs == ()

    # Equal prices: earlier slot wins when only one is needed.
    tie = run(
        soc=67.5,  # 12.5% of 80 = 10 kWh needed
        target_soc=80.0,
        price_slots=(price_slot(1, 0.10), price_slot(2, 0.10)),
        current_price=0.10,
    )
    assert [slot.start.hour for slot in tie.slots] == [13]
    assert tie.desired_charging is False  # current slot is not selected
    assert tie.desired_power_limit_value == 0.0


def test_normal_without_price_data_and_shortfall() -> None:
    no_prices = run(soc=50.0, price_slots=(), current_price=None)
    assert no_prices.mode == Mode.NORMAL
    assert no_prices.desired_charging is False
    assert no_prices.plan_available is False
    assert no_prices.shortfall_kwh == 24.0
    assert no_prices.unavailable_inputs == ("price",)

    short = run(
        soc=50.0,
        target_soc=80.0,
        price_slots=(price_slot(0, 0.10, duration=1.0),),
        current_price=0.10,
    )
    assert short.plan_available is True
    assert short.desired_charging is True
    assert len(short.slots) == 1
    assert short.shortfall_kwh == 14.0  # 24 needed - 10 delivered


def test_normal_uses_efficiency_for_grid_energy_and_cost() -> None:
    result = run(
        soc=50.0,
        target_soc=60.0,  # 8 kWh battery needed, /0.9 = 8.888... grid kWh
        efficiency=0.9,
        price_slots=(price_slot(0, 0.10),),
        current_price=0.10,
    )
    assert result.energy_needed_kwh == pytest.approx(8.0 / 0.9)
    assert result.slots[0].energy_kwh == pytest.approx(8.0 / 0.9)
    assert result.slots[0].cost_eur == pytest.approx(0.10 * 8.0 / 0.9)


def test_captured_payload_matches_expected_plan() -> None:
    fixture = json.loads(
        (FIXTURES / "forecast-2026-12-31.expected.json").read_text(encoding="utf-8")
    )
    scenario = fixture["scenario"]
    expected = fixture["expected"]
    now = datetime.fromisoformat(scenario["now"])
    parsed = parse_prices(load_forecast("forecast-2026-12-31.json"), "cent", now)
    result = decide(
        now=now,
        soc=scenario["soc"],
        target_soc=scenario["target_soc"],
        target_soc_stale=False,
        connected=True,
        emergency_soc=scenario["emergency_soc"],
        boost_soc=scenario["boost_soc"],
        capacity_kwh=scenario["capacity_kwh"],
        charge_power_kw=scenario["charge_power_kw"],
        efficiency=scenario["efficiency"],
        power_limit_scale=scenario["power_limit_scale"],
        price_slots=parsed.slots,
        current_price=parsed.current_price,
        threshold_price=scenario["threshold_price_eur"],
    )
    assert result.mode == expected["mode"]
    assert result.desired_charging is expected["desired_charging"]
    assert result.desired_power_limit_value == pytest.approx(
        expected["desired_power_limit_value"]
    )
    assert result.planned_cost_eur == pytest.approx(expected["planned_cost_eur"])
    assert result.shortfall_kwh == pytest.approx(expected["shortfall_kwh"])
    assert result.energy_needed_kwh == pytest.approx(expected["energy_needed_kwh"])
    assert len(result.slots) == len(expected["slots"])
    for slot, expected_slot in zip(result.slots, expected["slots"], strict=True):
        assert slot.start.isoformat() == expected_slot["start"]
        assert slot.end.isoformat() == expected_slot["end"]
        assert slot.price == pytest.approx(expected_slot["price"])
        assert slot.energy_kwh == pytest.approx(expected_slot["energy_kwh"])
        assert slot.cost_eur == pytest.approx(expected_slot["cost_eur"])
        assert slot.phase == expected_slot["phase"]


def test_negative_price_is_selected_first() -> None:
    result = run(
        soc=50.0,
        target_soc=60.0,  # 8 kWh needed
        price_slots=(price_slot(0, 0.50), price_slot(1, -0.05)),
        current_price=0.50,
    )
    assert [slot.start.hour for slot in result.slots] == [13]
    assert result.slots[0].price == -0.05
    assert result.slots[0].energy_kwh == 8.0
    assert result.desired_charging is False
    assert result.planned_cost_eur < 0
