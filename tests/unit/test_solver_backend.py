"""Tests for the solver backend: the protocol, and what the HiGHS backend guards against."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable, Container, Iterator
from contextlib import contextmanager
from datetime import timedelta
from itertools import combinations
from typing import Any
from unittest.mock import patch

import highspy
import pytest

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import SolveBundle
from mimirheim.core.solver_backend import HighsSolverBackend, SolverBackend
from tests.validator import assert_valid, validate
from tests.validator_support import T0, bundle, household, solve


def _backend() -> HighsSolverBackend:
    return HighsSolverBackend(threads=1)


def test_solves_trivial_lp() -> None:
    """Minimise x subject to x >= 1.0; expect x == 1.0 at optimality."""
    backend = HighsSolverBackend()
    x = backend.add_var(lb=1.0)
    backend.set_objective_minimize(x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 1.0) < 1e-6


def test_infeasible() -> None:
    """Constraints x >= 2.0 and x <= 1.0 are mutually exclusive — expect infeasible."""
    backend = HighsSolverBackend()
    x = backend.add_var(lb=2.0)
    backend.add_constraint(x <= 1.0)
    backend.set_objective_minimize(x)
    status = backend.solve()
    assert status == "infeasible"


def test_integer_var() -> None:
    """Integer variable bounded to [0, 3]; minimise -x yields x == 3."""
    backend = HighsSolverBackend()
    x = backend.add_var(lb=0.0, ub=3.0, integer=True)
    backend.set_objective_minimize(-1.0 * x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 3.0) < 1e-6


def test_time_limit() -> None:
    """A very tight time limit should not hang; result is optimal or feasible."""
    backend = HighsSolverBackend()
    x = backend.add_var(lb=1.0)
    backend.set_objective_minimize(x)
    status = backend.solve(time_limit_seconds=0.001)
    assert status in ("optimal", "feasible")


def test_it_implements_the_protocol() -> None:
    """HighsSolverBackend must satisfy the SolverBackend Protocol at runtime."""
    assert isinstance(HighsSolverBackend(), SolverBackend)


def test_add_sos2_accepted() -> None:
    """Calling add_sos2 on a freshly built model must not raise."""
    backend = HighsSolverBackend()
    w0 = backend.add_var(lb=0.0, ub=1.0)
    w1 = backend.add_var(lb=0.0, ub=1.0)
    w2 = backend.add_var(lb=0.0, ub=1.0)
    backend.add_sos2([w0, w1, w2], [0.0, 3.0, 6.0])
    backend.add_constraint(w0 + w1 + w2 == 1.0)
    backend.set_objective_minimize(w0 + w1 + w2)
    status = backend.solve()
    assert status == "optimal"


def test_sos2_enforces_at_most_two_adjacent_nonzero() -> None:
    """SOS2 must prevent non-adjacent weights from both being nonzero.

    Without SOS2, minimising -(w0 + w2) would set w0=1 and w2=1 while w1=0.
    With SOS2, only adjacent pairs are allowed, so the optimal solution is
    either (w0=1, w2=0) or (w0=0, w2=1).
    """
    backend = HighsSolverBackend()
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


def _curve(points: int) -> tuple[HighsSolverBackend, list[Any]]:
    """Return a model with the weights of a curve with this many points."""
    backend = _backend()
    weights = [backend.add_var(ub=1.0) for _ in range(points)]
    backend.add_sos2(weights, [float(i) for i in range(points)])
    backend.add_constraint(sum(weights) == 1.0)
    return backend, weights


@pytest.mark.parametrize("points", range(2, 8))
def test_exactly_the_points_on_the_curve_are_allowed(points: int) -> None:
    """Weight may lie on one point or on two neighbours, and on no other set of points.

    Every set of points is tried, with the weight divided equally over it.
    """
    allowed = []
    for size in range(1, points + 1):
        for chosen in combinations(range(points), size):
            backend, weights = _curve(points)
            for i, weight in enumerate(weights):
                backend.add_constraint(weight == (1.0 / size if i in chosen else 0.0))
            status = backend.solve()
            assert status == "optimal" or backend.last_status_proved_infeasible
            if status == "optimal":
                allowed.append(chosen)
    singles = [(i,) for i in range(points)]
    neighbours = [(i, i + 1) for i in range(points - 1)]
    assert allowed == singles + neighbours


@pytest.mark.parametrize(
    ("points", "binaries"), [(2, 0), (3, 1), (4, 2), (5, 2), (6, 3), (7, 3), (9, 3), (10, 4)]
)
def test_a_curve_needs_few_binary_variables(points: int, binaries: int) -> None:
    """The binaries number the segments in base two, so each one doubles what fits."""
    backend, _ = _curve(points)
    assert backend.model_stats()[2] == binaries


def test_a_curve_needs_two_points() -> None:
    backend = _backend()
    with pytest.raises(ValueError, match="at least 2"):
        backend.add_sos2([backend.add_var(ub=1.0)], [0.0])


_BUILDING = {
    "thermal_capacity_kwh_per_k": 5.0,
    "heat_loss_coeff_kw_per_k": 0.2,
    "comfort_min_c": 18.0,
    "comfort_max_c": 24.0,
}
_POINTS = [{"power_kw": kw, "efficiency": 0.9} for kw in (0.0, 1.0, 2.0, 4.0)]
_STAGES = [{"elec_kw": kw, "cop": 3.0 if kw else 0.0} for kw in (0.0, 1.0, 2.0, 3.0)]


@pytest.mark.parametrize(
    "battery",
    [
        {},
        {"charge_efficiency_curve": _POINTS[:2]},
        {"min_charge_kw": 0.5},
        {"min_charge_kw": 0.5, "min_discharge_kw": 0.5},
        {"min_soc_kwh": 2.0},
        {"optimal_lower_soc_kwh": 3.0},
    ],
)
@pytest.mark.parametrize("count", [1, 2])
def test_the_weights_of_a_battery_curve_add_up_to_one(
    monkeypatch: pytest.MonkeyPatch, battery: dict[str, Any], count: int
) -> None:
    """``add_sos2`` needs it. The battery starts at 1 kWh, in one case below its minimum."""
    settings = {
        "capacity_kwh": 10.0,
        "charge_efficiency_curve": _POINTS,
        "discharge_efficiency_curve": _POINTS,
    }
    names = [f"bat{i}" for i in range(count)]
    _assert_weights_add_up_to_one(
        monkeypatch,
        household(batteries=dict.fromkeys(names, settings | battery)),
        bundle(4, load=1.0, battery_inputs=dict.fromkeys(names, {"soc_kwh": 1.0})),
    )


@pytest.mark.parametrize(
    ("heat_pump", "inputs"),
    [
        ({}, {"heat_needed_kwh": 0.0}),
        ({}, {"heat_needed_kwh": 5.0}),
        ({}, {"heat_needed_kwh": 500.0}),
        ({"min_run_steps": 0}, {"heat_needed_kwh": 5.0}),
        ({"building_thermal": _BUILDING}, {"heat_needed_kwh": 0.0, "current_indoor_temp_c": 20.0}),
        ({"building_thermal": _BUILDING}, {"heat_needed_kwh": 0.0, "current_indoor_temp_c": 15.0}),
    ],
)
def test_the_weights_of_power_stages_add_up_to_one(
    monkeypatch: pytest.MonkeyPatch, heat_pump: dict[str, Any], inputs: dict[str, Any]
) -> None:
    """``add_sos2`` needs it, also without a heat demand and for a room that is too cold."""
    if "building_thermal" in heat_pump:
        inputs = inputs | {"outdoor_temp_forecast_c": [5.0] * 4}
    _assert_weights_add_up_to_one(
        monkeypatch,
        household(space_heating_hps={"hp": {"stages": _STAGES} | heat_pump}),
        bundle(4, space_heating_inputs={"hp": inputs}),
    )


def _assert_weights_add_up_to_one(
    monkeypatch: pytest.MonkeyPatch, config: MimirheimConfig, inputs: SolveBundle
) -> None:
    """Solve a household, and look in each model for ``sum(weights) == 1`` for every curve."""
    curves: dict[HighsSolverBackend, list[set[int]]] = {}
    checked = 0
    add_sos2, run = HighsSolverBackend.add_sos2, HighsSolverBackend.solve

    def recording(self: HighsSolverBackend, variables: list[Any], weights: list[float]) -> None:
        curves.setdefault(self, []).append({i for weight in variables for i in weight.terms})
        add_sos2(self, variables, weights)

    def checking(self: HighsSolverBackend, *args: Any, **options: Any) -> str:
        nonlocal checked
        sums = [
            set(row.terms)
            for row in self._rows
            if row.low == row.high == 1.0 and set(row.terms.values()) == {1.0}
        ]
        for curve in curves[self]:
            assert curve in sums
            checked += 1
        return run(self, *args, **options)

    monkeypatch.setattr(HighsSolverBackend, "add_sos2", recording)
    monkeypatch.setattr(HighsSolverBackend, "solve", checking)
    assert solve(config, inputs).result.solve_status == "optimal"
    assert checked


def test_objective_value() -> None:
    """objective_value() must return the value of the most recent solve."""
    backend = HighsSolverBackend()
    x = backend.add_var(lb=0.0, ub=5.0)
    backend.add_constraint(x >= 3.0)
    backend.set_objective_minimize(2.0 * x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.objective_value() - 6.0) < 1e-4


def test_maximize() -> None:
    """set_objective_maximize must work; solver maximises the expression."""
    backend = HighsSolverBackend()
    x = backend.add_var(lb=0.0, ub=10.0)
    backend.set_objective_maximize(x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 10.0) < 1e-6


def test_add_constraint_equality() -> None:
    """Equality constraint x == 4.0 must fix the variable at exactly 4."""
    backend = HighsSolverBackend()
    x = backend.add_var(lb=0.0, ub=10.0)
    backend.add_constraint(x == 4.0)
    backend.set_objective_minimize(x)
    status = backend.solve()
    assert status == "optimal"
    assert abs(backend.var_value(x) - 4.0) < 1e-6


def test_expressions_keep_their_factors_and_constants() -> None:
    backend = _backend()
    x, y = backend.add_var(ub=10.0), backend.add_var(ub=10.0)
    backend.add_constraint(2 * x + 1 <= 9 - y / 2)
    backend.add_constraint(-(x - y) == 2.0)
    backend.add_constraint(3.0 >= sum([x]) - 0.0 * y)
    backend.set_objective_maximize(x + y + 5.0)

    assert backend.solve() == "optimal"
    # y = x + 2, so 2.5 x + 2 <= 9 gives x = 2.8.
    assert backend.var_value(x) == pytest.approx(2.8)
    assert backend.var_value(y) == pytest.approx(4.8)
    assert backend.var_value(2 * x - y + 1) == pytest.approx(1.8)
    assert backend.objective_value() == pytest.approx(12.6)


@pytest.mark.parametrize("relation", [lambda x: x <= 2, lambda x: 2 >= x, lambda x: x == 2])
def test_a_variable_compares_with_a_number(relation: Callable[[Any], Any]) -> None:
    backend = _backend()
    x = backend.add_var(ub=5.0)
    backend.add_constraint(relation(x))
    backend.set_objective_maximize(1.0 * x)
    assert backend.solve() == "optimal"
    assert backend.var_value(x) == pytest.approx(2.0)


def test_an_expression_has_no_truth_value() -> None:
    """``if x <= 2`` would otherwise silently always be true."""
    x = _backend().add_var()
    with pytest.raises(TypeError):
        bool(x <= 2)


def test_a_proof_that_there_is_no_solution_is_recorded() -> None:
    backend = _backend()
    x = backend.add_var(ub=1.0, integer=True)
    backend.add_constraint(x >= 2)
    assert backend.solve() == "infeasible"
    assert backend.last_status_proved_infeasible is True
    assert backend.objective_value() == 0.0
    with pytest.raises(TypeError):
        backend.var_value(x)


def _knapsack(backend: HighsSolverBackend, size: int) -> list[Any]:
    """Add a problem that takes long to prove."""
    x = [backend.add_var(ub=1.0, integer=True) for _ in range(size)]
    for row in range(size // 2):
        weights = [(7 * i * i + 13 * row * i + 5) % 97 + 1 for i in range(size)]
        backend.add_constraint(
            sum(w * v for w, v in zip(weights, x, strict=True)) <= sum(weights) / 3
        )
    backend.set_objective_maximize(sum((31 * i) % 53 * v for i, v in enumerate(x)))
    return x


def test_a_time_limit_is_no_proof() -> None:
    backend = _backend()
    _knapsack(backend, 60)
    assert backend.solve(time_limit_seconds=0.2) in ("feasible", "infeasible")
    assert backend.last_status_proved_infeasible is False


def test_a_plan_without_a_proof_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    backend = _backend()
    x = _knapsack(backend, 60)
    backend.suggest_start([(v, 0.0) for v in x])
    with caplog.at_level(logging.WARNING):
        assert backend.solve(time_limit_seconds=0.5) == "feasible"
    assert "within 0.5 percent" in caplog.text


def test_other_threads_run_during_a_solve() -> None:
    """The watchdog ends the process from a thread, and MQTT messages arrive on one."""
    backend = _backend()
    _knapsack(backend, 60)
    done = threading.Event()
    ticks: list[float] = []

    def tick() -> None:
        while not done.wait(0.01):
            ticks.append(time.monotonic())

    thread = threading.Thread(target=tick)
    thread.start()
    backend.solve(time_limit_seconds=0.5)
    done.set()
    thread.join()
    # A solver that keeps the interpreter lock would leave room for a few at most.
    assert len(ticks) > 15


def test_a_wrong_start_does_not_change_the_result() -> None:
    backend = _backend()
    x, y = (backend.add_var(ub=1.0, integer=True) for _ in range(2))
    backend.add_constraint(x + y == 1)
    backend.set_objective_minimize(2.0 * x + y)
    backend.suggest_start([(x, 1.0), (y, 1.0)])
    assert backend.solve() == "optimal"
    assert (backend.var_value(x), backend.var_value(y)) == (0.0, 1.0)


@pytest.mark.parametrize("points", range(2, 8))
def test_a_start_can_name_a_point_of_a_curve(points: int) -> None:
    """The binary variables that the backend made for the curve then allow that point."""
    for point in range(points):
        backend, weights = _curve(points)
        digits = [i for i, integer in enumerate(backend._integer) if integer]
        backend.suggest_start([(weights[point], 1.0)])
        for i in digits:
            backend._lower[i] = backend._upper[i] = backend._start.get(i, 0.0)
        backend.set_objective_maximize(weights[point])
        assert backend.solve() == "optimal"
        assert backend.var_value(weights[point]) == pytest.approx(1.0)


def test_the_settings_that_prevent_wrong_answers_are_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """With its defaults, HiGHS 1.16.1 called plans optimal that were 13 percent too expensive."""
    options: dict[str, Any] = {}
    right = highspy.Highs.setOptionValue

    def recording(highs: highspy.Highs, name: str, value: Any) -> Any:
        options[name] = value
        return right(highs, name, value)

    monkeypatch.setattr(highspy.Highs, "setOptionValue", recording)
    backend = HighsSolverBackend(threads=3)
    backend.add_var(ub=1.0)
    backend.solve()
    assert options["presolve"] == "off"
    assert options["mip_feasibility_tolerance"] == 1e-7
    assert options["mip_abs_gap"] == 1e-6
    assert options["threads"] == 3


def test_the_number_of_threads_can_change_within_a_process() -> None:
    for threads in (1, 2, -1, 1):
        backend = HighsSolverBackend(threads=threads)
        x = backend.add_var(ub=1.0, integer=True)
        backend.set_objective_maximize(1.0 * x)
        assert backend.solve() == "optimal"


# ---------------------------------------------------------------------------
# Values that break the model
# ---------------------------------------------------------------------------
# A solver can report "optimal" for such values. The tests below imitate that by
# letting HiGHS solve a looser model than the one that the backend was given.

# The place of some arguments of Highs.passModel.
_LOWER, _UPPER, _ROW_LOW, _ROW_HIGH, _INTEGER = 7, 8, 9, 10, 14

type _Loosen = Callable[[list[Any]], None]


def _set(argument: int, index: int, value: float) -> _Loosen:
    def loosen(model: list[Any]) -> None:
        model[argument][index] = value

    return loosen


# They break a different rule each, by at least 0.5.
_LOOSER: dict[str, _Loosen] = {
    "upper-bound": _set(_UPPER, 0, 8.0),
    "lower-bound": _set(_LOWER, 1, 0.0),
    "integer": _set(_INTEGER, 2, 0),
    "row-at-most": _set(_ROW_HIGH, 0, 8.0),
    "row-at-least": _set(_ROW_LOW, 1, 0.0),
    "row-equal": _set(_ROW_HIGH, 2, 8.0),
}


def _model_with_every_rule() -> tuple[HighsSolverBackend, list[Any]]:
    """Return a model whose best values lie on every kind of rule, and its variables."""
    backend = _backend()
    limits = [(0.0, 4.5, False), (1.0, 9.0, False), (0.0, 4.5, True), *[(0.0, 9.0, False)] * 3]
    x = [backend.add_var(lb=lb, ub=ub, integer=integer) for lb, ub, integer in limits]
    backend.add_constraint(x[3] <= 4.5)
    backend.add_constraint(x[4] >= 1.0)
    backend.add_constraint(x[5] == 2.0)
    backend.set_objective_maximize(x[0] - x[1] + x[2] + x[3] - x[4] + x[5])
    return backend, x


@contextmanager
def _highs_solves_a_looser_model(loosen: _Loosen, runs: Container[int]) -> Iterator[None]:
    """Make the numbered runs of HiGHS wrong, counted from 1."""
    count = 0
    right = highspy.Highs.passModel

    def wrong(highs: highspy.Highs, *arguments: Any) -> Any:
        nonlocal count
        count += 1
        model = [a.copy() if hasattr(a, "copy") else a for a in arguments]
        if count in runs:
            loosen(model)
        return right(highs, *model)

    with patch.object(highspy.Highs, "passModel", wrong):
        yield


def _errors(caplog: pytest.LogCaptureFixture) -> int:
    return sum(r.levelname == "ERROR" and "break the model" in r.message for r in caplog.records)


@pytest.mark.parametrize("loosen", _LOOSER.values(), ids=_LOOSER)
def test_values_that_break_the_model_are_never_returned(
    loosen: _Loosen, caplog: pytest.LogCaptureFixture
) -> None:
    backend, x = _model_with_every_rule()
    with _highs_solves_a_looser_model(loosen, runs={1}):
        assert backend.solve() == "infeasible"
    # This is a fault of the solver, not a proof that no schedule exists.
    assert backend.last_status_proved_infeasible is False
    assert backend.objective_value() == 0.0
    with pytest.raises(TypeError):
        backend.var_value(x[0])
    assert _errors(caplog) == 1


def test_a_later_solve_of_the_same_model_is_not_affected() -> None:
    backend, x = _model_with_every_rule()
    with _highs_solves_a_looser_model(_LOOSER["upper-bound"], runs={1}):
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

    def negative_power(model: list[Any]) -> None:
        model[_LOWER][model[_INTEGER] == 0] = -5.0

    first = ["full-charge-probe", "phase-1", "phase-2"].index(wrong) + 1
    with _highs_solves_a_looser_model(negative_power, runs={first}):
        case = solve(config, inputs)

    assert _errors(caplog) == 1
    # Without one of the answers there still is a schedule, that says what it lacks.
    # Without the last one it is the plan with the lowest import, whatever that costs.
    assert case.result.solve_status == ("feasible" if wrong == "phase-2" else "optimal")
    assert case.result.strategy_degraded == (wrong != "full-charge-probe")
    enforced = case.result.battery_care["bat"].enforced_target_kwh
    assert (enforced is None) == (wrong == "full-charge-probe")
    # BAT-08: the full charge that is due is not in the schedule.
    assert {v.rule for v in validate(case)} == ({"BAT-08"} if enforced is None else set())


def test_a_kept_solution_can_be_used_after_a_solve_that_finds_nothing() -> None:
    """Its objective is that of the last goal, not of the goal it was found for."""
    backend = HighsSolverBackend()
    x, y = backend.add_var(ub=3.0), backend.add_var(ub=5.0)
    backend.add_constraint(x + y >= 4.0)
    backend.set_objective_minimize(x)
    assert backend.solve() == "optimal"
    kept = backend.keep_solution()
    found = [backend.var_value(x), backend.var_value(y)]

    backend.set_objective_minimize(10.0 * x + 2.0 * y + 7.0)
    with _highs_solves_a_looser_model(_set(_LOWER, 0, -5.0), runs={1}):
        assert backend.solve() == "infeasible"
    backend.restore_solution(kept)

    assert [backend.var_value(x), backend.var_value(y)] == found
    assert backend.objective_value() == pytest.approx(10.0 * found[0] + 2.0 * found[1] + 7.0)


# ---------------------------------------------------------------------------
# The gap counts the whole objective
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("constant", [0.0, -200.0, -320.0])
def test_the_gap_counts_the_constant_of_the_objective(constant: float) -> None:
    """A constant that makes the objective smaller must not hide a plan that is far off.

    The best objective is 323 plus ``constant``, and all costs are whole numbers.
    """
    rng = random.Random(365)
    backend = _backend()
    x = [backend.add_var(ub=1.0, integer=True) for _ in range(12)]
    costs = [rng.randint(10, 99) for _ in x]
    for _ in range(4):
        sizes = [rng.randint(10, 99) for _ in x]
        backend.add_constraint(
            sum(s * v for s, v in zip(sizes, x, strict=True)) >= sum(sizes) / 2
        )
    backend.set_objective_minimize(sum(c * v for c, v in zip(costs, x, strict=True)) + constant)

    assert backend.solve() == "optimal"

    assert backend.objective_value() == pytest.approx(323.0 + constant, rel=5e-3)
    found = sum(c * backend.var_value(v) for c, v in zip(costs, x, strict=True))
    assert found + constant == pytest.approx(backend.objective_value())


# ---------------------------------------------------------------------------
# A proof that there is no solution
# ---------------------------------------------------------------------------
# An older solver called the model of a house with empty storage infeasible.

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
    # Without a proof, the solver would go on for much of the 59 seconds.
    assert time.monotonic() - started < 15.0
