"""Golden tests: each scenario still achieves the outcome in its ``golden.json``.

The tests find new directories by themselves. ``test_validator.py`` checks that
the schedules are allowed. ``tests/golden.py`` explains the tolerances.

**Adding a scenario:**

1. Write ``config.yaml`` and ``input.json``. A debug dump can serve as input: move
   its ``config`` key to ``config.yaml`` and add an ``mqtt`` section. Start
   ``config.yaml`` with a line ``# Protects: `` that says in one sentence what the
   scenario protects. Keep new inputs small and round, and write the expected
   costs below that line, so that a reviewer can follow them by hand. The feature
   must change the outcome by clearly more than the tolerance: break it in the
   code once to see the golden fail.
2. Run ``uv run pytest tests/scenarios/ --update-golden``. It writes
   ``golden.json``, but not for a schedule that breaks a validator rule.
3. Work out from the inputs what the costs and flags should be, and compare. The
   file only records what the code does. This step is what makes it a test.
4. Run ``uv run pytest tests/scenarios/``. If only
   ``test_other_solver_settings_give_the_same_outcome`` fails, the scenario is on
   an edge. Move its inputs or configuration away from the edge.

**Updating a golden** after an intended change in behaviour uses the same command.
It leaves every golden that is still within tolerance as it is, so the diff shows
only real changes and small deviations do not add up. A reordered schedule needs
no update. A failure after a change that should not affect behaviour is a fault,
not a reason to update.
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
