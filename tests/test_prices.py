"""Pure parser tests for the Nordpool Predict FI forecast attribute."""

from datetime import UTC, datetime, timedelta

from custom_components.car_charging_scheduler.prices import (
    PriceSlot,
    finite_float,
    parse_prices,
    price_to_eur,
)
from tests.conftest import load_forecast

T0 = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


def row(hour: int, value: object, *, base: datetime = T0) -> dict[str, object]:
    return {
        "timestamp": (base + timedelta(hours=hour)).isoformat(),
        "value": value,
    }


def test_finite_float_accepts_finite_numbers_and_numeric_strings() -> None:
    assert finite_float(3) == 3.0
    assert finite_float(3.5) == 3.5
    assert finite_float("4.25") == 4.25
    assert finite_float(True) is None
    assert finite_float(False) is None
    assert finite_float(None) is None
    assert finite_float([1]) is None
    assert finite_float("abc") is None
    assert finite_float("nan") is None
    assert finite_float("inf") is None
    assert finite_float(10**400) is None


def test_price_to_eur_scales_cents_and_leaves_euros() -> None:
    assert price_to_eur(5.0, "cent") == 0.05
    assert price_to_eur(0.05, "eur") == 0.05


def test_missing_and_invalid_attributes_are_non_fatal() -> None:
    missing = parse_prices(None, "cent", T0)
    assert missing.slots == ()
    assert missing.current_price is None
    assert missing.issues == {"missing_attribute"}

    invalid = parse_prices({"forecast": []}, "cent", T0)
    assert invalid.slots == ()
    assert invalid.issues == {"invalid_attribute"}


def test_malformed_rows_are_skipped_and_reported_once() -> None:
    payload: list[object] = [
        [],
        {"timestamp": 123, "value": 1},
        {"timestamp": "not-a-date", "value": 1},
        {"timestamp": "2026-12-31T12:00:00", "value": 1},  # naive
        {"timestamp": T0.isoformat(), "value": "bad"},
        {"timestamp": T0.isoformat(), "value": True},
        row(0, 5.0),
    ]
    parsed = parse_prices(payload, "cent", T0)
    assert len(parsed.slots) == 1
    assert parsed.slots[0] == PriceSlot(T0, T0 + timedelta(hours=1), 0.05)
    assert parsed.current_price == 0.05
    assert parsed.issues == {"malformed_rows"}


def test_rows_are_deduplicated_sorted_and_converted() -> None:
    payload = [
        row(2, 30.0),
        row(0, 10.0),
        row(1, 20.0),
        row(1, 25.0),  # later duplicate wins
    ]
    parsed = parse_prices(payload, "cent", T0)
    assert [slot.start for slot in parsed.slots] == [
        T0,
        T0 + timedelta(hours=1),
        T0 + timedelta(hours=2),
    ]
    assert [slot.price for slot in parsed.slots] == [0.10, 0.25, 0.30]
    assert parsed.slots[0].end == T0 + timedelta(hours=1)
    assert parsed.slots[1].end == T0 + timedelta(hours=2)
    assert parsed.slots[2].end == T0 + timedelta(hours=3)
    assert parsed.current_price == 0.10


def test_final_row_inherits_previous_duration_and_single_row_falls_back_to_hour() -> (
    None
):
    gaps = [row(0, 10.0), row(1, 20.0), row(4, 30.0)]
    parsed = parse_prices(gaps, "cent", T0)
    assert parsed.slots[-1].start == T0 + timedelta(hours=4)
    assert parsed.slots[-1].end == T0 + timedelta(hours=7)

    single = parse_prices([row(0, 10.0)], "eur", T0)
    assert single.slots[0] == PriceSlot(T0, T0 + timedelta(hours=1), 10.0)


def test_slots_are_clipped_to_current_moment_and_48h_horizon() -> None:
    payload = [row(-1, 10.0), row(0, 20.0), row(1, 30.0), row(3, 40.0)]
    now = T0 + timedelta(minutes=30)
    parsed = parse_prices(payload, "cent", now, horizon=timedelta(hours=2))
    assert parsed.current_price == 0.20
    assert [(slot.start, slot.end) for slot in parsed.slots] == [
        (now, T0 + timedelta(hours=1)),
        (T0 + timedelta(hours=1), T0 + timedelta(hours=2, minutes=30)),
    ]
    # Rows wholly outside the clipped window are dropped.
    assert all(slot.start < now + timedelta(hours=2) for slot in parsed.slots)


def test_payload_starting_in_the_future_has_no_current_price() -> None:
    parsed = parse_prices([row(2, 10.0)], "cent", T0)
    assert parsed.current_price is None
    assert parsed.slots[0].start == T0 + timedelta(hours=2)


def test_captured_forecast_payloads_parse() -> None:
    payload = load_forecast("forecast-2026-12-31.json")
    parsed = parse_prices(payload, "cent", T0)
    assert parsed.slots
    assert parsed.current_price is not None
    assert not parsed.issues
    assert parsed.slots[0].start == T0
    assert parsed.slots[-1].end <= T0 + timedelta(hours=48)

    dst_payload = load_forecast("forecast-2026-03-29.json")
    dst_now = datetime(2026, 3, 29, 0, 30, tzinfo=UTC)
    dst = parse_prices(dst_payload, "cent", dst_now)
    assert dst.current_price is not None
    assert dst.slots
    assert dst.slots[0].start == dst_now
