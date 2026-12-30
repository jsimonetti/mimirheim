"""Golden tests: each scenario still achieves the outcome in its ``golden.json``.

IMPLEMENTATION_DETAILS.md section 4 describes how to add a scenario and how to
update a golden. ``test_validator.py`` checks that the schedules are allowed.
"""

from pathlib import Path

import mip
import pytest

from mimirheim.core.solver_backend import CBCSolverBackend
from tests.golden import Outcome, differences, run_scenario, solved_scenario, update_golden


def _assert_matches(golden_path: Path, actual: Outcome) -> None:
    golden = Outcome.model_validate_json(golden_path.read_text())
    found = differences(golden, actual)
    assert not found, "\n" + "\n".join(found)


def test_golden_scenario(scenario_dir: Path, request: pytest.FixtureRequest) -> None:
    golden_path = scenario_dir / "golden.json"
    case = solved_scenario(scenario_dir)
    if request.config.getoption("--update-golden"):
        update_golden(golden_path, case)
        return
    if not golden_path.exists():
        pytest.fail(f"{golden_path} does not exist. Create it with --update-golden.")
    _assert_matches(golden_path, Outcome.of(case))


def test_other_solver_settings_give_the_same_outcome(
    scenario_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A golden must not depend on which of several equal schedules CBC returns.

    When this fails and ``test_golden_scenario`` passes, the scenario is on an
    edge: rounding in the solver decides the outcome. If a comparison in the
    product code lacks a tolerance, fix that. Otherwise change the scenario's
    inputs or its config, not the golden.
    """

    class OtherSettings(CBCSolverBackend):
        def __init__(self, threads: int) -> None:
            super().__init__(threads=1)
            self._m.emphasis = mip.SearchEmphasis.DEFAULT

        def _attempt(self, time_limit_seconds: float, *, preprocess: bool) -> str:
            # The product first solves without preprocessing. Of the settings tried,
            # only this one gives another schedule, for
            # ``pv_staged_negative_export_near_full_zex``.
            return super()._attempt(time_limit_seconds, preprocess=True)

    monkeypatch.setattr("mimirheim.core.model_builder.CBCSolverBackend", OtherSettings)

    _assert_matches(scenario_dir / "golden.json", Outcome.of(run_scenario(scenario_dir)))


def test_scenario_schedule_carries_the_household_load(scenario_dir: Path) -> None:
    """The schedule must consume the base load given in input.json.

    The base load enters the power balance only through ``static_loads``
    devices. A scenario that configures none still solves and still balances,
    but for a house that uses no electricity, while ``naive_cost_eur`` does
    count the load. Comparing against the bundle rather than against the
    devices present in the schedule is what makes the omission visible.
    """
    case = solved_scenario(scenario_dir)
    for step in case.result.schedule:
        load_kw = -sum(d.kw for d in step.devices.values() if d.type == "static_load")
        assert load_kw == pytest.approx(case.bundle.base_load_forecast[step.t], abs=1e-4), (
            f"step={step.t}: the schedule serves {load_kw} kW of household load"
        )
