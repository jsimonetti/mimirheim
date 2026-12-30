"""Unit tests for ``tests/golden.py``, which compares golden scenarios.

They show which differences a golden accepts and which it reports.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from mimirheim.core.bundle import SolveResult
from tests.golden import Outcome, differences, run_scenario, update_golden
from tests.validator import Case, assert_valid
from tests.validator_support import arbitrated, bundle, household, schedule

SCENARIO = Path(__file__).parents[1] / "scenarios" / "high_price_spread"


def _plan(discharge_step: int, *, price: float = 0.25, objective: float = 1.0) -> Case:
    """Return a two-step plan in which the battery covers the 1 kW load in one step.

    Prices are equal, so both choices of ``discharge_step`` cost the same.
    """
    battery_kw = [1.0 if t == discharge_step else 0.0 for t in range(2)]
    soc = [2.0 - 0.25 * sum(battery_kw[: t + 1]) for t in range(2)]
    segments = [{"power_max_kw": 3.0, "efficiency": 1.0}]
    config = household(
        batteries={
            "bat": {
                "capacity_kwh": 4.0,
                "charge_segments": segments,
                "discharge_segments": segments,
                "capabilities": {"zero_exchange": True},
            }
        },
        static_loads={"house": {}},
    )
    inputs = bundle(2, load=1.0, prices=price, battery_inputs={"bat": {"soc_kwh": 2.0}})
    result = schedule(
        [1.0 - kw for kw in battery_kw],
        {"bat": ("battery", battery_kw, soc), "house": ("static_load", [-1.0, -1.0], None)},
        objective_value=objective,
    )
    return arbitrated(Case(config=config, bundle=inputs, result=result))


def _with_flag(case: Case, values: list[bool | None]) -> Case:
    """Return ``case`` with the zero-exchange flag of the battery set per step."""
    result = SolveResult.model_validate(case.result.model_dump())
    for step, value in zip(result.schedule, values, strict=True):
        step.devices["bat"].zero_exchange_active = value
    return Case(config=case.config, bundle=case.bundle, result=result)


def test_swapping_two_equal_cost_steps_makes_no_difference() -> None:
    first, second = _plan(0), _plan(1)
    # The plans do differ, in power and in the flag that follows it.
    flags = [[s.devices["bat"].zero_exchange_active for s in c.result.schedule] for c in (first, second)]
    assert flags == [[True, False], [False, True]]

    assert differences(Outcome.of(first), Outcome.of(second)) == []


def test_a_cost_error_is_reported() -> None:
    """The same plan and objective, but every kWh costs one cent more."""
    found = differences(Outcome.of(_plan(0)), Outcome.of(_plan(0, price=0.26)))

    assert [line.split()[0] for line in found] == ["naive_cost_eur", "net_cost_eur"]


@pytest.mark.parametrize("wrong", [[False, False], [True, True], [None, None], [True, None]])
def test_a_flag_error_is_reported(wrong: list[bool | None]) -> None:
    """The flag is on in one step of two. It must not be stuck or missing."""
    found = differences(Outcome.of(_plan(0)), Outcome.of(_with_flag(_plan(0), wrong)))

    assert len(found) == 1
    assert found[0].startswith("flags bat.zero_exchange_active")


@pytest.mark.parametrize(("objective", "accepted"), [(1.004, True), (0.996, True), (1.006, False), (0.994, False)])
def test_the_objective_may_differ_by_the_solver_gap(objective: float, accepted: bool) -> None:
    found = differences(Outcome.of(_plan(0)), Outcome.of(_plan(0, objective=objective)))

    assert (found == []) is accepted


def test_a_status_error_is_reported() -> None:
    golden = Outcome.of(_plan(0))

    assert differences(golden, golden.model_copy(update={"solve_status": "feasible"})) == [
        "solve_status is 'feasible', golden has 'optimal'"
    ]


@pytest.fixture
def scenario(tmp_path: Path) -> Path:
    """A copy of a golden scenario that a test may change."""
    return Path(shutil.copytree(SCENARIO, tmp_path / "scenario"))


def test_a_scenario_goes_through_the_gain_threshold(scenario: Path) -> None:
    """With a threshold above the gain, the outcome is the idle schedule."""
    config = yaml.safe_load((scenario / "config.yaml").read_text())
    config["objectives"] = {"min_dispatch_gain_eur": 100.0}
    (scenario / "config.yaml").write_text(yaml.safe_dump(config))

    case = run_scenario(scenario)

    assert_valid(case)
    assert Outcome.of(case).dispatch_suppressed
    assert {s.devices["bat"].kw for s in case.result.schedule} == {0.0}


def test_a_scenario_is_clipped_to_the_longest_horizon(scenario: Path) -> None:
    """The limit cannot be set below 96 steps, so the inputs are made longer."""
    inputs = json.loads((scenario / "input.json").read_text())
    inputs = {k: v * 2 if isinstance(v, list) else v for k, v in inputs.items()}
    (scenario / "input.json").write_text(json.dumps(inputs))
    config = yaml.safe_load((scenario / "config.yaml").read_text())
    config["solver"] = {"max_horizon_steps": 96}
    (scenario / "config.yaml").write_text(yaml.safe_dump(config))

    case = run_scenario(scenario)

    assert len(case.bundle.horizon_prices) == len(case.result.schedule) == 96


def test_update_keeps_a_golden_that_still_holds(scenario: Path) -> None:
    """Otherwise small deviations would add up over several updates."""
    path = scenario / "golden.json"
    case = run_scenario(scenario)
    path.unlink()
    update_golden(path, case)
    stored = json.loads(path.read_text())
    stored["objective_value"] *= 1.004
    path.write_text(json.dumps(stored))

    update_golden(path, case)
    assert json.loads(path.read_text()) == stored

    stored["objective_value"] *= 1.1
    path.write_text(json.dumps(stored))
    update_golden(path, case)
    assert differences(Outcome.model_validate_json(path.read_text()), Outcome.of(case)) == []


def test_update_refuses_a_schedule_that_breaks_a_rule(tmp_path: Path) -> None:
    broken = _with_flag(_plan(0), [False, True])
    broken.result.schedule[0].grid_import_kw = 5.0

    with pytest.raises(AssertionError, match="BAL-01"):
        update_golden(tmp_path / "golden.json", broken)

    assert not (tmp_path / "golden.json").exists()
