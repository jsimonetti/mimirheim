"""Tests for the EV rules of the validator.

Every rule is shown to fail on a schedule that breaks only that rule. The
schedules are written by hand, so these tests do not depend on the solver. The
last tests validate solved schedules, to show that the rules accept what the
solver is meant to produce.

The hand-written car holds 20 kWh, has 2 kWh as its minimum, and moves at most
8 kW without losses. At 8 kW it gains or loses exactly 2 kWh per step. The
horizon starts at 12:00.
"""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from mimirheim.core.bundle import EvInputs, PowerForecastStep, PriceStep
from mimirheim.core.model_builder import build_and_solve
from mimirheim.core.readiness import ReadinessState
from mimirheim.devices.ev import reachable_soc_kwh
from mimirheim.io.input_parser import parse_ev_inputs
from tests.validator import Case, assert_valid
from tests.validator_support import (
    T0,
    arbitrated,
    assert_breaks,
    bundle,
    check,
    household,
    idle_version,
    schedule,
    solve,
)

_LOSSLESS = [{"power_max_kw": 8.0, "efficiency": 1.0}]
_V2H = {"discharge_segments": _LOSSLESS}


def _after(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def _car(**fields: Any) -> dict[str, Any]:
    return {"capacity_kwh": 20.0, "min_soc_kwh": 2.0, "charge_segments": _LOSSLESS} | fields


def _case(
    start: float,
    soc: list[float] | None,
    power: list[float] | None = None,
    state: dict[str, Any] | None = None,
    **fields: Any,
) -> Case:
    """One car whose charge follows ``soc``, with the grid as its only source.

    Power is what a lossless car needs for that, unless ``power`` gives it.
    ``state`` holds fields of the car's inputs, the other keywords are fields of
    its configuration. ``soc`` is None for a schedule without a charge, and then
    ``power`` is needed.
    """
    if power is None:
        assert soc is not None
        power = [(a - b) * 4.0 for a, b in zip([start, *soc], soc, strict=False)]
    inputs = {"soc_kwh": start, "available": True} | (state or {})
    return Case(
        config=household(ev_chargers={"car": _car(**fields)}),
        bundle=bundle(len(power), ev_inputs={"car": inputs}),
        result=schedule([-kw for kw in power], {"car": ("ev_charger", power, soc)}),
    )


def test_a_correct_ev_schedule_has_no_violations() -> None:
    assert check(_case(5.0, [7.0, 7.0, 6.0, 4.0], **_V2H)) == []


# --- EV-01 ------------------------------------------------------------------


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_ev_01_moves_power_without_a_car(sign: float) -> None:
    away = {"available": False}
    assert check(_case(5.0, None, [0.0, 0.0], away, **_V2H)) == []
    case = _case(5.0, None, [0.0, sign], away, **_V2H)
    assert_breaks(case, "EV-01", step=1, device="car")


def test_ev_01_publishes_a_charge_without_a_car() -> None:
    case = _case(5.0, [0.0, 0.0], [0.0, 0.0], {"available": False})
    assert_breaks(case, "EV-01", step=0, device="car")


@pytest.mark.parametrize(
    ("minutes", "steps"),
    [(30, 2), (29, 1), (5, 0)],  # the car leaves during the step that contains the deadline
)
def test_ev_01_moves_power_after_the_car_has_left(minutes: float, steps: int) -> None:
    leaves = {"window_latest": _after(minutes)}
    charging = [7.0, 9.0][:steps]
    rest = [charging[-1] if charging else 5.0] * 2
    assert check(_case(5.0, charging + rest, state=leaves)) == []
    late = [*charging, rest[0] + 1.0]
    assert_breaks(_case(5.0, late, state=leaves), "EV-01", step=steps, device="car")


def test_ev_01_a_deadline_in_the_past_says_nothing_about_today() -> None:
    assert check(_case(5.0, [7.0], state={"window_latest": _after(-5)})) == []


def test_ev_01_charges_before_the_window_opens() -> None:
    # The window opens at 12:20, so the first whole step in it starts at 12:30.
    opens = {"window_earliest": _after(20)}
    assert check(_case(5.0, [5.0, 5.0, 7.0], state=opens)) == []
    assert check(_case(5.0, [4.0, 3.0, 5.0], state=opens, **_V2H)) == []
    assert_breaks(_case(5.0, [5.0, 7.0], state=opens), "EV-01", step=1, device="car")


# --- EV-02 ------------------------------------------------------------------


@pytest.mark.parametrize("soc", [[2.0, 1.9], [19.5, 20.1]])
def test_ev_02_leaves_its_range(soc: list[float]) -> None:
    assert_breaks(_case(soc[0], soc, **_V2H), "EV-02", step=1, device="car")


@pytest.mark.parametrize(
    ("start", "soc", "step"),
    [
        (0.5, [0.4, 2.0], 0),  # moves further away
        (0.5, [0.5, 2.0], 0),  # stays where it is
        (0.5, [1.5, 2.0], 0),  # recovers at two thirds of the power it needs
        (20.5, [20.5, 20.0], 0),
        (0.5, [2.0, 1.9], 1),  # leaves again after it recovered
    ],
)
def test_ev_02_a_car_out_of_range_must_recover(start: float, soc: list[float], step: int) -> None:
    assert check(_case(0.5, [2.0, 2.0, 3.0], **_V2H)) == []
    assert_breaks(_case(start, soc, **_V2H), "EV-02", step=step, device="car")


def test_ev_02_a_car_that_cannot_recover_may_rest() -> None:
    """A charger without V2H cannot empty a car, and none can charge an absent one."""
    assert check(_case(20.5, [20.5, 20.5])) == []
    low = {"min_soc_kwh": 4.0}
    assert check(_case(0.5, [0.5, 2.5], state={"window_earliest": _after(15)}, **low)) == []
    assert check(_case(0.5, [2.5, 2.5], state={"window_latest": _after(15)}, **low)) == []
    assert_breaks(_case(20.5, [20.6]), "EV-02", step=0, device="car")


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_ev_02_power_above_all_segments(sign: float) -> None:
    # The charge changes by what 8 kW gives, so only the power is wrong.
    case = _case(9.0, [9.0, 9.0 - 2.0 * sign], [0.0, sign * 8.1], **_V2H)
    assert_breaks(case, "EV-02", step=1, device="car")


def test_ev_02_discharges_without_discharge_segments() -> None:
    assert check(_case(5.0, [4.0], **_V2H)) == []
    # The charge stays the same, because this car has no way to give energy.
    assert_breaks(_case(5.0, [5.0], [4.0]), "EV-02", step=0, device="car")


# --- EV-03 ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("power", "soc", "valid"),
    [
        (-8.0, 6.8, True),  # 8 kW for a quarter hour is 2 kWh, of which 1.8 arrives
        (8.0, 5.0 - 2.0 / 0.9, True),
        (-8.0, 7.0, False),  # charging without its losses
        (8.0, 3.0, False),
        (0.0, 4.9, False),  # loses energy at rest, as when it does both at once
    ],
)
def test_ev_03_charge_does_not_follow_power(power: float, soc: float, valid: bool) -> None:
    lossy = [{"power_max_kw": 8.0, "efficiency": 0.9}]
    fields = {"charge_segments": lossy, "discharge_segments": lossy}
    case = _case(5.0, [5.0, soc], [0.0, power], **fields)
    if valid:
        assert check(case) == []
    else:
        assert_breaks(case, "EV-03", step=1, device="car")


def test_ev_03_state_of_charge_is_missing() -> None:
    case = _case(5.0, [5.0, 5.0])
    case.result.schedule[1].devices["car"].soc_kwh = None
    assert_breaks(case, "EV-03", step=1, device="car")


@pytest.mark.parametrize(("soc", "step"), [(None, 0), ([5.0, 5.5], 1)], ids=["none", "moves"])
def test_ev_03_an_idle_schedule_has_no_charge_or_a_wrong_one(
    soc: list[float] | None, step: int
) -> None:
    def idle(charge: list[float] | None) -> Case:
        rest = {"car": ("ev_charger", [0.0, 0.0], charge)}
        result = schedule([0.0, 0.0], rest, dispatch_suppressed=True)
        return replace(_case(5.0, [5.0, 5.0]), result=result)

    assert check(idle([5.0, 5.0])) == []
    assert_breaks(idle(soc), "EV-03", step=step, device="car")


# --- EV-04 ------------------------------------------------------------------


def _leaves(target: float, minutes: float, **fields: Any) -> dict[str, Any]:
    return {"target_soc_kwh": target, "window_latest": _after(minutes)} | fields


@pytest.mark.parametrize(
    ("minutes", "step"),
    [(30, 1), (44, 1), (45, 2)],  # the last step that has ended when the car leaves
)
def test_ev_04_leaves_below_its_target(minutes: float, step: int) -> None:
    reached = [5.0] * step + [7.0]
    assert check(_case(5.0, [*reached, 7.0], state=_leaves(7.0, minutes))) == []
    short = [5.0] * step + [6.9]
    case = _case(5.0, [*short, 6.9], state=_leaves(7.0, minutes))
    assert_breaks(case, "EV-04", step=step, device="car")


@pytest.mark.parametrize(
    ("state", "reachable", "fields"),
    [
        # Two steps of 2 kWh.
        (_leaves(20.0, 30), [7.0, 9.0], {}),
        # Only the second step lies within the window.
        (_leaves(20.0, 30, window_earliest=_after(10)), [5.0, 7.0], {}),
        # Half of the power at 1.0 and half at 0.5 stores 1.5 kWh per step.
        (
            _leaves(20.0, 30),
            [6.5, 8.0],
            {"charge_segments": [{"power_max_kw": 4.0, "efficiency": e} for e in (0.5, 1.0)]},
        ),
        # The limit falls by 1 kW per kWh from 4 kWh: 7 kW at 5 kWh gives 1.75
        # kWh, then 5.25 kW at 6.75 kWh gives 1.3125 kWh.
        (
            _leaves(11.0, 30),
            [6.75, 8.0625],
            {"capacity_kwh": 11.0, "reduce_charge_above_soc_kwh": 4.0, "reduce_charge_min_kw": 1.0},
        ),
        # The car cannot hold more than its capacity.
        (_leaves(20.0, 30), [6.0, 7.5], {"capacity_kwh": 7.5}),
    ],
    ids=["power", "window", "segments", "derating", "capacity"],
)
def test_ev_04_a_target_out_of_reach_is_approached_as_far_as_possible(
    state: dict[str, Any], reachable: list[float], fields: dict[str, Any]
) -> None:
    full = [-8.0, -8.0]
    if "segments" not in str(fields):
        full = [(a - b) * 4.0 for a, b in zip([5.0, *reachable], reachable, strict=False)]
    assert check(_case(5.0, reachable, full, state, **fields)) == []
    # Stop a little early in the last step. The least efficient segment gives way.
    short = [reachable[0], reachable[1] - 0.01]
    power = [full[0], full[1] + (0.08 if "segments" in str(fields) else 0.04)]
    assert_breaks(_case(5.0, short, power, state, **fields), "EV-04", step=1, device="car")


def test_ev_04_allows_1_wh_only_when_the_target_is_out_of_reach() -> None:
    """Two steps give the car 4 kWh, so it can have 9 kWh and not 9.5 kWh."""

    def case(target: float, missing_kwh: float) -> Case:
        return _case(5.0, [7.0, 9.0 - missing_kwh], state=_leaves(target, 30))

    assert check(case(9.5, 0.0009)) == []
    assert_breaks(case(9.5, 0.0011), "EV-04", step=1, device="car")
    assert_breaks(case(9.0, 0.0002), "EV-04", step=1, device="car")


@pytest.mark.parametrize(
    ("fields", "start", "soc"),
    [
        # A step at 4 kW gives 1 kWh, which no longer fits.
        ({"min_charge_kw": 4.0}, 19.1, [19.1, 19.1]),
        # Only at 8 kW, so 2 kWh per step.
        ({"min_charge_kw": 8.0}, 17.0, [17.0, 19.0]),
        # A V2H car need not make room by discharging first.
        (_V2H | {"min_charge_kw": 4.0}, 19.1, [19.1, 19.1]),
    ],
)
def test_ev_04_a_minimum_power_can_put_the_target_out_of_reach(
    fields: dict[str, Any], start: float, soc: list[float]
) -> None:
    assert check(_case(start, soc, state=_leaves(20.0, 30), **fields)) == []


@pytest.mark.parametrize(
    ("fields", "start"),
    [
        ({"min_charge_kw": 4.0}, 19.0),  # one step at the minimum just fits
        ({"min_charge_kw": 8.0}, 17.0),
        (_V2H | {"min_charge_kw": 4.0}, 19.0),
    ],
)
def test_ev_04_a_minimum_power_does_not_excuse_a_reachable_target(
    fields: dict[str, Any], start: float
) -> None:
    case = _case(start, [start, start], state=_leaves(20.0, 30), **fields)
    assert_breaks(case, "EV-04", step=1, device="car")


def test_ev_04_a_car_that_leaves_just_after_the_horizon_needs_its_target() -> None:
    # The last step of the horizon is also the last whole step before it leaves.
    assert check(_case(5.0, [5.0, 7.0], state=_leaves(7.0, 44))) == []
    case = _case(5.0, [5.0, 6.0], state=_leaves(7.0, 44))
    assert_breaks(case, "EV-04", step=1, device="car")


def test_ev_04_a_connection_that_is_full_excuses_a_target_that_is_missed() -> None:
    # 5 kW gives 1.25 kWh in a step. The charger alone could give 2 kWh.
    def case(power: list[float]) -> Case:
        soc = [5.0 - power[0] / 4.0, 5.0 - sum(power) / 4.0]
        made = _case(5.0, soc, power, _leaves(8.0, 30))
        grid = made.config.grid.model_copy(update={"import_limit_kw": 5.0})
        return replace(made, config=made.config.model_copy(update={"grid": grid}))

    assert check(case([-5.0, -5.0])) == []
    assert_breaks(case([-5.0, -4.0]), "EV-04", step=1, device="car")


def test_ev_04_a_car_may_not_leave_with_less_than_it_had() -> None:
    """It cannot be charged before it leaves, but V2H could still empty it."""
    state = _leaves(9.0, 15, window_earliest=_after(15))
    assert check(_case(5.0, [5.0], state=state, **_V2H)) == []
    assert_breaks(_case(5.0, [4.0], state=state, **_V2H), "EV-04", step=0, device="car")


@pytest.mark.parametrize(
    "state",
    [
        _leaves(9.0, -15),  # an old deadline that is still on the broker
        _leaves(9.0, 10),  # leaves before the first step ends
        _leaves(9.0, 60),  # leaves after the horizon
        _leaves(9.0, 30, available=False),
        {"target_soc_kwh": 9.0},
    ],
)
def test_ev_04_no_target_applies(state: dict[str, Any]) -> None:
    soc = [5.0, 5.0] if state.get("available", True) else None
    assert check(_case(5.0, soc, [0.0, 0.0], state=state)) == []


# --- EV-05 and EV-06 --------------------------------------------------------

# From 8 kW at 12 kWh to 1 kW at 19 kWh: 1 kW less for each kWh.
_TAPER = {"capacity_kwh": 19.0, "reduce_charge_above_soc_kwh": 12.0, "reduce_charge_min_kw": 1.0}


@pytest.mark.parametrize(("start", "limit"), [(12.0, 8.0), (15.0, 5.0), (18.0, 2.0)])
def test_ev_05_charges_above_the_derated_limit(start: float, limit: float) -> None:
    assert check(_case(start, [start + limit / 4], **_TAPER)) == []
    if limit < 8.0:
        above = _case(start, [start + limit / 4 + 0.01], **_TAPER)
        assert_breaks(above, "EV-05", step=0, device="car")


@pytest.mark.parametrize(
    ("field", "power"), [("min_charge_kw", -3.9), ("min_discharge_kw", 3.9)]
)
def test_ev_05_runs_below_its_minimum_power(field: str, power: float) -> None:
    fields = _V2H | {field: 4.0}
    assert check(_case(8.0, [8.0, 8.0 - power / 3.9], **fields)) == []
    # The other direction has no minimum.
    assert check(_case(8.0, [8.0 + power / 4], **fields)) == []
    case = _case(8.0, [8.0, 8.0 - power / 4], **fields)
    assert_breaks(case, "EV-05", step=1, device="car")


def test_ev_05_the_minimum_does_not_apply_where_the_limit_is_lower() -> None:
    fields = _TAPER | {"min_charge_kw": 4.0}
    # At 16.5 kWh the limit is 2.5 kW, at 15.5 kWh it is 4.5 kW.
    assert check(_case(16.5, [16.7], **fields)) == []
    assert_breaks(_case(15.5, [15.7], **fields), "EV-05", step=0, device="car")


def _pair(right: list[float], *, left_v2h: bool = True) -> Case:
    """Two cars, of which the left one charges in both steps."""
    left = [-2.0, -2.0]
    cars = {"left": _car(**(_V2H if left_v2h else {})), "right": _car(**_V2H)}
    return Case(
        config=household(ev_chargers=cars),
        bundle=bundle(
            2, ev_inputs={n: {"soc_kwh": 5.0, "available": True} for n in ("left", "right")}
        ),
        result=schedule(
            [-(a + b) for a, b in zip(left, right, strict=True)],
            {
                "left": ("ev_charger", left, [5.5, 6.0]),
                "right": ("ev_charger", right, [5.0 - right[0] / 4, 5.0 - sum(right) / 4]),
            },
        ),
    )


def test_ev_06_cars_in_opposite_directions() -> None:
    assert check(_pair([-2.0, 0.0])) == []
    assert_breaks(_pair([-2.0, 1.0]), "EV-06", step=1)


def test_ev_06_a_car_without_v2h_may_be_charged_from_another() -> None:
    assert check(_pair([-2.0, 1.0], left_v2h=False)) == []


# --- Solved schedules -------------------------------------------------------

_SEGMENTS = [{"power_max_kw": 4.0, "efficiency": 0.95}, {"power_max_kw": 4.0, "efficiency": 0.85}]
_LOSSY = {"charge_segments": _SEGMENTS}
_BOTH_WAYS = _LOSSY | {"discharge_segments": _SEGMENTS}
_BOTH_MINIMA = {"min_charge_kw": 1.5, "min_discharge_kw": 1.0}
_PRICES = [0.10, 0.10, 0.40, 0.45, 0.10, 0.05, 0.50, 0.40] * 2


def _solved(cars: dict[str, dict[str, Any]], states: dict[str, dict[str, Any]], **inputs: Any) -> Case:
    """Solve a house with a 1 kW load and the given cars, by default at 8 kWh."""
    config = household(
        ev_chargers=cars,
        static_loads={"house": {}},
        grid={"import_limit_kw": 30.0, "export_limit_kw": 30.0},
        solver={"threads": 1},
    )
    state = {name: {"soc_kwh": 8.0, "available": True} | s for name, s in states.items()}
    prices = inputs.pop("prices", _PRICES)
    inputs = {"export_prices": [p - 0.02 for p in prices], "load": 1.0} | inputs
    return solve(config, bundle(len(prices), prices=prices, ev_inputs=state, **inputs))


@pytest.mark.parametrize("other", [None, {}, {"soc_kwh": 15.0}, {"available": False}])
@pytest.mark.parametrize(
    ("fields", "state"),
    [
        (_LOSSY, _leaves(18.0, 200, window_earliest=_after(40))),
        (_LOSSY | {"min_charge_kw": 1.5}, _leaves(18.0, 200)),
        (_BOTH_WAYS, {}),
        (_BOTH_WAYS | _BOTH_MINIMA, _leaves(15.0, 125)),
        (_BOTH_WAYS | _TAPER | _BOTH_MINIMA, _leaves(18.5, 200)),
    ],
    ids=["window", "minimum", "v2h", "v2h-minimum", "v2h-derated"],
)
def test_solved_ev_schedules_are_valid(
    fields: dict[str, Any], state: dict[str, Any], other: dict[str, Any] | None
) -> None:
    """One car, or two of the same kind of which the other has no wishes."""
    states = {"car": state} | ({} if other is None else {"other": other})
    case = _solved({name: _car(**fields) for name in states}, states)
    # A car that never moves would pass most rules without testing them.
    assert any(abs(sp.kw) > 0.5 for _, sp in case.setpoints("car"))
    assert_valid(arbitrated(case))
    assert_valid(arbitrated(idle_version(case)))


def _asked(
    soc: float,
    target: float,
    *,
    others: dict[str, tuple[float, float]] | None = None,
    load_kw: float = 0.5,
    grid: dict[str, float] | None = None,
    **fields: Any,
) -> tuple[Case, float]:
    """Solve for a car that leaves in an hour, from the payload with the wish of the user.

    ``others`` adds cars of the same kind that leave at the same time, each with
    its charge and its target.

    Returns:
        The case and the target after the clamp. The case holds the target as it
        was asked, so the validator works out by itself what is reachable. A
        clamp that asks too little would leave the car short of that.
    """
    wishes = {"car": (soc, target)} | (others or {})
    cars = {name: _car(**fields) | {"inputs": {"soc": {"unit": "kwh"}}} for name in wishes}
    config = household(
        ev_chargers=cars,
        static_loads={"house": {}},
        solver={"threads": 1},
        grid=grid or {"import_limit_kw": 30.0, "export_limit_kw": 30.0},
    )
    state = ReadinessState(config)
    now = datetime.now(T0.tzinfo)
    hours = [now + timedelta(hours=h) for h in range(4)]
    prices = [PriceStep(ts=t, import_eur_per_kwh=0.25, export_eur_per_kwh=0.05) for t in hours]
    state.update("mimir/input/prices", prices)
    state.update(
        "mimir/input/baseload/house/forecast", [PowerForecastStep(ts=t, kw=load_kw) for t in hours]
    )
    leaves = (now + timedelta(hours=1)).isoformat()
    for name, (has, wants) in wishes.items():
        payload = f'{{"soc": {has}, "target_soc_kwh": {wants}, "window_latest": "{leaves}"}}'
        state.update(f"mimir/input/ev/{name}/soc", parse_ev_inputs(payload.encode()))
        state.update(f"mimir/input/ev/{name}/plugged_in", True)
    clamped = state.snapshot()

    car: EvInputs = clamped.ev_inputs["car"]
    assert car.target_soc_kwh is not None
    asked = {
        name: clamped.ev_inputs[name].model_copy(update={"target_soc_kwh": wants})
        for name, (_, wants) in wishes.items()
    }
    case = Case(
        config=config,
        bundle=clamped.model_copy(update={"ev_inputs": asked}),
        result=build_and_solve(clamped, config),
    )
    return case, car.target_soc_kwh


@pytest.mark.parametrize("fields", [_LOSSY, _LOSSY | _TAPER], ids=["plain", "derated"])
def test_a_target_out_of_reach_is_met_as_far_as_possible(fields: dict[str, Any]) -> None:
    case, clamped = _asked(10.0, 19.0, **fields)
    assert clamped < 18.0
    assert_valid(case)


@pytest.mark.parametrize(
    ("soc", "target", "clamped"),
    [
        (19.9, 20.0, 19.9),  # one step at the minimum gives 0.32 to 0.36 kWh
        (19.9, 19.95, 19.9),
        (19.5, 20.0, 20.0),
        (19.5, 19.55, 19.55),  # may end above the target, so there is no problem
    ],
)
def test_solved_target_just_above_the_charge_is_valid(
    soc: float, target: float, clamped: float
) -> None:
    """A car that is almost full must not cost the house its schedule."""
    case, got = _asked(soc, target, **_LOSSY, min_charge_kw=1.5)
    assert got == pytest.approx(clamped)
    assert_valid(case)


@pytest.mark.parametrize(
    "house",
    [
        {},
        # Nothing can take the energy of a discharging car.
        {"load_kw": 0.0, "grid": {"import_limit_kw": 30.0, "export_limit_kw": 0.0}},
        # Another V2H car needs every step to charge, and they share one direction.
        {"others": {"other": (8.0, 20.0)}},
    ],
    ids=["ordinary", "no outlet", "beside a charging car"],
)
def test_solved_v2h_car_that_is_almost_full_is_valid(house: dict[str, Any]) -> None:
    """It could make room by discharging first, but that is not asked of it."""
    case, got = _asked(19.9, 20.0, **_BOTH_WAYS, min_charge_kw=1.5, **house)
    assert got == pytest.approx(19.9)
    assert_valid(case)
    # One step at the minimum just fits, so this target is met in full.
    case, got = _asked(19.6, 20.0, **_BOTH_WAYS, min_charge_kw=1.5, **house)
    assert got == pytest.approx(20.0)
    assert_valid(case)


# Lossless at 8 kW, so a step at full power gives 2 kWh and one at 4 kW gives 1 kWh.
_AT_4 = {"min_charge_kw": 4.0}
_FIXED = {"min_charge_kw": 8.0}


@pytest.mark.parametrize(
    ("fields", "start", "window", "reachable"),
    [
        (_AT_4, 19.0, (0, 1), 20.0),
        (_AT_4, 19.01, (0, 4), 19.01),
        (_AT_4, 5.0, (0, 2), 9.0),  # limited by time, not by the minimum
        (_AT_4, 5.0, (1, 2), 7.0),
        # Whole steps of 2 kWh, which pass 20 kWh from 19 kWh.
        (_FIXED, 15.0, (0, 4), 19.0),
        (_FIXED, 16.0, (0, 4), 20.0),
        # 1.8 to 2 kWh per step: two steps give at most 19.5, three at least 20.9 kWh.
        ({"min_charge_kw": 7.2}, 15.5, (0, 4), 19.5),
        # Charging inefficiently stores the least: 0.5 kWh at 4 kW.
        (
            _AT_4 | {"charge_segments": [{"power_max_kw": 4.0, "efficiency": e} for e in (1.0, 0.5)]},
            19.5,
            (0, 1),
            20.0,
        ),
        (
            _AT_4 | {"charge_segments": [{"power_max_kw": 4.0, "efficiency": e} for e in (1.0, 0.5)]},
            19.51,
            (0, 4),
            19.51,
        ),
        # The limit is 20 kW minus the charge. Above 16 kWh it lies below the
        # minimum, which then does not apply.
        (_TAPER | _AT_4, 18.9, (0, 1), 19.0),
        (_TAPER | _AT_4, 15.5, (0, 2), 17.46875),
        # This taper ends at 1 kW, and the minimum of 0.8 kW gives 0.2 kWh.
        (_TAPER | {"min_charge_kw": 0.8}, 18.9, (0, 4), 18.9),
        (_TAPER | {"min_charge_kw": 0.8}, 18.7, (0, 4), 19.0),
        # A V2H car could give some energy first, but that does not count.
        (_V2H | _AT_4, 19.5, (0, 4), 19.5),
        (_V2H | _AT_4, 19.0, (0, 1), 20.0),
        # The charger never reaches this minimum, so it cannot charge.
        ({"min_charge_kw": 9.0}, 5.0, (0, 4), 5.0),
    ],
)
def test_the_highest_reachable_charge(
    fields: dict[str, Any], start: float, window: tuple[int, int], reachable: float
) -> None:
    """What whole steps can reach by the departure, checked against the solver.

    ``window`` is the first step that may charge and the number of steps.
    """
    first, steps = window
    config = household(ev_chargers={"car": _car(**fields)}).ev_chargers["car"]
    capacity = config.capacity_kwh

    assert reachable_soc_kwh(config, start, steps - first, 0.25) == pytest.approx(reachable)

    def solved(target: float) -> Case:
        leaves = _leaves(target, 15 * steps, window_earliest=_after(15 * first))
        return _solved({"car": _car(**fields)}, {"car": {"soc_kwh": start} | leaves})

    assert_valid(solved(reachable))
    if reachable < capacity:
        if not config.discharge_segments:
            # The solver finds no more either, when it may miss the target.
            short = solved(reachable + 0.01)
            assert short.result.schedule[steps - 1].devices["car"].soc_kwh == pytest.approx(
                reachable, abs=1e-3
            )
        # The validator still accepts a schedule for a target out of reach.
        met = solved(reachable)
        cars = {"car": met.bundle.ev_inputs["car"].model_copy(update={"target_soc_kwh": capacity})}
        assert_valid(
            Case(
                config=met.config,
                bundle=met.bundle.model_copy(update={"ev_inputs": cars}),
                result=met.result,
            )
        )


@pytest.mark.parametrize(
    ("other", "state"),
    [
        ({}, _leaves(11.5, 30)),  # must charge, which makes the full car charge too
        ({"min_discharge_kw": 1.0}, {"soc_kwh": 2.0}),  # empty, so neither can move
    ],
    ids=["charging", "empty"],
)
def test_solved_full_car_with_one_minimum_can_rest_beside_another(
    other: dict[str, Any], state: dict[str, Any]
) -> None:
    cars = {"full": _car(**_BOTH_WAYS, min_charge_kw=1.5), "other": _car(**_BOTH_WAYS, **other)}
    case = _solved(cars, {"full": {"soc_kwh": 20.0}, "other": state})
    assert_valid(case)


@pytest.mark.parametrize(
    ("minimum", "other", "prices", "direction"),
    [
        # The other car must charge while energy is dear.
        ("min_charge_kw", _leaves(11.5, 30), [0.60, 0.60, 0.05, 0.05], -1.0),
        # The other car sells while energy is dear. For the first one the wear
        # costs more than that gives.
        ("min_discharge_kw", {"soc_kwh": 15.0}, [0.60, 0.60, 0.05, 0.05], 1.0),
    ],
    ids=["charging", "discharging"],
)
def test_solved_car_with_one_minimum_is_not_forced_to_run(
    minimum: str, other: dict[str, Any], prices: list[float], direction: float
) -> None:
    """It has room to follow the direction of the other car, but nothing to gain."""
    cars = {
        "car": _car(**_BOTH_WAYS, wear_cost_eur_per_kwh=2.0) | {minimum: 1.5},
        "other": _car(**_BOTH_WAYS),
    }
    case = _solved(cars, {"car": {}, "other": other}, prices=prices)
    moves = [sp.kw * direction for _, sp in case.setpoints("other")]
    assert max(moves) > 0.5
    assert all(abs(sp.kw) < 1e-6 for _, sp in case.setpoints("car"))
    assert_valid(case)


def test_solved_car_without_v2h_is_charged_from_another() -> None:
    """The first car must charge while prices are high, and the other supplies it."""
    cars = {"car": _car(**_LOSSY), "other": _car(**_BOTH_WAYS)}
    states = {"car": _leaves(11.0, 30), "other": {"soc_kwh": 15.0}}
    case = _solved(cars, states, prices=[0.6, 0.6, 0.05, 0.05], export_prices=0.0)
    first = {name: next(case.setpoints(name))[1].kw for name in cars}
    assert first["car"] < -0.5 and first["other"] > 0.5
    assert_valid(case)


def test_solved_car_that_is_almost_full_is_valid() -> None:
    """With CBC's preprocessing, a car without V2H was reported to discharge in this house."""
    config = household(
        ev_chargers={"car": _car(charge_segments=[{"power_max_kw": 3.7, "efficiency": 0.9}])},
        pv_arrays={"roof": {"max_power_kw": 4.0, "capabilities": {"on_off": True}}},
        static_loads={"house": {}},
        grid={"import_limit_kw": 30.0, "export_limit_kw": 30.0},
        solver={"threads": 1},
    )
    sun = [4.0, 0.0, 4.0, 0.07, 0.0, 1.73, 0.0, 3.19, 3.21, 0.0, 3.34, 1.55, 1.52, 1.75, 3.12, 4.0]
    prices = [0.18, 0.16, -0.1, 0.24, 0.16, 0.27, 0.17, 0.45, 0.31, 0.29, 0.03, 0.15, 0.47, 0.11, 0.0, 0.13]
    export = [0.16, 0.14, -0.2, 0.14, 0.14, 0.25, 0.07, 0.43, 0.21, 0.27, 0.01, 0.05, 0.37, 0.09, -0.02, 0.11]
    inputs = bundle(
        16,
        load=1.0,
        pv=sun,
        prices=prices,
        export_prices=export,
        ev_inputs={"car": {"soc_kwh": 19.9, "available": True}},
    )
    assert_valid(solve(config, inputs))
