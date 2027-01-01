"""Tests for the simple plan that the solver gets as a start when it found nothing.

Two things matter. The plan must be possible, or it helps nobody. And a plan that is
not possible must do no harm, because it is only a suggestion. See ADR 0013, "A start
for the solver".

The solver finds a schedule for these small houses without a start too, so the tests
let the first attempt fail. That a start helps in large houses is measured, see the
ADR.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any

import pytest

from mimirheim.core.bundle import DeferrableWindow
from mimirheim.core.solver_backend import HighsSolverBackend
from mimirheim.core.start_plan import HeatStore, demand_store, simple_plan
from tests.validator import Case, assert_valid
from tests.validator_support import T0, bundle, household, solve

# --- The plan of one device ---------------------------------------------------

# A step of heat adds 3 degrees, and every step loses 1.
_ROOM = HeatStore(start=20.0, most=25.0, after=lambda t, temp, heated: temp - 1.0 + 3.0 * heated)


def _plan(stores: Sequence[HeatStore], spare_kw: Sequence[float], **options: Any) -> str:
    """Return a simple plan as text: the number of the store that is heated, or a dot."""
    settings = {"power_kw": 2.0, "min_run_steps": 0, "may_stop_when_full": False} | options
    plan = simple_plan(stores, spare_kw=spare_kw, **settings)
    return "".join("." if heated is None else str(heated) for heated in plan)


def test_heat_comes_as_soon_as_it_fits() -> None:
    # 22, 24, then 26 does not fit, so 23. Then 25, and 24 and 23 without heat.
    assert _plan([_ROOM], [2.0] * 6) == "00.0.."


def test_a_run_starts_only_when_all_of_it_fits() -> None:
    # After 22 and 24, a run of two steps ends at 25 at most only from 21.
    assert _plan([_ROOM], [2.0] * 7, min_run_steps=2) == "00...00"


@pytest.mark.parametrize(("may_stop", "expected"), [(True, "00.0.."), (False, ".000..")])
def test_only_some_devices_may_end_a_run_early(may_stop: bool, expected: str) -> None:
    """Three steps from 20 would give 26. A tank that is full may stop after two."""
    plan = _plan([_ROOM], [2.0] * 6, min_run_steps=3, may_stop_when_full=may_stop)
    assert plan == expected


def test_the_end_of_the_horizon_may_cut_a_run_short() -> None:
    assert _plan([_ROOM], [2.0] * 2, min_run_steps=4) == "00"


def test_a_run_waits_until_the_connection_can_carry_all_of_it() -> None:
    assert _plan([_ROOM], [2.0, 1.9, 2.0, 2.0, 2.0], min_run_steps=2) == "..000"


def test_the_first_store_with_room_gets_the_heat() -> None:
    # A step of heat fills the tank, and the next one fits after two steps without.
    tank = HeatStore(start=1.0, most=2.0, after=lambda t, level, heated: level - 0.5 + 1.5 * heated)
    assert _plan([tank, _ROOM], [2.0] * 4) == "0110"


@pytest.mark.parametrize(
    ("needed_kwh", "run", "expected"),
    [(0.0, 3, "......"), (6.0, 1, "000..."), (6.5, 1, "0000.."), (8.0, 3, "000000")],
)
def test_a_demand_is_met_first_and_the_last_run_is_completed(
    needed_kwh: float, run: int, expected: str
) -> None:
    """Every step gives 2 kWh."""
    store = demand_store(needed_kwh, 2.0, min_run_steps=run)
    assert _plan([store], [2.0] * 6, min_run_steps=run) == expected


# --- The start of a whole house -----------------------------------------------

_STEPS = 48
_WATER = {
    "volume_liters": 200.0,
    "setpoint_c": 60.0,
    "min_temp_c": 45.0,
    "cooling_rate_k_per_hour": 1.5,
}
_ROOM_CONFIG = {
    "thermal_capacity_kwh_per_k": 8.0,
    "heat_loss_coeff_kw_per_k": 0.2,
    "comfort_min_c": 19.0,
    "comfort_max_c": 22.0,
}
_WEATHER = {"current_indoor_temp_c": 20.0, "outdoor_temp_forecast_c": [2.0] * _STEPS}
_SEGMENT = [{"power_max_kw": 7.4, "efficiency": 0.9}]
_STAGES = [{"elec_kw": 0.0, "cop": 0.0}, {"elec_kw": 2.0, "cop": 4.0}, {"elec_kw": 4.0, "cop": 3.5}]
_HEAT_PUMP = {"elec_power_kw": 4.0, "cop": 3.5, "min_run_steps": 4}
_COMBI = _WATER | {"elec_power_kw": 4.0, "cop_dhw": 2.8, "cop_sh": 3.5, "min_run_steps": 3}

# Section, configuration, field of the bundle, inputs.
_Entry = tuple[str, dict[str, Any], str, Any]
_BOILER: _Entry = (
    "thermal_boilers",
    _WATER | {"elec_power_kw": 2.0, "cop": 3.0, "min_run_steps": 2},
    "thermal_boiler_inputs",
    {"current_temp_c": 50.0},
)
_ROOM_PUMP: _Entry = (
    "space_heating_hps",
    _HEAT_PUMP | {"building_thermal": _ROOM_CONFIG},
    "space_heating_inputs",
    {"heat_needed_kwh": 0.0} | _WEATHER,
)
_COMBI_ROOM: _Entry = (
    "combi_heat_pumps",
    _COMBI | {"building_thermal": _ROOM_CONFIG},
    "combi_hp_inputs",
    {"current_temp_c": 50.0, "heat_needed_kwh": 0.0} | _WEATHER,
)
_WASHER: _Entry = (
    "deferrable_loads",
    {"power_profile": [2.0, 0.5, 2.2]},
    "deferrable_windows",
    DeferrableWindow(earliest=T0 + timedelta(hours=1), latest=T0 + timedelta(hours=4)),
)
_AWAY_AT_8H = {
    "soc_kwh": 20.0,
    "available": True,
    "target_soc_kwh": 28.0,
    "window_earliest": T0 + timedelta(minutes=30),
    "window_latest": T0 + timedelta(hours=8),
}


def _car(**config: Any) -> _Entry:
    settings = {"capacity_kwh": 50.0, "charge_segments": _SEGMENT} | config
    return "ev_chargers", settings, "ev_inputs", _AWAY_AT_8H


HOUSES: dict[str, list[_Entry]] = {
    "room": [_ROOM_PUMP],
    "room with stages": [
        (
            "space_heating_hps",
            {"stages": _STAGES, "min_run_steps": 4, "building_thermal": _ROOM_CONFIG},
            *_ROOM_PUMP[2:],
        )
    ],
    "heat demand": [
        ("space_heating_hps", _HEAT_PUMP, "space_heating_inputs", {"heat_needed_kwh": 50.0})
    ],
    "boiler": [_BOILER],
    "combi with a room": [_COMBI_ROOM],
    "combi with a demand": [
        (
            "combi_heat_pumps",
            _COMBI,
            "combi_hp_inputs",
            {"current_temp_c": 50.0, "heat_needed_kwh": 40.0},
        )
    ],
    "appliance": [_WASHER],
    "car": [_car()],
    "car with a minimum": [_car(min_charge_kw=3.0)],
    "car that discharges": [_car(discharge_segments=_SEGMENT)],
    "car that discharges, with a minimum to charge": [
        _car(discharge_segments=_SEGMENT, min_charge_kw=3.0)
    ],
    "car that discharges, with a minimum": [
        _car(discharge_segments=_SEGMENT, min_charge_kw=3.0, min_discharge_kw=3.0)
    ],
    "two cars that share a direction": [
        _car(discharge_segments=_SEGMENT, min_charge_kw=1.4),
        _car(discharge_segments=_SEGMENT),
    ],
    # At most 9 kW, for 2 + 4 + 4 kW of heat pumps, an appliance and a car.
    "everything": [_BOILER, _ROOM_PUMP, _COMBI_ROOM, _WASHER, _car(min_charge_kw=1.4)],
}


def _solve(entries: Sequence[_Entry], pv: float = 0.0) -> Case:
    """Solve a house that may draw 9 kW. Its load is 7.5 kW in the second hour, and else 0.4 kW."""
    config: dict[str, Any] = {
        "static_loads": {"load": {}},
        "solver": {"threads": 1},
        "grid": {"import_limit_kw": 12.0, "export_limit_kw": 12.0},
        "constraints": {"max_import_kw": 9.0},
    }
    inputs: dict[str, Any] = {"load": [7.5 if 4 <= t < 8 else 0.4 for t in range(_STEPS)]}
    if pv:
        config["pv_arrays"] = {"roof": {"max_power_kw": 5.0, "topic_forecast": "pv"}}
        inputs |= {"pv": pv, "pv_forecasts": {"roof": [pv] * _STEPS}}
    for number, (section, settings, field, state) in enumerate(entries):
        config.setdefault(section, {})[f"d{number}"] = settings
        inputs.setdefault(field, {})[f"d{number}"] = state
    prices = [0.20 + 0.01 * (t % 12) for t in range(_STEPS)]
    return solve(household(**config), bundle(_STEPS, prices=prices, **inputs))


type _Suggest = Callable[[HighsSolverBackend, Sequence[tuple[Any, float]]], None]


def _index(var: Any) -> int:
    """Return the index of a variable in the model."""
    return next(iter(var.terms))


def _let_the_first_attempt_fail(
    monkeypatch: pytest.MonkeyPatch, *, proved: bool = False
) -> None:
    """Make the first solver find nothing, with or without a proof."""
    real = HighsSolverBackend.solve
    backends: list[HighsSolverBackend] = []

    def run(backend: HighsSolverBackend, *args: Any, **options: Any) -> str:
        if backend not in backends:
            backends.append(backend)
        if backend is backends[0]:
            backend.last_status_proved_infeasible = proved
            return "infeasible"
        return real(backend, *args, **options)

    monkeypatch.setattr(HighsSolverBackend, "solve", run)


def _record_starts(monkeypatch: pytest.MonkeyPatch, suggest: _Suggest) -> list[int]:
    """Replace ``suggest_start`` and return a list that gets the size of each start."""
    sizes: list[int] = []

    def record(backend: HighsSolverBackend, values: Sequence[tuple[Any, float]]) -> None:
        sizes.append(len(values))
        suggest(backend, values)

    monkeypatch.setattr(HighsSolverBackend, "suggest_start", record)
    return sizes


@pytest.mark.parametrize(
    "pv", [0.0, 3.0, 4.5], ids=["no sun", "sun for half a heat pump", "more sun than load"]
)
@pytest.mark.parametrize("house", HOUSES)
def test_the_start_itself_keeps_every_limit(
    house: str, pv: float, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The test makes the start mandatory, which the real code never does.

    The backend takes a variable that a start leaves out as zero, so the test does that too.
    """
    # By the backend itself: Python can give the id of an old one to a new one.
    whole_numbers: dict[HighsSolverBackend, list[Any]] = {}
    real_add_var = HighsSolverBackend.add_var
    real_suggest = HighsSolverBackend.suggest_start

    def add_var(backend: HighsSolverBackend, *args: Any, **options: Any) -> Any:
        var = real_add_var(backend, *args, **options)
        if options.get("integer"):
            whole_numbers.setdefault(backend, []).append(var)
        return var

    def fix(backend: HighsSolverBackend, values: Sequence[tuple[Any, float]]) -> None:
        real_suggest(backend, values)
        for var in whole_numbers[backend]:
            backend.add_constraint(var == backend._start.get(_index(var), 0.0))

    monkeypatch.setattr(HighsSolverBackend, "add_var", add_var)

    _let_the_first_attempt_fail(monkeypatch)
    starts = _record_starts(monkeypatch, fix)
    case = _solve(HOUSES[house], pv)
    assert len(starts) == 1
    assert case.result.schedule
    assert_valid(case)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize(
    "house", ["boiler", "appliance", "heat demand", "car that discharges, with a minimum"]
)
def test_a_start_that_does_not_fit_does_no_harm(
    house: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every value is the opposite of a plan that is possible."""
    real = HighsSolverBackend.suggest_start

    def nothing(backend: HighsSolverBackend, values: Sequence[tuple[Any, float]]) -> None:
        """Let the solver search without a start."""

    def opposite(backend: HighsSolverBackend, values: Sequence[tuple[Any, float]]) -> None:
        real(backend, [(var, 1.0 - value) for var, value in values])

    results = []
    for suggest in (nothing, opposite):
        with monkeypatch.context() as patch:
            _let_the_first_attempt_fail(patch)
            starts = _record_starts(patch, suggest)
            case = _solve(HOUSES[house])
        assert len(starts) == 1
        assert_valid(case)
        assert case.result.solve_status == "optimal"
        results.append(case.result.objective_value)
    # Both are within 0.5 percent of the best.
    assert results[1] == pytest.approx(results[0], rel=0.01)


def test_no_start_when_the_first_attempt_gives_a_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    """Those houses keep the plan that they had."""
    starts = _record_starts(monkeypatch, lambda backend, values: None)
    assert _solve(HOUSES["room"]).result.schedule
    assert starts == []


@pytest.mark.parametrize("proved", [True, False])
def test_every_second_attempt_gets_a_start(proved: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """A proof that a limit must give way does not make it easier to find a plan."""
    starts = _record_starts(monkeypatch, lambda backend, values: None)
    _let_the_first_attempt_fail(monkeypatch, proved=proved)
    assert _solve(HOUSES["room"]).result.schedule
    assert len(starts) == 1


# --- The solver ---------------------------------------------------------------


@pytest.mark.parametrize("start", [[0, 0, 0], [1, 1, 0], [1, 1, 1], [0, 0], [7, -3, 0]])
def test_the_solver_is_free_to_leave_a_start(start: list[float]) -> None:
    """The best choice is the last two: 2 + 4 of a weight of at most 2."""
    backend = HighsSolverBackend(threads=1)
    choice = [backend.add_var(ub=1.0, integer=True) for _ in range(3)]
    backend.add_constraint(sum(choice) <= 2)
    backend.set_objective_maximize(choice[0] + 2 * choice[1] + 4 * choice[2])
    backend.suggest_start(list(zip(choice, start, strict=False)))
    assert backend.solve(exact=True) == "optimal"
    assert [round(backend.var_value(v)) for v in choice] == [0, 1, 1]
