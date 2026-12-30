"""Validate the solved and the idle version of every golden scenario.

The golden files say that the schedule has not changed. These tests say that it
is allowed. The rules are in ``tests/validator``. Control authority is assigned
first, as in the solve loop, so the schedules are what would be published.
"""

from pathlib import Path

import pytest
import yaml

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle
from tests.validator import Case, assert_valid
from tests.validator_support import arbitrated, idle_version, solve


@pytest.fixture
def solved(scenario_dir: Path) -> Case:
    """Solve one golden scenario."""
    config = MimirheimConfig.model_validate(yaml.safe_load((scenario_dir / "config.yaml").read_text()))
    return solve(config, SolveBundle.model_validate_json((scenario_dir / "input.json").read_text()))


def test_solved_scenario_is_valid(solved: Case) -> None:
    assert_valid(arbitrated(solved))


def test_idle_scenario_is_valid(solved: Case) -> None:
    assert_valid(arbitrated(idle_version(solved)))
