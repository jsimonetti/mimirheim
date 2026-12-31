"""Unit tests for mimirheim/core/solver_backend.py — SolverBackend Protocol and CBCSolverBackend."""

import random
import subprocess
import sys
import time
from collections.abc import Callable, Container, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import mip
import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle
from mimirheim.core.model_builder import build_and_solve
from mimirheim.core.solver_backend import CBCSolverBackend, SolverBackend
from tests.generated.households import generate
from tests.validator import assert_valid, validate
from tests.validator_support import T0, bundle, household, solve


# ---------------------------------------------------------------------------
# CBCSolverBackend tests
# ---------------------------------------------------------------------------


def test_cbc_backend_solves_trivial_lp() -> None:
    """Minimise x subject to x >= 1.0; expect x == 1.0 at optimality."""
    backend = CBCSolverBackend()
    x = backend.add_var(lb=1.0)
    backend.set_objective_minimize(x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 1.0) < 1e-6


def test_cbc_backend_infeasible() -> None:
    """Constraints x >= 2.0 and x <= 1.0 are mutually exclusive — expect infeasible."""
    backend = CBCSolverBackend()
    x = backend.add_var(lb=2.0)
    backend.add_constraint(x <= 1.0)
    backend.set_objective_minimize(x)
    status = backend.solve()
    assert status == "infeasible"


def test_cbc_backend_integer_var() -> None:
    """Integer variable bounded to [0, 3]; minimise -x yields x == 3."""
    backend = CBCSolverBackend()
    x = backend.add_var(lb=0.0, ub=3.0, integer=True)
    backend.set_objective_minimize(-1.0 * x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 3.0) < 1e-6


def test_cbc_backend_time_limit() -> None:
    """A very tight time limit should not hang; result is optimal or feasible."""
    backend = CBCSolverBackend()
    x = backend.add_var(lb=1.0)
    backend.set_objective_minimize(x)
    status = backend.solve(time_limit_seconds=0.001)
    assert status in ("optimal", "feasible")


def test_cbc_solver_backend_protocol_satisfied() -> None:
    """CBCSolverBackend must satisfy the SolverBackend Protocol at runtime."""
    assert isinstance(CBCSolverBackend(), SolverBackend)


def test_cbc_backend_add_sos2_accepted() -> None:
    """Calling add_sos2 on a freshly built model must not raise."""
    backend = CBCSolverBackend()
    w0 = backend.add_var(lb=0.0, ub=1.0)
    w1 = backend.add_var(lb=0.0, ub=1.0)
    w2 = backend.add_var(lb=0.0, ub=1.0)
    backend.add_sos2([w0, w1, w2], [0.0, 3.0, 6.0])
    backend.add_constraint(w0 + w1 + w2 == 1.0)
    backend.set_objective_minimize(w0 + w1 + w2)
    status = backend.solve()
    assert status == "optimal"


def test_cbc_backend_sos2_enforces_at_most_two_adjacent_nonzero() -> None:
    """SOS2 must prevent non-adjacent weights from both being nonzero.

    Without SOS2, minimising -(w0 + w2) would set w0=1 and w2=1 while w1=0.
    With SOS2, only adjacent pairs are allowed, so the optimal solution is
    either (w0=1, w2=0) or (w0=0, w2=1).
    """
    backend = CBCSolverBackend()
    w0 = backend.add_var(lb=0.0, ub=1.0)
    w1 = backend.add_var(lb=0.0, ub=1.0)
    w2 = backend.add_var(lb=0.0, ub=1.0)
    backend.add_sos2([w0, w1, w2], [0.0, 3.0, 6.0])
    backend.add_constraint(w0 + w1 + w2 == 1.0)
    backend.set_objective_minimize(-(w0 + w2))
    status = backend.solve()
    assert status == "optimal"

    v0 = backend.var_value(w0)
    v1 = backend.var_value(w1)
    v2 = backend.var_value(w2)
    assert not (v0 > 1e-6 and v2 > 1e-6), (
        f"SOS2 violated: w0={v0:.4f}, w1={v1:.4f}, w2={v2:.4f}"
    )


def test_cbc_backend_objective_value() -> None:
    """objective_value() must return the value of the most recent solve."""
    backend = CBCSolverBackend()
    x = backend.add_var(lb=0.0, ub=5.0)
    backend.add_constraint(x >= 3.0)
    backend.set_objective_minimize(2.0 * x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.objective_value() - 6.0) < 1e-4


def test_cbc_backend_maximize() -> None:
    """set_objective_maximize must work; solver maximises the expression."""
    backend = CBCSolverBackend()
    x = backend.add_var(lb=0.0, ub=10.0)
    backend.set_objective_maximize(x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 10.0) < 1e-6


def test_cbc_backend_add_constraint_equality() -> None:
    """Equality constraint x == 4.0 must fix the variable at exactly 4."""
    backend = CBCSolverBackend()
    x = backend.add_var(lb=0.0, ub=10.0)
    backend.add_constraint(x == 4.0)
    backend.set_objective_minimize(x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 4.0) < 1e-6


# ---------------------------------------------------------------------------
# threads parameter
# ---------------------------------------------------------------------------


def test_cbc_backend_accepts_explicit_thread_count() -> None:
    """CBCSolverBackend(threads=1) builds a working backend that solves correctly."""
    backend = CBCSolverBackend(threads=1)
    x = backend.add_var(lb=2.0)
    backend.set_objective_minimize(x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 2.0) < 1e-6


@pytest.mark.parametrize(("threads", "given_to_cbc"), [(1, 0), (4, 4), (-1, -1)])
def test_one_thread_solves_without_a_worker_thread(threads: int, given_to_cbc: int) -> None:
    """For CBC, 1 is a thread that waits for one worker, and 0 is no worker (ticket 59)."""
    assert CBCSolverBackend(threads=threads)._m.threads == given_to_cbc


def test_cbc_backend_all_cores_setting_does_not_raise() -> None:
    """CBCSolverBackend(threads=-1) (all CPU cores) initialises without error."""
    backend = CBCSolverBackend(threads=-1)
    assert isinstance(backend, CBCSolverBackend)



# ---------------------------------------------------------------------------
# Values that break the model
# ---------------------------------------------------------------------------
# CBC has reported "optimal" for such values. The tests below bring that back by
# letting it solve a looser model than the one that it was given.

_Loosen = Callable[[mip.Model], list[tuple[Any, str, Any]]]

# Each entry names what to change: an object of the model, its attribute, and
# the looser value. They break a different rule each, by at least 0.5.
_LOOSER: dict[str, _Loosen] = {
    "upper-bound": lambda model: [(model.vars[0], "ub", 8.0)],
    "lower-bound": lambda model: [(model.vars[1], "lb", 0.0)],
    "integer": lambda model: [(model.vars[2], "var_type", mip.CONTINUOUS)],
    "row-at-most": lambda model: [(model.constrs[0], "rhs", 8.0)],
    "row-at-least": lambda model: [(model.constrs[1], "rhs", 0.0)],
    "row-equal": lambda model: [(model.constrs[2], "rhs", 8.0)],
}


def _model_with_every_rule() -> tuple[CBCSolverBackend, list[Any]]:
    """Return a model whose best values lie on every kind of rule, and its variables."""
    backend = CBCSolverBackend(threads=1)
    limits = [(0.0, 4.5, False), (1.0, 9.0, False), (0.0, 4.5, True), *[(0.0, 9.0, False)] * 3]
    x = [backend.add_var(lb=lb, ub=ub, integer=integer) for lb, ub, integer in limits]
    backend.add_constraint(x[3] <= 4.5)
    backend.add_constraint(x[4] >= 1.0)
    backend.add_constraint(x[5] == 2.0)
    backend.set_objective_maximize(x[0] - x[1] + x[2] + x[3] - x[4] + x[5])
    return backend, x


@contextmanager
def _cbc_solves_a_looser_model(loosen: _Loosen, runs: Container[int]) -> Iterator[None]:
    """Make the numbered runs of CBC wrong, counted from 1. A failed solve takes two runs."""
    count = 0
    optimize = mip.Model.optimize

    def wrong(model: mip.Model, max_seconds: float) -> mip.OptimizationStatus:
        nonlocal count
        count += 1
        changes = loosen(model) if count in runs else []
        right = [getattr(target, name) for target, name, _ in changes]
        for target, name, looser in changes:
            setattr(target, name, looser)
        status = optimize(model, max_seconds=max_seconds)
        for (target, name, _), value in zip(changes, right, strict=True):
            setattr(target, name, value)
        return status

    with patch.object(mip.Model, "optimize", wrong):
        yield


@pytest.mark.parametrize("loosen", _LOOSER.values(), ids=_LOOSER)
def test_values_that_break_the_model_are_never_returned(
    loosen: _Loosen, caplog: pytest.LogCaptureFixture
) -> None:
    backend, x = _model_with_every_rule()
    with _cbc_solves_a_looser_model(loosen, runs={1, 2}):
        assert backend.solve() == "infeasible"
    # This is a fault of the solver, not a proof that no schedule exists.
    assert backend.last_status_proved_infeasible is False
    assert backend.objective_value() == 0.0
    with pytest.raises(TypeError):
        backend.var_value(x[0])
    assert _errors(caplog) == 2


def _errors(caplog: pytest.LogCaptureFixture) -> int:
    return sum(r.levelname == "ERROR" and "break the model" in r.message for r in caplog.records)


def test_a_later_solve_of_the_same_model_is_not_affected() -> None:
    backend, x = _model_with_every_rule()
    with _cbc_solves_a_looser_model(_LOOSER["upper-bound"], runs={1, 2}):
        assert backend.solve() == "infeasible"
        assert backend.solve() == "optimal"
    assert [backend.var_value(v) for v in x] == pytest.approx([4.5, 1.0, 4.0, 4.5, 1.0, 2.0])


@pytest.mark.parametrize("wrong", ["full-charge-probe", "phase-1", "phase-2"])
def test_a_household_never_gets_values_that_break_the_model(
    wrong: str, caplog: pytest.LogCaptureFixture
) -> None:
    """``minimize_consumption`` with a full charge due solves three times."""
    segments = [{"power_max_kw": 4.0, "efficiency": 0.95}]
    battery = {
        "capacity_kwh": 10.0,
        "charge_segments": segments,
        "discharge_segments": segments,
        "soc_ratchet": {"enabled": True, "target_interval_days": 7.0, "step_pct": 20.0},
    }
    state = {"soc_kwh": 8.0, "last_full_utc": T0 - timedelta(days=8)}
    config = household(static_loads={"house": {}}, batteries={"bat": battery})
    inputs = bundle(8, load=1.0, strategy="minimize_consumption", battery_inputs={"bat": state})

    def negative_power(model: mip.Model) -> list[tuple[Any, str, Any]]:
        return [(v, "lb", -5.0) for v in model.vars if v.var_type == mip.CONTINUOUS]

    first = ["full-charge-probe", "phase-1", "phase-2"].index(wrong) + 1
    with _cbc_solves_a_looser_model(negative_power, runs={first, first + 1}):
        case = solve(config, inputs)

    assert _errors(caplog) == 2
    # Without one of the answers there still is a schedule, that says what it lacks.
    # Without the last one it is the plan with the lowest import, whatever that costs.
    assert case.result.solve_status == ("feasible" if wrong == "phase-2" else "optimal")
    assert case.result.strategy_degraded == (wrong != "full-charge-probe")
    enforced = case.result.battery_care["bat"].enforced_target_kwh
    assert (enforced is None) == (wrong == "full-charge-probe")
    # BAT-08: the full charge that is due is not in the schedule.
    assert {v.rule for v in validate(case)} == ({"BAT-08"} if enforced is None else set())


def test_cbc_works_to_the_tolerance_that_is_asked_for() -> None:
    """Errors add up over the steps, so each one has to be small.

    With the usual tolerance of CBC, the plans of this household lie 1e-6 outside
    a row of the model. ``python-mip`` has a setting for it that does nothing.
    """
    house = generate(1000)
    sizes: list[float] = []
    measure = CBCSolverBackend._largest_violation

    def _record(self: CBCSolverBackend) -> tuple[float, str]:
        size, place = measure(self)
        sizes.append(size)
        return size, place

    with patch.object(CBCSolverBackend, "_largest_violation", _record):
        build_and_solve(house.bundle, house.config)
    assert sizes and max(sizes) < 5e-7


def test_a_kept_solution_can_be_used_after_a_solve_that_finds_nothing() -> None:
    """Its objective is that of the last goal, not of the goal it was found for."""
    backend = CBCSolverBackend()
    x, y = backend.add_var(ub=3.0), backend.add_var(ub=5.0)
    backend.add_constraint(x + y >= 4.0)
    backend.set_objective_minimize(x)
    assert backend.solve() == "optimal"
    kept = backend.keep_solution()
    found = [backend.var_value(x), backend.var_value(y)]

    backend.set_objective_minimize(10.0 * x + 2.0 * y + 7.0)
    with _cbc_solves_a_looser_model(lambda model: [(model.vars[0], "lb", -5.0)], runs={1, 2}):
        assert backend.solve() == "infeasible"
    backend.restore_solution(kept)

    assert [backend.var_value(x), backend.var_value(y)] == found
    assert backend.objective_value() == pytest.approx(10.0 * found[0] + 2.0 * found[1] + 7.0)


# ---------------------------------------------------------------------------
# Second attempt
# ---------------------------------------------------------------------------


@contextmanager
def _first_run_finds_nothing(seconds: float = 0.0) -> Iterator[list[float]]:
    """Let the first run of CBC end after ``seconds`` without a solution.

    Yields:
        The time limits of all runs so far.
    """
    limits: list[float] = []
    optimize = mip.Model.optimize

    def run(model: mip.Model, max_seconds: float) -> mip.OptimizationStatus:
        limits.append(max_seconds)
        if len(limits) > 1:
            return optimize(model, max_seconds=max_seconds)
        time.sleep(seconds)
        return mip.OptimizationStatus.NO_SOLUTION_FOUND

    with patch.object(mip.Model, "optimize", run):
        yield limits


def test_a_solve_without_a_solution_gets_a_second_attempt() -> None:
    """Its answer is usable, but its proof of optimality is not trusted."""
    backend, x = _model_with_every_rule()
    with _first_run_finds_nothing():
        assert backend.solve() == "feasible"
    assert backend.var_value(x[0]) == pytest.approx(4.5)


def test_both_attempts_together_stay_within_the_time_limit() -> None:
    backend, _ = _model_with_every_rule()
    with _first_run_finds_nothing(seconds=0.2) as limits:
        backend.solve(time_limit_seconds=1.0)
    assert limits[0] == pytest.approx(0.8)
    assert 0.0 < limits[1] <= 0.8


def test_a_proof_that_there_is_no_solution_needs_no_second_attempt() -> None:
    backend, x = _model_with_every_rule()
    backend.add_constraint(x[0] >= 5.0)
    run = mip.Model.optimize
    with patch.object(mip.Model, "optimize", autospec=True, side_effect=run) as optimize:
        assert backend.solve() == "infeasible"
    assert optimize.call_count == 1
    assert backend.last_status_proved_infeasible is True


# ---------------------------------------------------------------------------
# A proof that there is no solution
# ---------------------------------------------------------------------------
# CBC tightens the bounds of the variables before it solves. When that converged
# slowly it called the model infeasible, which is not a proof (ticket 58).

_STRATEGIES = ("minimize_cost", "minimize_consumption", "balanced")
_STORAGE: dict[str, Any] = {
    "capacity_kwh": 3.3,
    "charge_segments": [{"power_max_kw": 5.4, "efficiency": 0.86}],
    "discharge_segments": [{"power_max_kw": 4.3, "efficiency": 0.93}],
}


def _empty_storage_without_import(
    storage: str, strategy: str, load: float
) -> tuple[MimirheimConfig, SolveBundle]:
    """Return two steps of a house with empty storage and 0.6 kW from its panels."""
    sections: dict[str, Any] = {
        "grid": {"import_limit_kw": 0.0, "export_limit_kw": 5.0},
        "static_loads": {"house": {}},
        "pv_arrays": {"roof": {"max_power_kw": 5.0}},
    }
    inputs: dict[str, Any] = {"strategy": strategy, "load": load, "pv": 0.6}
    if storage == "battery":
        sections["batteries"] = {"bat": _STORAGE}
        inputs["battery_inputs"] = {"bat": {"soc_kwh": 0.0}}
    elif storage == "car":
        sections["ev_chargers"] = {"car": _STORAGE}
        inputs["ev_inputs"] = {"car": {"soc_kwh": 0.0, "available": True}}
    else:
        sections["hybrid_inverters"] = {
            "inv": {
                "capacity_kwh": 3.3,
                "max_charge_kw": 5.4,
                "max_discharge_kw": 4.3,
                "battery_charge_efficiency": 0.86,
                "battery_discharge_efficiency": 0.93,
                "max_pv_kw": 5.0,
            }
        }
        inputs["hybrid_inverter_inputs"] = {"inv": {"soc_kwh": 0.0, "pv_forecast_kw": [0.0, 0.0]}}
    return household(**sections), bundle(2, **inputs)


@pytest.mark.parametrize("strategy", _STRATEGIES)
@pytest.mark.parametrize("storage", ["battery", "car", "hybrid-inverter"])
def test_empty_storage_without_import_has_a_schedule(storage: str, strategy: str) -> None:
    case = solve(*_empty_storage_without_import(storage, strategy, load=0.5))
    assert case.result.solve_status == "optimal"
    assert not case.result.strategy_degraded
    assert_valid(case)


@pytest.mark.parametrize("strategy", _STRATEGIES)
@pytest.mark.parametrize("storage", ["battery", "car", "hybrid-inverter"])
def test_a_load_that_nothing_can_supply_is_proven_to_be_so_at_once(storage: str, strategy: str) -> None:
    """The same house with 0.1 kW more load than its panels give, so it must import that."""
    started = time.monotonic()
    case = solve(*_empty_storage_without_import(storage, strategy, load=0.7))
    imports = [step.grid_import_kw for step in case.result.schedule]
    assert imports == pytest.approx([0.1, 0.1], abs=1e-4)
    assert_valid(case)
    # A proof ends the first attempt. Without one it would go on for much of the 59 seconds.
    assert time.monotonic() - started < 15.0


# ---------------------------------------------------------------------------
# A plan that is further from the best than promised
# ---------------------------------------------------------------------------
# CBC stops within 0.5 percent of the objective, but does not count the constant
# part of it. A constant that makes the objective smaller therefore let it stop
# too early (ticket 60).


def _covering_model(constant: float) -> tuple[CBCSolverBackend, Callable[[], float]]:
    """Return a model whose best objective is 323 plus ``constant``.

    CBC first stops when it has proven that nothing is below 321.42.

    Returns:
        The backend, and a function that works out the objective from the values.
    """
    rng = random.Random(365)
    backend = CBCSolverBackend(threads=1)
    x = [backend.add_var(ub=1.0, integer=True) for _ in range(12)]
    costs = [rng.randint(10, 99) for _ in x]
    for _ in range(4):
        sizes = [rng.randint(10, 99) for _ in x]
        backend.add_constraint(mip.xsum(s * v for s, v in zip(sizes, x, strict=True)) >= sum(sizes) / 2)
    backend.set_objective_minimize(
        mip.xsum(c * v for c, v in zip(costs, x, strict=True)) + constant
    )

    def objective() -> float:
        return sum(c * backend.var_value(v) for c, v in zip(costs, x, strict=True)) + constant

    return backend, objective


@contextmanager
def _watch_runs(
    second: Callable[[mip.Model], mip.OptimizationStatus] | None = None, first_takes: float = 0.0
) -> Iterator[list[float]]:
    """Record the time limit of every run of CBC, and optionally replace the second run."""
    limits: list[float] = []
    optimize = mip.Model.optimize

    def run(model: mip.Model, max_seconds: float) -> mip.OptimizationStatus:
        limits.append(max_seconds)
        if len(limits) == 2 and second is not None:
            return second(model)
        if len(limits) == 1:
            time.sleep(first_takes)
        return optimize(model, max_seconds=max_seconds)

    with patch.object(mip.Model, "optimize", run):
        yield limits


def test_solving_goes_on_until_the_plan_is_within_the_promised_gap() -> None:
    backend, objective = _covering_model(constant=-200.0)
    with _watch_runs(first_takes=0.2) as limits:
        assert backend.solve(time_limit_seconds=5.0) == "optimal"
    assert backend.objective_value() == pytest.approx(123.0)
    assert objective() == pytest.approx(123.0)
    # The second run gets the time that is left, not a new budget.
    assert len(limits) == 2
    assert limits[1] <= 4.8


def test_a_plan_within_the_promised_gap_is_solved_once() -> None:
    backend, _ = _covering_model(constant=0.0)
    with _watch_runs() as limits:
        assert backend.solve() == "optimal"
    assert len(limits) == 1


def test_a_negligible_difference_near_zero_is_solved_once() -> None:
    """Near an objective of zero every difference is a large percentage."""
    backend = CBCSolverBackend(threads=1)
    x = backend.add_var(ub=1.0, integer=True)
    y = backend.add_var(ub=1.0)
    backend.add_constraint(x + y >= 0.5)
    backend.set_objective_minimize(x + y - 0.5)
    with (
        _watch_runs() as limits,
        patch.object(mip.Model, "objective_bound", property(lambda model: -9e-4)),
    ):
        assert backend.solve() == "optimal"
    assert len(limits) == 1


def _finds_nothing(model: mip.Model) -> mip.OptimizationStatus:
    return mip.OptimizationStatus.NO_SOLUTION_FOUND


_optimize = mip.Model.optimize


def _finds_a_worse_plan(model: mip.Model) -> mip.OptimizationStatus:
    """Solve with every variable that costs less than 60 fixed at 1."""
    cheap = [v for v in model.vars if v.obj < 60]
    for v in cheap:
        v.lb = 1.0
    _optimize(model)
    for v in cheap:
        v.lb = 0.0
    return mip.OptimizationStatus.FEASIBLE


def _breaks_the_model(model: mip.Model) -> mip.OptimizationStatus:
    for v in model.vars:
        v.lb = -1.0
    status = _optimize(model)
    for v in model.vars:
        v.lb = 0.0
    return status


@pytest.mark.parametrize("second", [_finds_nothing, _finds_a_worse_plan, _breaks_the_model])
def test_the_first_plan_is_used_when_going_on_does_not_help(
    second: Callable[[mip.Model], mip.OptimizationStatus], caplog: pytest.LogCaptureFixture
) -> None:
    backend, objective = _covering_model(constant=-200.0)
    with _watch_runs(second), caplog.at_level("WARNING", logger="mimirheim.solver"):
        assert backend.solve() == "feasible"
    assert backend.objective_value() == pytest.approx(123.0)
    assert objective() == pytest.approx(123.0)
    assert backend.last_status_proved_infeasible is False
    assert [r for r in caplog.records if "0.5 percent" in r.getMessage()]


def test_going_on_does_not_change_the_gap_of_the_next_solve() -> None:
    backend, _ = _covering_model(constant=-200.0)
    backend.solve()
    backend.set_objective_minimize(mip.xsum(backend._m.vars))
    with patch.object(mip.Model, "optimize", autospec=True, side_effect=_optimize) as runs:
        backend.solve()
    model = runs.call_args.args[0]
    assert (model.max_mip_gap, model.max_mip_gap_abs) == (5e-3, pytest.approx(1e-10))


def test_deleting_a_model_needs_no_lookup_in_the_library() -> None:
    """A lookup takes a lock, and a model can be deleted while that lock is held.

    The process then hangs. Another process, because this one has deleted models.
    """
    code = (
        "import mimirheim.core.solver_backend\n"
        "from mip.cbc import cbclib\n"
        "assert 'Cbc_deleteModel' in vars(cbclib)\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
