"""The shipped Markdown card stays aligned with the mode sensor UI contract."""

from pathlib import Path

import yaml

CARD = Path(__file__).parent.parent / "docs" / "markdown-card.yaml"


def test_markdown_card_references_current_entity_and_attributes() -> None:
    card = yaml.safe_load(CARD.read_text(encoding="utf-8"))
    assert card["type"] == "markdown"
    assert card["title"]
    content = card["content"]
    for token in (
        "sensor.car_charging_scheduler_mode",
        "slots",
        "target_soc",
        "target_soc_stale",
        "unavailable_inputs",
        "planned_cost_eur",
        "shortfall_kwh",
        "price_unit",
        "current_price",
        "threshold_price",
        "soc",
        "start",
        "end",
        "price",
        "energy_kwh",
        "cost_eur",
        "phase",
        "unplugged",
        "idle",
        "emergency",
        "boost",
        "normal",
    ):
        assert token in content
    assert "{% for slot in slots %}" in content
