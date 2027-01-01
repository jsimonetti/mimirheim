"""Tests for limits that a household cannot keep, although its devices start in range.

A room that a heat pump cannot hold in frost, and a heat demand or departure
target that the connection cannot carry, must not cost the house its schedule.
The schedule then comes as close to the limit as possible. A limit that can be
kept is still kept, whatever that costs.

Every case goes through ``build_and_solve``. What is possible is worked out by
hand in the comments, or found by trying every schedule there is, without a
solver.

The numbers can be followed by hand:

- The heat pump gives 8 kW of heat at 2 kW, so 2 kWh in a step.
- The house holds 2 kWh per degree, so a step of heat adds 1 C. Each step it
  loses a tenth of the difference with outside.
- The charger gives 4 kW without losses, so 1 kWh in a step.
"""

from __future__ import annotations

import itertools
import logging
import time
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

import pytest

from mimirheim.core.bundle import DeferrableWindow
from mimirheim.core.solver_backend import HighsSolverBackend
from tests.validator import Case, assert_valid
from tests.validator_support import T0, arbitrated, bundle, household, solve

_HEAT_PUMP = {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 0}
_STAGED = {
    "stages": [
        {"elec_kw": 0.0, "cop": 0.0},
        {"elec_kw": 1.0, "cop": 4.0},
        {"elec_kw": 2.0, "cop": 4.0},
    ],
    "min_run_steps": 0,
}
_COMBI = {
    "elec_power_kw": 2.0,
    "cop_dhw": 2.0,
    "cop_sh": 4.0,
    "min_run_steps": 0,
    "volume_liters": 3600 / 4.186,
    "setpoint_c": 60.0,
    "min_temp_c": 50.0,
    "cooling_rate_k_per_hour": 2.0,
}
_HOUSE = {
    "thermal_capacity_kwh_per_k": 2.0,
    "heat_loss_coeff_kw_per_k": 0.8,
    "comfort_min_c": 19.0,
    "comfort_max_c": 21.0,
}
_CAR = {"capacity_kwh": 40.0, "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}]}

# So high that a penalty with a fixed weight would lose from it.
_EXTREME = 1e5

every_heat_pump = pytest.mark.parametrize(
    "config", [_HEAT_PUMP, _STAGED, _COMBI], ids=["on-off", "staged", "combi"]
)


def _house(
    prices: Sequence[float],
    *,
    heat_pump: dict[str, Any] | None = None,
    needed: float = 0.0,
    outdoor: Sequence[float] | None = None,
    indoor: float = 20.0,
    car: dict[str, Any] | None = None,
    import_kw: float = 10.0,
    strategy: str = "minimize_cost",
    sections: dict[str, Any] | None = None,
    **inputs: Any,
) -> Case:
    """Solve a house with a heat pump ``hp``, a car ``car``, or both.

    With ``outdoor`` the heat pump has a building model. ``car`` is the state
    of the car; it leaves at the end of the horizon unless that says otherwise.
    """
    sections = {"solver": {"threads": 1}, "static_loads": {"load": {}}} | (sections or {})
    sections["grid"] = {"import_limit_kw": import_kw, "export_limit_kw": 10.0}
    if heat_pump is not None:
        state: dict[str, Any] = {"heat_needed_kwh": needed}
        kind, field = "space_heating_hps", "space_heating_inputs"
        if "cop_dhw" in heat_pump:
            kind, field = "combi_heat_pumps", "combi_hp_inputs"
            state["current_temp_c"] = 58.0
        if outdoor is not None:
            heat_pump = heat_pump | {"building_thermal": _HOUSE}
            state |= {"current_indoor_temp_c": indoor, "outdoor_temp_forecast_c": list(outdoor)}
        sections[kind] = {"hp": heat_pump}
        inputs[field] = {"hp": state}
    if car is not None:
        sections["ev_chargers"] = {"car": _CAR}
        leaves = {"window_latest": T0 + timedelta(minutes=15 * len(prices)), "available": True}
        inputs["ev_inputs"] = {"car": leaves | car}
    return solve(
        household(**sections),
        bundle(
            len(prices),
            prices=list(prices),
            export_prices=[price - 0.02 for price in prices],
            strategy=strategy,
            **inputs,
        ),
    )


def _drawn(case: Case, device: str = "hp") -> list[float]:
    """Return the power that a device draws in each step, rounded."""
    return [round(-setpoint.kw, 3) + 0.0 for _, setpoint in case.setpoints(device)]


def _room(heat_kwh: Sequence[float], outdoor: Sequence[float], indoor: float) -> list[float]:
    """Return the room temperature after each step."""
    temperatures = []
    for heat, outside in zip(heat_kwh, outdoor, strict=True):
        indoor += 0.1 * (outside - indoor) + heat / 2.0
        temperatures.append(indoor)
    return temperatures


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


# --- Each case gives a schedule, and a warning --------------------------------


@pytest.mark.rule("BTM-08")
@every_heat_pump
def test_a_room_that_frost_cools_gets_all_the_heat(
    config: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    # At -20 C the room loses 4 C in the first step, and a step of heat adds 1 C.
    case = _house([0.30] * 6, heat_pump=config, outdoor=[-20.0] * 6)
    assert _drawn(case) == [2.0] * 6
    assert_valid(case)
    # 20 C falls to 17.0, 14.3, 11.87, 9.683, 7.7147 and 5.9432 C.
    [warning] = _warnings(caplog)
    assert "hp" in warning and "19 C" in warning and "13.06 C" in warning


@pytest.mark.rule("BTM-08")
@every_heat_pump
def test_a_room_that_the_weather_heats_stays_as_cool_as_possible(
    config: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    # Running earns money, but the room is already too warm without it.
    case = _house([-0.30] * 4, heat_pump=config, outdoor=[40.0] * 4)
    if "cop_dhw" in config:
        assert max(case.internal("hp", "space_heating_kw")) == pytest.approx(0.0)
    else:
        assert _drawn(case) == [0.0] * 4
    assert_valid(case)
    # 20 C rises to 22.0, 23.8, 25.42 and 26.878 C.
    [warning] = _warnings(caplog)
    assert "hp" in warning and "21 C" in warning and "5.88 C" in warning


@pytest.mark.rule("SH-13")
@pytest.mark.parametrize("config", [_HEAT_PUMP, _STAGED], ids=["on-off", "staged"])
def test_a_demand_that_the_connection_cannot_carry_gets_what_fits(
    config: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    # The load leaves room for the heat pump in three of the six steps: 6 kWh.
    case = _house([0.30] * 6, heat_pump=config, needed=9.0, import_kw=3.0, load=[1.0, 2.5] * 3)
    # The 0.5 kW that is left in the other steps is below the lowest stage.
    assert _drawn(case) == [2.0, 0.0] * 3
    assert_valid(case)
    [warning] = _warnings(caplog)
    assert "hp" in warning and "9.0 kWh" in warning and "3.00 kWh" in warning


def test_a_combi_demand_that_the_connection_cannot_carry_gets_what_fits() -> None:
    case = _house([0.30] * 6, heat_pump=_COMBI, needed=9.0, import_kw=3.0, load=[1.0, 2.5] * 3)
    assert _drawn(case) == [2.0, 0.0] * 3
    assert_valid(case)


def test_a_car_that_the_connection_cannot_charge_leaves_as_full_as_possible(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 3 kW is left for the car: 0.75 kWh in each of the eight steps.
    case = _house(
        [0.30] * 8, car={"soc_kwh": 10.0, "target_soc_kwh": 18.0}, import_kw=5.0, load=2.0
    )
    assert _drawn(case, "car") == [3.0] * 8
    assert_valid(arbitrated(case))
    [warning] = _warnings(caplog)
    assert "car" in warning and "18.00 kWh" in warning and "2.00 kWh" in warning


@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
def test_every_strategy_comes_equally_close(
    strategy: str, caplog: pytest.LogCaptureFixture
) -> None:
    case = _house(
        [_EXTREME, 0.30, _EXTREME, 0.10],
        heat_pump=_HEAT_PUMP,
        outdoor=[-20.0] * 4,
        strategy=strategy,
    )
    assert _drawn(case) == [2.0] * 4
    assert not case.result.strategy_degraded
    assert len(_warnings(caplog)) == 1


def test_a_room_that_started_too_warm_is_heated_when_frost_follows() -> None:
    case = _house([0.30] * 6, heat_pump=_HEAT_PUMP, outdoor=[-40.0] * 6, indoor=22.0)
    # 22 C falls to 15.8 C without heat, so also heat in step 0 does not pass 21 C.
    assert _drawn(case) == [2.0] * 6
    assert_valid(case)


def test_the_battery_helps_the_heat_pump_to_come_closer() -> None:
    # The connection has room for the load only. The battery holds two steps of heat.
    battery = {
        "capacity_kwh": 1.0,
        "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
        "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
    }
    case = _house(
        [0.30] * 6,
        heat_pump=_HEAT_PUMP,
        needed=8.0,
        import_kw=1.0,
        load=1.0,
        sections={"batteries": {"battery": battery}},
        battery_inputs={"battery": {"soc_kwh": 1.0}},
    )
    assert sorted(_drawn(case)) == [0.0] * 4 + [2.0] * 2
    assert_valid(arbitrated(case))


# --- The smallest shortfall, compared with every schedule there is ------------


def _runs_are_long_enough(on: Sequence[int], minimum: int) -> bool:
    """Return whether each run lasts for the minimum, or until the end."""
    start = None
    for t, step in enumerate([*on, 1]):
        if step and start is None:
            start = t
        elif not step and start is not None:
            if t - start < minimum:
                return False
            start = None
    return True


@pytest.mark.rule("BTM-08")
@pytest.mark.parametrize("minimum", [0, 3])
@pytest.mark.parametrize(
    ("outdoor", "blocked"),
    [
        ([10.0, 10.0, 10.0, -30.0, -30.0, 0.0, 10.0, 10.0], ()),  # frost comes later: heat first
        ([5.0] * 8, (2, 3, 6)),  # mild, but the connection is full in three steps
        ([-5.0, -5.0, 45.0, 45.0, 45.0, -5.0, -30.0, 5.0], (1,)),  # too cold and too warm
    ],
    ids=["frost-later", "full-connection", "both-limits"],
)
def test_no_schedule_keeps_the_room_closer_to_its_band(
    outdoor: list[float], blocked: tuple[int, ...], minimum: int
) -> None:
    prices = [0.50, -0.20, 0.90, 0.05, 3.00, 0.10, -0.40, 0.20]
    load = [2.5 if t in blocked else 0.5 for t in range(8)]

    def outside_band(on: Sequence[int]) -> float:
        room = _room([2.0 * step for step in on], outdoor, 20.0)
        if any(step and temp > 21.0 + 1e-9 for step, temp in zip(on, room, strict=True)):
            return float("inf")  # heating may never make the room too warm
        return sum(max(19.0 - temp, temp - 21.0, 0.0) for temp in room)

    least = min(
        outside_band(on)
        for on in itertools.product((0, 1), repeat=8)
        if _runs_are_long_enough(on, minimum) and not any(on[t] for t in blocked)
    )
    assert least > 0.01, "every limit can be kept, so this shows nothing"

    config = _HEAT_PUMP | {"min_run_steps": minimum}
    case = _house(prices, heat_pump=config, outdoor=outdoor, import_kw=3.0, load=load)
    assert outside_band([int(kw > 0) for kw in _drawn(case)]) == pytest.approx(least, abs=1e-3)
    assert_valid(case)


# --- A limit that can be kept is kept, whatever it costs ----------------------


@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
@pytest.mark.parametrize("price", [_EXTREME, -_EXTREME])
def test_no_price_buys_off_a_limit_that_can_be_kept(
    price: float, strategy: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The room needs heat at the high price, and must not get too much at the low one."""
    case = _house(
        [price] * 8,
        heat_pump=_HEAT_PUMP,
        outdoor=[10.0] * 8,
        car={"soc_kwh": 10.0, "target_soc_kwh": 14.0},
        strategy=strategy,
    )
    # A step at 2 kW gives 2 kWh of heat, so the heat in kWh is the power in kW.
    room = _room(_drawn(case), [10.0] * 8, 20.0)
    assert all(19.0 - 1e-3 <= temp <= 21.0 + 1e-3 for temp in room)
    assert sum(_drawn(case, "car")) / 4.0 >= 4.0 - 1e-3
    assert_valid(arbitrated(case))
    assert not _warnings(caplog)


@pytest.mark.parametrize("price", [_EXTREME, -_EXTREME])
def test_one_lost_limit_does_not_give_away_another(price: float) -> None:
    """The room cannot be kept, but the car can still have all of its charge."""
    case = _house(
        [price] * 8,
        heat_pump=_HEAT_PUMP,
        outdoor=[-20.0] * 8,
        car={"soc_kwh": 10.0, "target_soc_kwh": 18.0},
    )
    assert _drawn(case) == [2.0] * 8
    assert _drawn(case, "car") == [4.0] * 8


def test_a_large_shortfall_does_not_hide_a_small_one() -> None:
    """The shortfall that the solver may leave is no share of the total.

    In this frost the room misses about 2000 C over all steps, of which half a
    percent, the usual gap, is more than the whole charge that the car needs.
    """
    case = _house(
        [_EXTREME] * 16,
        heat_pump=_HEAT_PUMP,
        outdoor=[-200.0] * 16,
        car={"soc_kwh": 10.0, "target_soc_kwh": 13.0},
    )
    assert sum(_drawn(case, "car")) / 4.0 == pytest.approx(3.0, abs=1e-3)


# --- Several devices that do not fit together ---------------------------------


def test_the_smallest_total_shortfall_decides_which_device_falls_short(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """4 kW is too little for a heat pump of 2 kW and a car that needs 3 kW.

    A step at 2 kW gives the house 2 kWh of heat, and the car 0.5 kWh. So the
    house gets all of its demand, and the car the rest.
    """
    case = _house(
        [0.30] * 8,
        heat_pump=_HEAT_PUMP,
        needed=16.0,
        car={"soc_kwh": 10.0, "target_soc_kwh": 16.0},
        import_kw=4.0,
    )
    assert _drawn(case) == [2.0] * 8
    assert _drawn(case, "car") == [2.0] * 8
    assert_valid(arbitrated(case))
    [warning] = _warnings(caplog)
    assert "car" in warning and "2.00 kWh" in warning


# --- When the time runs out ---------------------------------------------------


class _TimedSolver:
    """Replaces the clock and the time that the solver takes, so that no test depends on it.

    The solver does the real work. A solve then counts as if it took ``seconds`` of its limit,
    and its status is changed by ``answer``. The solves of the first attempt are those of
    the first backend.
    """

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, answer: Any, *, proves_nothing: bool = True
    ) -> None:
        self.now = 0.0
        self.limits: list[tuple[int, float]] = []  # attempt and time limit of each solve
        backends: list[HighsSolverBackend] = []
        real = HighsSolverBackend.solve

        def solve(backend: HighsSolverBackend, time_limit_seconds: float = 59.0, **options: Any) -> str:
            if backend not in backends:
                backends.append(backend)
            attempt = len(backends)
            self.limits.append((attempt, time_limit_seconds))
            status, seconds = answer(
                attempt, real(backend, 59.0, **options), time_limit_seconds, options
            )
            self.now += seconds
            if status == "infeasible":
                backend.last_status_proved_infeasible = attempt == 1 and not proves_nothing
            return status

        monkeypatch.setattr(HighsSolverBackend, "solve", solve)
        monkeypatch.setattr(time, "monotonic", lambda: self.now)

    def attempts(self) -> list[int]:
        return sorted({attempt for attempt, _ in self.limits})


def _first_runs_out(attempt: int, status: str, limit: float, options: Any) -> tuple[str, float]:
    """Use up every limit. The first attempt finds nothing, the second proves nothing."""
    return ("infeasible" if attempt == 1 else "feasible"), limit


@pytest.mark.rule("BTM-12")
@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
@pytest.mark.parametrize("limit", [0.1, 59.0, 1e15])
def test_a_first_attempt_that_runs_out_of_time_leaves_some_for_the_second(
    limit: float, strategy: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    solver = _TimedSolver(monkeypatch, _first_runs_out)
    case = _house(
        [0.30] * 4,
        heat_pump=_HEAT_PUMP,
        outdoor=[-20.0] * 4,
        strategy=strategy,
        sections={"solver": {"threads": 1, "time_limit_seconds": limit}},
    )
    assert _drawn(case) == [2.0] * 4
    assert solver.attempts() == [1, 2]
    assert solver.now <= limit * (1 + 1e-9)
    warning = next(w for w in _warnings(caplog) if "19 C" in w)
    assert "hp" in warning
    assert "no proof that it cannot be kept" in warning


def _crowded_house(strategy: str, limit: float, *, fits: bool) -> Case:
    """Solve a house that needs every solve there is.

    The battery is due for a full charge, and the load keeps the cold tank from being
    heated in step 1. Without ``fits`` the load is above the connection and above the cap
    too, the washer has no room in its window, and frost makes the room too cold.
    """
    steps = 12
    sections: dict[str, Any] = {
        "solver": {"threads": 1, "time_limit_seconds": limit},
        "thermal_boilers": {
            "tank": {
                "volume_liters": 3600 / 4.186,
                "elec_power_kw": 4.0,
                "setpoint_c": 60.0,
                "min_temp_c": 50.0,
                "cooling_rate_k_per_hour": 2.0,
            }
        },
        "batteries": {
            "battery": {
                "capacity_kwh": 10.0,
                "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
                "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
                "soc_ratchet": {"enabled": True, "target_pct": 97.0, "hold_hours": 0.0},
            }
        },
    }
    inputs: dict[str, Any] = {
        "thermal_boiler_inputs": {"tank": {"current_temp_c": 48.2}},
        "battery_inputs": {"battery": {"soc_kwh": 8.5, "last_full_utc": T0 - timedelta(days=30)}},
    }
    load = [0.5, 16.0] + [0.5] * (steps - 2)
    if not fits:
        load[3] = 20.0
        load[5] = 15.0
        sections["constraints"] = {"max_import_kw": 13.0}
        sections["deferrable_loads"] = {"washer": {"power_profile": [4.0]}}
        inputs["deferrable_windows"] = {
            "washer": DeferrableWindow(
                earliest=T0 + timedelta(minutes=45), latest=T0 + timedelta(minutes=60)
            )
        }
    return _house(
        [0.30] * steps,
        heat_pump=_HEAT_PUMP,
        outdoor=[10.0 if fits else -20.0] * steps,
        import_kw=14.0,
        strategy=strategy,
        sections=sections,
        load=load,
        **inputs,
    )


@pytest.mark.parametrize("finds_nothing", [0, 1], ids=["finds", "finds nothing at first"])
@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
@pytest.mark.parametrize("route", ["first attempt", "no proof", "late proof", "early proof"])
def test_the_longest_cycle(
    route: str, strategy: str, finds_nothing: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every solve that a cycle can need runs, and each uses all its time.

    The second attempt may find nothing in its first solve, without a proof. It then looks
    again, and that takes no longer than a cycle that finds a plan at once.
    """
    later_solves: list[float] = []

    def answer(attempt: int, status: str, seconds: float, options: Any) -> tuple[str, float]:
        if attempt == 1 and route != "first attempt":
            return "infeasible", 0.0 if route == "early proof" else seconds
        later_solves.append(seconds)
        if attempt == 2 and len(later_solves) <= finds_nothing:
            return "infeasible", seconds
        return "feasible", seconds

    solver = _TimedSolver(monkeypatch, answer, proves_nothing=route == "no proof")
    case = _crowded_house(strategy, 59.0, fits=route == "first attempt")
    assert len(case.result.schedule) == 12
    # ADR 0003 accepts a cycle of minimize_consumption that is up to 8.4 percent longer.
    longest = 1.084 if strategy == "minimize_consumption" else 1.0 + 1e-9
    assert solver.now <= 59.0 * longest


def test_a_proof_ends_the_second_attempt_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing can be found then, so a second look would only take time."""
    calls: list[int] = []

    def solve(backend: HighsSolverBackend, *args: Any, **options: Any) -> str:
        calls.append(1)
        backend.last_status_proved_infeasible = True
        return "infeasible"

    monkeypatch.setattr(HighsSolverBackend, "solve", solve)
    assert not _house([0.30] * 4, heat_pump=_HEAT_PUMP, outdoor=[-20.0] * 4).result.schedule
    # One solve in each attempt.
    assert len(calls) == 2


@pytest.mark.rule("SH-15")
def test_a_heat_demand_without_a_proof_gives_a_schedule_and_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _TimedSolver(monkeypatch, _first_runs_out)
    case = _house([0.30] * 6, heat_pump=_HEAT_PUMP, needed=9.0, import_kw=3.0, load=[1.0, 2.5] * 3)
    assert _drawn(case) == [2.0, 0.0] * 3
    [warning] = _warnings(caplog)
    assert "9.0 kWh" in warning and "no proof that it cannot be kept" in warning


@pytest.mark.parametrize("sure", [True, False])
def test_a_plan_of_the_first_attempt_is_used_also_without_a_proof(
    sure: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """It keeps every limit, so there is nothing that a second attempt could add."""
    solver = _TimedSolver(
        monkeypatch, lambda attempt, status, limit, options: (status if sure else "feasible", limit)
    )
    case = _house([0.30] * 8, heat_pump=_HEAT_PUMP, outdoor=[10.0] * 8)
    assert case.result.solve_status == ("optimal" if sure else "feasible")
    assert solver.attempts() == [1]
    assert all(19.0 - 1e-3 <= temp for temp in _room(_drawn(case), [10.0] * 8, 20.0))
    assert not _warnings(caplog)


@pytest.mark.parametrize("outdoor", [-20.0, 10.0])
def test_the_second_attempt_can_give_the_proof_that_the_first_could_not(
    outdoor: float, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The smallest shortfall shows whether the limit can be kept, so the warning is sure too."""
    _TimedSolver(
        monkeypatch,
        lambda attempt, status, limit, options: (
            "infeasible" if attempt == 1 else status,
            limit if attempt == 1 else 0.0,
        ),
    )
    case = _house([0.30] * 8, heat_pump=_HEAT_PUMP, outdoor=[outdoor] * 8)
    assert_valid(case)
    warnings = _warnings(caplog)
    if outdoor < 0.0:
        [warning] = warnings
        assert "as little as the house allows" in warning and "no proof" not in warning
    else:
        assert not warnings


def test_a_shortfall_without_a_proof_that_it_is_the_smallest_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The first attempt proves that a limit must give way, and the second runs out of time."""
    real = HighsSolverBackend.solve

    def out_of_time(self: HighsSolverBackend, limit: float = 59.0, **options: Any) -> str:
        status = real(self, limit, **options)
        return "feasible" if options.get("exact") else status

    monkeypatch.setattr(
        HighsSolverBackend,
        "solve",
        lambda self, time_limit_seconds=59.0, **options: out_of_time(
            self, time_limit_seconds, **options
        ),
    )
    case = _house([0.30] * 4, heat_pump=_HEAT_PUMP, outdoor=[-20.0] * 4)
    assert case.result.schedule
    [warning] = _warnings(caplog)
    assert "no proof that this is the least possible" in warning


@pytest.mark.rule("DL-08")
def test_an_appliance_without_a_proof_starts_late_and_the_warning_says_so(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    solver = _TimedSolver(monkeypatch, _first_runs_out)
    case = _house(
        [0.30] * 8,
        import_kw=3.0,
        load=[2.5] * 4 + [0.0] * 4,
        sections={"deferrable_loads": {"washer": {"power_profile": [2.0, 2.0]}}},
        deferrable_windows={
            "washer": DeferrableWindow(earliest=T0, latest=T0 + timedelta(minutes=45))
        },
    )
    assert _drawn(case, "washer") == [0.0] * 4 + [2.0] * 2 + [0.0] * 2
    assert solver.attempts() == [1, 2]
    assert solver.now <= 59.0 * (1 + 1e-9)
    [warning] = _warnings(caplog)
    assert "washer" in warning and "no proof that it cannot be kept" in warning
    assert "as soon as it fits" not in warning


# --- Beside a load that is above the import limit ------------------------------


def test_a_heat_pump_stays_off_beside_a_load_above_the_import_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The heat pump may not add to the excess, so the room only cools.

    It goes from 20 C to 16, 12.4, 9.16 and 6.24 C, which is 12.76 C too cold.
    """
    case = _house([0.30] * 4, heat_pump=_HEAT_PUMP, outdoor=[-20.0] * 4, import_kw=1.0, load=2.0)
    imports = [step.grid_import_kw for step in case.result.schedule]
    assert imports == pytest.approx([2.0] * 4, abs=1e-4)
    assert_valid(arbitrated(case))
    [grid, room] = _warnings(caplog)
    assert "load (2.00 kW)" in grid and "import limit of 1 kW" in grid
    assert room.startswith("hp: ") and "12.76 C" in room
