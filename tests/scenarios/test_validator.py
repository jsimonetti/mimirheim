"""Validate the published and the idle version of every golden scenario.

The golden files say that the outcome has not changed. These tests say that the
schedule is allowed. The rules are in ``tests/validator``. The schedules went
through the steps of the solve loop, so they are what would be published.
"""

from dataclasses import replace
from pathlib import Path

from tests.golden import solved_scenario
from tests.validator import assert_valid
from tests.validator_support import arbitrated, idle_version


def test_published_scenario_is_valid(scenario_dir: Path) -> None:
    assert_valid(solved_scenario(scenario_dir))


def test_idle_scenario_is_valid(scenario_dir: Path) -> None:
    case = solved_scenario(scenario_dir)
    assert case.solved is not None
    assert_valid(arbitrated(idle_version(replace(case, result=case.solved))))
