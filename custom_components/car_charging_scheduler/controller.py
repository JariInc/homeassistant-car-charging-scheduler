"""Power-limit number actuator.

Compares the desired watts value with the number entity's current numeric state and calls
``number.set_value`` only when they differ. Service errors are returned to the coordinator,
which records and logs them once per failure while the next 60 s tick retries naturally.
"""

from dataclasses import dataclass
from datetime import datetime

from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

NUMBER_SERVICE = "set_value"


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Outcome of one actuator attempt."""

    attempted: bool
    value: float | None
    error: str | None
    service_failed: bool


@dataclass(frozen=True, slots=True)
class CommandRecord:
    """The last successful or attempted power-limit command."""

    at: datetime
    value: float


async def async_apply(
    hass: HomeAssistant,
    entity_id: str,
    current_value: float | None,
    desired_watts: float,
) -> CommandResult:
    """Set the power-limit entity to `desired_watts` when its state differs."""
    if current_value is None:
        return CommandResult(
            attempted=False,
            value=None,
            error=f"{entity_id} is unavailable",
            service_failed=False,
        )
    if current_value == desired_watts:
        return CommandResult(
            attempted=False, value=None, error=None, service_failed=False
        )
    try:
        await hass.services.async_call(
            "number",
            NUMBER_SERVICE,
            {ATTR_ENTITY_ID: entity_id, "value": desired_watts},
            blocking=True,
        )
    except (HomeAssistantError, TimeoutError) as err:
        return CommandResult(
            attempted=True,
            value=desired_watts,
            error=f"{entity_id}: {err}",
            service_failed=True,
        )
    return CommandResult(
        attempted=True, value=desired_watts, error=None, service_failed=False
    )
