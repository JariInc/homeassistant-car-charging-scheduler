"""Pure parser for the Nordpool Predict FI ``forecast`` price attribute.

No Home Assistant imports: the parser turns ``{timestamp, value}`` rows into sorted,
48-hour-clipped ``PriceSlot`` objects in EUR/kWh and reports parse issues for the
coordinator to log once per cause.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import math

from .const import HORIZON_HOURS, PRICE_UNIT_CENT

PRICE_HORIZON = timedelta(hours=HORIZON_HOURS)
_FALLBACK_SLOT = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class PriceSlot:
    """One hourly price slot, UTC-aware, in EUR/kWh, clipped to the planning horizon."""

    start: datetime
    end: datetime
    price: float


@dataclass(frozen=True, slots=True)
class ParsedPrices:
    """Parsed price slots plus the current price and non-fatal parse issues."""

    slots: tuple[PriceSlot, ...]
    current_price: float | None
    issues: frozenset[str]


def finite_float(value: object) -> float | None:
    """Convert a number or numeric string to a finite float; reject booleans and NaN/Inf."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except OverflowError, ValueError:
        return None
    return number if math.isfinite(number) else None


def price_to_eur(value: float, price_unit: str) -> float:
    """Convert a configured-unit price to EUR/kWh (cent / 100, eur unchanged)."""
    return value / 100 if price_unit == PRICE_UNIT_CENT else value


def _parse_rows(attribute: object) -> tuple[list[tuple[datetime, float]], set[str]]:
    """Parse raw rows into ``(utc_timestamp, value_as_given)`` pairs and issue names."""
    issues: set[str] = set()
    if attribute is None:
        return [], {"missing_attribute"}
    if not isinstance(attribute, list):
        return [], {"invalid_attribute"}

    rows: list[tuple[datetime, float]] = []
    for row in attribute:
        if not isinstance(row, Mapping):
            issues.add("malformed_rows")
            continue
        raw_timestamp = row.get("timestamp")
        if not isinstance(raw_timestamp, str):
            issues.add("malformed_rows")
            continue
        try:
            moment = datetime.fromisoformat(raw_timestamp)
        except ValueError:
            issues.add("malformed_rows")
            continue
        if moment.tzinfo is None:
            issues.add("malformed_rows")
            continue
        value = finite_float(row.get("value"))
        if value is None:
            issues.add("malformed_rows")
            continue
        rows.append((moment.astimezone(UTC), value))
    return rows, issues


def _raw_slots(rows: list[tuple[datetime, float]], price_unit: str) -> list[PriceSlot]:
    """Deduplicate/sort rows and derive slot ends (next start, or inherited final duration)."""
    # Later rows win for duplicate timestamps.
    by_timestamp = dict(rows)

    points = sorted(by_timestamp.items())
    slots: list[PriceSlot] = []
    for index, (start, value) in enumerate(points):
        if len(points) == 1:
            end = start + _FALLBACK_SLOT
        elif index + 1 < len(points):
            end = points[index + 1][0]
        else:
            end = start + (start - points[index - 1][0])
        slots.append(PriceSlot(start, end, price_to_eur(value, price_unit)))
    return slots


def parse_prices(
    attribute: object,
    price_unit: str,
    now: datetime,
    horizon: timedelta = PRICE_HORIZON,
) -> ParsedPrices:
    """Parse one forecast attribute snapshot for the 48-hour window starting at `now`."""
    rows, issues = _parse_rows(attribute)
    raw_slots = _raw_slots(rows, price_unit)
    now_utc = now.astimezone(UTC)
    horizon_end = now_utc + horizon

    current_price: float | None = None
    for slot in raw_slots:
        if slot.start <= now_utc < slot.end:
            current_price = slot.price
            break

    clipped: list[PriceSlot] = []
    for slot in raw_slots:
        start = max(slot.start, now_utc)
        end = min(slot.end, horizon_end)
        if start < end:
            clipped.append(PriceSlot(start, end, slot.price))

    return ParsedPrices(
        slots=tuple(clipped),
        current_price=current_price,
        issues=frozenset(issues),
    )
