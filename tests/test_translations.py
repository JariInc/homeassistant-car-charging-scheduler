"""Keep strings.json and shipped locales complete and aligned."""

import json
from pathlib import Path
from typing import Any

import pytest

COMPONENT = (
    Path(__file__).parent.parent / "custom_components" / "car_charging_scheduler"
)


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _keys(data: Any, prefix: str = "") -> set[str]:
    if not isinstance(data, dict):
        return {prefix}
    return {key for k, v in data.items() for key in _keys(v, f"{prefix}{k}.")}


STRINGS = _load(COMPONENT / "strings.json")
LOCALES = sorted((COMPONENT / "translations").glob("*.json"))


def test_english_translation_matches_strings() -> None:
    assert _load(COMPONENT / "translations" / "en.json") == STRINGS


@pytest.mark.parametrize("path", LOCALES, ids=lambda path: path.stem)
def test_locale_has_every_string(path: Path) -> None:
    missing = _keys(STRINGS) - _keys(_load(path))
    assert not missing


def test_options_flow_steps_and_errors_live_under_options() -> None:
    assert "init" not in STRINGS["config"]["step"]
    init = STRINGS["options"]["step"]["init"]
    assert init["title"] and init["data"]
    assert set(STRINGS["options"]["error"]) == {
        "soc_levels_invalid",
        "battery_values_invalid",
    }
    assert set(STRINGS["config"]["error"]) == {
        "entity_not_found",
        "entity_not_numeric",
        "price_attribute_missing",
        "price_attribute_invalid",
        "power_limit_entity_required",
        "connected_entity_required",
        "threshold_required",
        "soc_levels_invalid",
        "battery_values_invalid",
    }
