"""Tests for the HiGHS backend: the protocol, and what it guards against."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import highspy
import pytest

from mimirheim.config.schema import MimirheimConfig, SolverConfig
from mimirheim.core.highs_backend import HighsSolverBackend
from mimirheim.core.model_builder import create_backend
from mimirheim.core.solver_backend import CBCSolverBackend, SolverBackend
from tests.validator import assert_valid
from tests.validator_support import bundle, household, solve


def _backend() -> HighsSolverBackend:
    return HighsSolverBackend(threads=1)


def test_it_implements_the_protocol() -> None:
    assert isinstance(_backend(), SolverBackend)


@pytest.mark.parametrize(
    ("name", "kind"), [("cbc", CBCSolverBackend), ("highs", HighsSolverBackend)]
)
def test_the_configuration_chooses_the_solver(name: Any, kind: type) -> None:
    assert type(create_backend(SolverConfig(backend=name))) is kind


def test_cbc_is_the_default_and_other_names_are_rejected() -> None:
    assert SolverConfig().backend == "cbc"
    with pytest.raises(ValueError, match="backend"):
        SolverConfig.model_validate({"backend": "gurobi"})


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


def test_values_that_break_the_model_are_never_returned(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    backend = _backend()
    x = backend.add_var(ub=4.0)
    backend.set_objective_maximize(1.0 * x)
    right = highspy.Highs.passModel

    def looser(highs: highspy.Highs, *arguments: Any) -> Any:
        changed = list(arguments)
        changed[8] = changed[8] + 1.0
        return right(highs, *changed)

    monkeypatch.setattr(highspy.Highs, "passModel", looser)
    with caplog.at_level(logging.ERROR):
        assert backend.solve() == "infeasible"
    assert backend.last_status_proved_infeasible is False
    assert "break the model" in caplog.text


def test_a_kept_solution_is_valued_by_the_new_objective() -> None:
    backend = _backend()
    x = backend.add_var(ub=3.0)
    backend.set_objective_maximize(1.0 * x)
    assert backend.solve() == "optimal"
    kept = backend.keep_solution()
    backend.set_objective_minimize(2.0 * x + 1.0)
    backend.add_constraint(x >= 9)
    assert backend.solve() == "infeasible"
    backend.restore_solution(kept)
    assert backend.var_value(x) == pytest.approx(3.0)
    assert backend.objective_value() == pytest.approx(7.0)


def test_a_wrong_start_does_not_change_the_result() -> None:
    backend = _backend()
    x, y = (backend.add_var(ub=1.0, integer=True) for _ in range(2))
    backend.add_constraint(x + y == 1)
    backend.set_objective_minimize(2.0 * x + y)
    backend.suggest_start([(x, 1.0), (y, 1.0)])
    assert backend.solve() == "optimal"
    assert (backend.var_value(x), backend.var_value(y)) == (0.0, 1.0)


def test_sos2_allows_two_neighbours_only() -> None:
    backend = _backend()
    w = [backend.add_var(ub=1.0) for _ in range(4)]
    backend.add_constraint(sum(w) == 1)
    backend.add_sos2(w, [0.0, 1.0, 2.0, 3.0])
    backend.set_objective_maximize(w[0] + 0.9 * w[3] + 0.1 * w[1])
    backend.add_constraint(w[0] <= 0.5)
    assert backend.solve() == "optimal"
    used = [i for i, v in enumerate(w) if backend.var_value(v) > 1e-6]
    assert used == [3]


def test_presolve_stays_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """With it, HiGHS 1.16.1 called plans optimal that were 13 percent too expensive."""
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
    assert options["threads"] == 3


def test_the_number_of_threads_can_change_within_a_process() -> None:
    for threads in (1, 2, -1, 1):
        backend = HighsSolverBackend(threads=threads)
        x = backend.add_var(ub=1.0, integer=True)
        backend.set_objective_maximize(1.0 * x)
        assert backend.solve() == "optimal"


def test_a_household_gets_the_same_cost_from_both_solvers() -> None:
    segments = [{"power_max_kw": 4.0, "efficiency": 0.9}]
    battery = {"capacity_kwh": 8.0, "charge_segments": segments, "discharge_segments": segments}
    inputs = bundle(
        12,
        load=1.0,
        prices=[0.1] * 6 + [0.5] * 6,
        battery_inputs={"bat": {"soc_kwh": 1.0}},
    )
    costs = []
    for name in ("cbc", "highs"):
        config: MimirheimConfig = household(
            static_loads={"house": {}},
            batteries={"bat": battery},
            solver={"backend": name, "threads": 1},
        )
        case = solve(config, inputs)
        assert_valid(case)
        assert case.result.solve_status == "optimal"
        costs.append(case.result.objective_value)
    assert costs[0] == pytest.approx(costs[1], rel=5e-3)
