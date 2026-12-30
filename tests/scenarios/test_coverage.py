"""The golden scenarios together cover the household types mimirheim supports.

These tests look at which scenarios exist, not at their outcome. They fail when
a new device type or strategy has no scenario, or when a scenario is removed.
"""

from pathlib import Path

from mimirheim.config.schema import MimirheimConfig
from tests.golden import load_scenario

SCENARIOS = [path.parent for path in Path(__file__).parent.glob("*/input.json")]
STRATEGIES = {"minimize_cost", "minimize_consumption", "balanced"}

# The fields of the config that map a device name to a device.
DEVICE_TYPES = {
    name
    for name, field in MimirheimConfig.model_fields.items()
    if str(field.annotation).startswith("dict[")
}


def test_every_device_type_has_a_scenario() -> None:
    used = {
        device_type
        for path in SCENARIOS
        for device_type in DEVICE_TYPES
        if getattr(load_scenario(path)[1], device_type)
    }
    assert used == DEVICE_TYPES
    assert "batteries" in DEVICE_TYPES


def test_every_strategy_has_a_scenario() -> None:
    assert {load_scenario(path)[0].strategy for path in SCENARIOS} == STRATEGIES


def test_a_scenario_has_two_devices_of_one_type() -> None:
    assert any(
        len(getattr(load_scenario(path)[1], device_type)) > 1
        for path in SCENARIOS
        for device_type in DEVICE_TYPES
    )


def test_every_scenario_says_what_it_protects(scenario_dir: Path) -> None:
    lines = (scenario_dir / "config.yaml").read_text().splitlines()
    assert lines[0].startswith("# Protects: ")
