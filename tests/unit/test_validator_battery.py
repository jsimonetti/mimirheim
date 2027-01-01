"""Tests for the BAT rules of the validator.

Every rule is shown to fail on a schedule that breaks only that rule. The
schedules are written by hand, so these tests do not depend on the solver. The
last tests validate solved schedules, to show that the rules accept what the
solver is meant to produce.

The hand-written battery is 10 kWh with 1.0 kWh as its minimum, and moves at
most 4 kW without losses. At 4 kW it gains or loses exactly 1 kWh per step.
"""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from tests.validator import Case, assert_valid
from tests.validator_support import (
    T0,
    assert_breaks,
    bundle,
    check,
    household,
    idle_version,
    schedule,
    solve,
)

_LOSSLESS = [{"power_max_kw": 4.0, "efficiency": 1.0}]


def _battery(**fields: Any) -> dict[str, Any]:
    base = {
        "capacity_kwh": 10.0,
        "min_soc_kwh": 1.0,
        "charge_segments": _LOSSLESS,
        "discharge_segments": _LOSSLESS,
    }
    return {key: value for key, value in (base | fields).items() if value is not None}


def _case(start: float, soc: list[float], power: list[float] | None = None, **fields: Any) -> Case:
    """One battery whose charge follows ``soc``, with the grid as its only source.

    Power is what a lossless battery needs for that, unless ``power`` gives it.
    The keywords ``last_full_utc`` and ``care`` set the state of the full-charge
    policy; the others are fields of the battery's configuration.
    """
    state = {"soc_kwh": start, "last_full_utc": fields.pop("last_full_utc", None)}
    care = fields.pop("care", None)
    if power is None:
        power = [(a - b) * 4.0 for a, b in zip([start, *soc], soc, strict=False)]
    return Case(
        config=household(batteries={"bat": _battery(**fields)}),
        bundle=bundle(len(soc), battery_inputs={"bat": state}),
        result=schedule(
            [-kw for kw in power],
            {"bat": ("battery", power, soc)},
            battery_care={"bat": care} if care else {},
        ),
    )


def test_a_correct_battery_schedule_has_no_violations() -> None:
    assert check(_case(5.0, [6.0, 6.0, 5.0, 4.5])) == []


# --- BAT-01 -----------------------------------------------------------------


@pytest.mark.parametrize("soc", [[1.0, 0.9], [9.5, 10.1]])
def test_bat_01_leaves_its_range(soc: list[float]) -> None:
    assert_breaks(_case(soc[0], soc), "BAT-01", step=1, device="bat")


@pytest.mark.parametrize(
    ("start", "soc"), [(0.5, [1.5, 2.5, 3.0]), (0.5, [1.5, 2.5, 3.5]), (12.5, [11.5, 10.5, 10.0])]
)
def test_bat_01_a_battery_outside_its_range_may_recover(start: float, soc: list[float]) -> None:
    assert check(_case(start, soc, min_soc_kwh=3.0)) == []


def test_bat_01_a_battery_recovers_as_fast_as_it_can() -> None:
    assert_breaks(_case(0.5, [1.4, 2.4], min_soc_kwh=3.0), "BAT-01", step=0, device="bat")
    assert_breaks(_case(12.5, [11.5, 10.6]), "BAT-01", step=1, device="bat")


def test_bat_01_with_a_curve_the_fastest_is_not_always_full_power() -> None:
    # 2 kW at 95 percent stores more than 4 kW at 40 percent.
    curve = [{"power_kw": p, "efficiency": e} for p, e in ((0.0, 0.8), (2.0, 0.95), (4.0, 0.4))]
    curves = {"charge_efficiency_curve": curve, "discharge_efficiency_curve": curve}
    fields = curves | {"charge_segments": None, "discharge_segments": None, "min_soc_kwh": 3.0}
    assert check(_case(0.5, [0.975], [-2.0], **fields)) == []
    assert_breaks(_case(0.5, [0.9], [-4.0], **fields), "BAT-01", step=0, device="bat")


def test_bat_01_a_battery_waits_when_the_connection_is_full() -> None:
    case = _case(0.5, [0.75, 1.0], min_soc_kwh=3.0)
    grid = case.config.grid.model_copy(update={"import_limit_kw": 1.0})
    full = replace(case, config=case.config.model_copy(update={"grid": grid}))
    assert check(full) == []
    # With a little room left it must use that.
    grid = grid.model_copy(update={"import_limit_kw": 1.1})
    roomy = replace(case, config=case.config.model_copy(update={"grid": grid}))
    assert_breaks(roomy, "BAT-01", step=0, device="bat")


def test_bat_01_a_battery_waits_while_another_recovers_the_other_way() -> None:
    def case(low: list[float], high: list[float]) -> Case:
        power = {
            name: [(a - b) * 4.0 for a, b in zip([start, *soc], soc, strict=False)]
            for name, start, soc in (("low", 0.5, low), ("high", 11.0, high))
        }
        return Case(
            config=household(batteries={"low": _battery(), "high": _battery()}),
            bundle=bundle(2, battery_inputs={"low": {"soc_kwh": 0.5}, "high": {"soc_kwh": 11.0}}),
            result=schedule(
                [-a - b for a, b in zip(*power.values(), strict=True)],
                {"low": ("battery", power["low"], low), "high": ("battery", power["high"], high)},
            ),
        )

    assert check(case([1.0, 1.0], [11.0, 10.0])) == []
    assert check(case([0.5, 1.0], [10.0, 10.0])) == []
    assert_breaks(case([0.5, 1.0], [11.0, 11.0]), "BAT-01", step=0, device="low")


@pytest.mark.parametrize(
    ("start", "soc", "step"),
    [
        (0.5, [0.4, 1.0], 0),  # moves further away
        (0.5, [0.5, 1.0], 0),  # stays where it is
        (10.5, [10.6, 10.0], 0),
        (0.5, [1.0, 0.9], 1),  # leaves again after it recovered
    ],
)
def test_bat_01_a_battery_out_of_range_must_recover(
    start: float, soc: list[float], step: int
) -> None:
    assert_breaks(_case(start, soc), "BAT-01", step=step, device="bat")


# --- BAT-02 and BAT-03 ------------------------------------------------------


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_bat_02_power_above_all_segments(sign: float) -> None:
    # The charge changes by what 4 kW gives, so only the power is wrong.
    case = _case(5.0, [5.0, 5.0 - sign], [0.0, sign * 4.1])
    assert_breaks(case, "BAT-02", step=1, device="bat")


def test_bat_02_power_above_the_efficiency_curve() -> None:
    curve = [{"power_kw": 0.0, "efficiency": 1.0}, {"power_kw": 4.0, "efficiency": 1.0}]
    fields = {"charge_segments": None, "charge_efficiency_curve": curve}
    fields |= {"discharge_segments": None, "discharge_efficiency_curve": curve}
    assert check(_case(5.0, [6.0], **fields)) == []
    assert_breaks(_case(5.0, [6.0], [-4.1], **fields), "BAT-02", step=0, device="bat")


@pytest.mark.parametrize(
    ("power", "soc"),
    [
        (0.0, 4.9),  # loses energy at rest, as when it charges and discharges at once
        (0.0, 5.1),
        (-4.0, 6.0),  # charging without its losses
        (4.0, 4.0),  # discharging without its losses
        (-4.0, 5.8),  # losing more than configured
    ],
)
def test_bat_03_charge_does_not_follow_power(power: float, soc: float) -> None:
    segments = [{"power_max_kw": 4.0, "efficiency": 0.9}]
    lossy = {"charge_segments": segments, "discharge_segments": segments}
    case = _case(5.0, [5.0, soc], [0.0, power], **lossy)
    assert_breaks(case, "BAT-03", step=1, device="bat")


@pytest.mark.parametrize(
    ("power", "soc"),
    [(-4.0, 5.9), (4.0, 5.0 - 1.0 / 0.9)],  # 4 kW for a quarter hour is 1 kWh
)
def test_bat_03_accepts_the_configured_losses(power: float, soc: float) -> None:
    segments = [{"power_max_kw": 4.0, "efficiency": 0.9}]
    lossy = {"charge_segments": segments, "discharge_segments": segments}
    assert check(_case(5.0, [soc], [power], **lossy)) == []


@pytest.mark.parametrize(
    ("soc", "valid"),
    # 2 kW for a quarter hour, all at 0.8 stores 0.4 kWh, all at 1.0 stores 0.5 kWh.
    [(5.39, False), (5.4, True), (5.45, True), (5.5, True), (5.51, False)],
)
def test_bat_03_allows_any_division_over_segments(soc: float, valid: bool) -> None:
    segments = [{"power_max_kw": 2.0, "efficiency": e} for e in (0.8, 1.0)]
    case = _case(5.0, [soc], [-2.0], charge_segments=segments)
    if valid:
        assert check(case) == []
    else:
        assert_breaks(case, "BAT-03", step=0, device="bat")


@pytest.mark.parametrize(
    ("power", "soc"),
    # Halfway between 2 kW at 0.8 and 4 kW at 1.0 the cells take (1.6 + 4.0) / 2 = 2.8 kW,
    # or give (2.5 + 4.0) / 2 = 3.25 kW. Interpolating the efficiency would give 2.7 kW.
    [(-3.0, 5.0 + 2.8 / 4), (3.0, 5.0 - 3.25 / 4)],
)
def test_bat_03_interpolates_a_curve(power: float, soc: float) -> None:
    curve = [{"power_kw": p, "efficiency": e} for p, e in ((0.0, 0.5), (2.0, 0.8), (4.0, 1.0))]
    fields = {"charge_segments": None, "charge_efficiency_curve": curve}
    fields |= {"discharge_segments": None, "discharge_efficiency_curve": curve}
    assert check(_case(5.0, [soc], [power], **fields)) == []
    assert_breaks(_case(5.0, [soc + 0.01], [power], **fields), "BAT-03", step=0, device="bat")


def test_bat_03_state_of_charge_is_missing() -> None:
    case = _case(5.0, [5.0, 5.0])
    case.result.schedule[1].devices["bat"].soc_kwh = None
    assert_breaks(case, "BAT-03", step=1, device="bat")


@pytest.mark.parametrize(("soc", "step"), [(None, 0), ([5.0, 5.5], 1)], ids=["none", "moves"])
def test_bat_03_an_idle_schedule_has_no_charge_or_a_wrong_one(
    soc: list[float] | None, step: int
) -> None:
    def idle(charge: list[float] | None) -> Case:
        rest = {"bat": ("battery", [0.0, 0.0], charge)}
        result = schedule([0.0, 0.0], rest, dispatch_suppressed=True)
        return replace(_case(5.0, [5.0, 5.0]), result=result)

    assert check(idle([5.0, 5.0])) == []
    assert_breaks(idle(soc), "BAT-03", step=step, device="bat")


# --- BAT-04 to BAT-06 -------------------------------------------------------

_CHARGE_TAPER = {"reduce_charge_above_soc_kwh": 8.0, "reduce_charge_min_kw": 1.0}
_DISCHARGE_TAPER = {"reduce_discharge_below_soc_kwh": 3.0, "reduce_discharge_min_kw": 1.0}


@pytest.mark.parametrize(
    ("start", "power", "fields"),
    [
        (8.0, -4.0, _CHARGE_TAPER),
        (9.0, -2.5, _CHARGE_TAPER),  # halfway between 4 kW and 1 kW
        (3.0, 4.0, _DISCHARGE_TAPER),
        (2.0, 2.5, _DISCHARGE_TAPER),
    ],
)
def test_bat_04_derated_power(start: float, power: float, fields: dict[str, float]) -> None:
    soc = start - power / 4
    assert check(_case(start, [soc], [power], **fields)) == []
    if abs(power) < 4.0:
        above = power * 1.04
        assert_breaks(
            _case(start, [start - above / 4], [above], **fields), "BAT-04", step=0, device="bat"
        )


@pytest.mark.parametrize(
    ("field", "power"), [("min_charge_kw", -0.9), ("min_discharge_kw", 0.9)]
)
def test_bat_05_runs_below_its_minimum_power(field: str, power: float) -> None:
    assert check(_case(5.0, [5.0, 5.0], **{field: 1.0})) == []
    assert check(_case(5.0, [5.0 - power / 3.6], [power / 0.9], **{field: 1.0})) == []
    # The other direction has no minimum.
    assert check(_case(5.0, [5.0 + power / 4], [-power], **{field: 1.0})) == []
    case = _case(5.0, [5.0, 5.0 - power / 4], [0.0, power], **{field: 1.0})
    assert_breaks(case, "BAT-05", step=1, device="bat")


def test_bat_06_batteries_in_opposite_directions() -> None:
    def pair(right: list[float]) -> Case:
        left = [-2.0, -2.0]
        return Case(
            config=household(batteries={"left": _battery(), "right": _battery()}),
            bundle=bundle(2, battery_inputs={n: {"soc_kwh": 5.0} for n in ("left", "right")}),
            result=schedule(
                [-(a + b) for a, b in zip(left, right, strict=True)],
                {
                    "left": ("battery", left, [5.5, 6.0]),
                    "right": ("battery", right, [5.0 - right[0] / 4, 5.0 - sum(right) / 4]),
                },
            ),
        )

    assert check(pair([-2.0, 0.0])) == []
    assert_breaks(pair([-2.0, 1.0]), "BAT-06", step=1)


# --- BAT-07 and BAT-08: periodic full charge --------------------------------

_POLICY = {"enabled": True, "target_interval_days": 7.0, "step_pct": 20.0, "hold_hours": 0.5}


def _care(floor: float = 0.0, **fields: Any) -> dict[str, Any]:
    return {"floor_kwh": floor, "hold_steps": 2} | fields


def _due(**fields: Any) -> dict[str, Any]:
    """Status of a battery whose full charge is overdue, enforced from step 1 for 2 intervals."""
    base = {"full_target_kwh": 10.0, "deadline_step": 0}
    base |= {"enforced_target_kwh": 10.0, "enforced_step": 1, "enforced_hold_steps": 2}
    return _care(2.0, **(base | fields))


# One interval of 7 days has passed, so the floor is 20 percent and the charge is overdue.
_OVERDUE = {"soc_ratchet": _POLICY, "last_full_utc": T0 - timedelta(days=8)}


def test_bat_07_discharges_through_the_raised_floor() -> None:
    # Two intervals have passed, so the floor is 40 percent: 4 kWh. The charge
    # that is due as well is met first.
    fields = {
        "soc_ratchet": _POLICY | {"hold_hours": 0.0},
        "last_full_utc": T0 - timedelta(days=15),
        "care": _due(floor_kwh=4.0, enforced_step=0, enforced_hold_steps=0, hold_steps=0),
    }
    down = [10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0]
    assert check(_case(9.0, down, **fields)) == []
    assert_breaks(_case(9.0, [*down, 3.9], **fields), "BAT-07", step=7, device="bat")


def test_bat_07_a_battery_below_the_floor_may_not_drop_further() -> None:
    fields = {
        "soc_ratchet": _POLICY | {"hold_hours": 0.0, "target_interval_days": 1.0},
        "last_full_utc": T0 - timedelta(days=3),  # the floor is 6 kWh
        "care": _due(floor_kwh=6.0, enforced_target_kwh=5.0, enforced_step=0, enforced_hold_steps=0),
    }
    assert check(_case(5.0, [5.0, 6.0, 5.0], **fields)) == []
    assert_breaks(_case(5.0, [5.0, 4.9], **fields), "BAT-07", step=1, device="bat")


def test_bat_08_accepts_a_charge_that_is_reached_and_held() -> None:
    # A hold of 2 steps needs 3 step boundaries at the target, 1 to 3 here.
    assert check(_case(8.0, [9.0, 10.0, 10.0, 10.0, 9.0], **_OVERDUE, care=_due())) == []


def test_bat_08_a_battery_that_starts_full_needs_one_boundary_less() -> None:
    care = _due(enforced_step=0)
    assert check(_case(10.0, [10.0, 10.0, 9.0], **_OVERDUE, care=care)) == []
    assert_breaks(
        _case(10.0, [10.0, 9.5, 9.0], **_OVERDUE, care=care), "BAT-08", step=1, device="bat"
    )


@pytest.mark.parametrize(
    ("soc", "care", "step"),
    [
        ([9.0, 9.9, 10.0, 10.0], _due(), 1),  # the target is not reached
        ([9.0, 10.0, 10.0, 9.9], _due(), 3),  # the hold is one step short
        ([9.0, 9.0, 9.0, 9.0], None, None),  # there is no status at all
        ([9.0, 9.0, 9.0, 9.0], _care(2.0), None),  # the charge is due but not planned
        ([9.0, 10.0, 10.0, 10.0], _due(full_target_kwh=9.0), None),  # aims too low
        ([9.0, 10.0, 10.0, 10.0], _due(deadline_step=1), None),  # due later than it is
        ([9.0, 9.0, 9.0, 9.0], _due(enforced_target_kwh=None, enforced_step=None), None),
    ],
)
def test_bat_08_the_due_charge_is_not_planned_or_not_met(
    soc: list[float], care: dict[str, Any] | None, step: int | None
) -> None:
    assert_breaks(_case(8.0, soc, **_OVERDUE, care=care), "BAT-08", step=step, device="bat")


def test_bat_08_enforced_before_the_deadline() -> None:
    # Due after 45 minutes: the last step that ends by then is step 2.
    fields = {"soc_ratchet": _POLICY, "last_full_utc": T0 - timedelta(days=7) + timedelta(hours=0.75)}
    care = _due(floor_kwh=0.0, deadline_step=2, enforced_step=2)
    soc = [9.0, 10.0, 10.0, 10.0, 10.0]
    assert check(_case(8.0, soc, **fields, care=care)) == []
    early = care | {"enforced_step": 1}
    assert_breaks(_case(8.0, soc, **fields, care=early), "BAT-08", step=None, device="bat")


def test_bat_08_nothing_is_due_beyond_the_horizon() -> None:
    fields = {"soc_ratchet": _POLICY, "last_full_utc": T0 - timedelta(days=6)}
    assert check(_case(5.0, [5.0], **fields, care=_care())) == []


# --- Solved schedules -------------------------------------------------------

_PRICES = [0.10, 0.10, 0.40, 0.45, 0.10, 0.05, 0.50, 0.40] * 2
_SEGMENTS = [{"power_max_kw": 2.0, "efficiency": 0.95}, {"power_max_kw": 2.0, "efficiency": 0.85}]
_CURVE = [{"power_kw": p, "efficiency": e} for p, e in ((0.0, 0.8), (2.0, 0.95), (4.0, 0.9))]
_LOSSY = {"charge_segments": _SEGMENTS, "discharge_segments": _SEGMENTS}

_SINGLE = {key: [{"power_max_kw": 4.0, "efficiency": 0.95}] for key in _LOSSY}

_SOLVED: dict[str, dict[str, Any]] = {
    "segments": _LOSSY,
    "curve": {
        "charge_segments": None,
        "discharge_segments": None,
        "charge_efficiency_curve": _CURVE,
        "discharge_efficiency_curve": _CURVE,
    },
    "derating": _LOSSY | _CHARGE_TAPER | _DISCHARGE_TAPER,
    "minimum-power": _LOSSY | {"min_charge_kw": 1.5, "min_discharge_kw": 1.0},
}


def _solved(count: int = 1, start: float = 4.0, steps: int = 16, **fields: Any) -> Case:
    """Solve a house with ``count`` equal batteries on prices worth cycling for."""
    state = {"soc_kwh": start, "last_full_utc": fields.pop("last_full_utc", None)}
    names = [f"bat{i}" for i in range(count)]
    config = household(
        static_loads={"house": {}},
        batteries={name: _battery(**fields) for name in names},
        solver={"threads": 1},
    )
    prices = _PRICES[:steps]
    inputs = bundle(
        steps,
        load=1.0,
        prices=prices,
        export_prices=[p - 0.02 for p in prices],
        battery_inputs={name: state for name in names},
    )
    return solve(config, inputs)


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("fields", _SOLVED.values(), ids=_SOLVED)
def test_solved_battery_schedules_are_valid(fields: dict[str, Any], count: int) -> None:
    case = _solved(count, **fields)
    # A battery that never moves would pass most rules without testing them.
    assert any(abs(kw.kw) > 0.5 for _, kw in case.setpoints("bat0"))
    assert_valid(case)
    assert_valid(idle_version(case))


def test_a_solved_battery_recovers_from_just_below_its_minimum() -> None:
    assert_valid(_solved(start=0.8, **_LOSSY))


@pytest.mark.parametrize("fields", [{}, _CHARGE_TAPER], ids=["plain", "derated"])
def test_solved_full_charge_is_valid(fields: dict[str, Any]) -> None:
    case = _solved(**_SINGLE, **fields, **_OVERDUE)
    assert case.result.battery_care["bat0"].enforced_target_kwh == pytest.approx(10.0)
    assert_valid(case)
    assert_valid(idle_version(case))


@pytest.mark.parametrize(
    ("count", "fields"),
    [(2, _SINGLE), (1, _LOSSY), (2, _LOSSY)],
    ids=["two-batteries", "two-segments", "two-of-both"],
)
def test_solved_full_charge_of_a_larger_model_is_valid(count: int, fields: dict[str, Any]) -> None:
    """The preprocessing of an older solver gave batteries here that charge above their maximum power."""
    assert_valid(_solved(count, **fields, **_OVERDUE))


def test_minimize_consumption_with_a_full_charge_due_has_a_schedule() -> None:
    """The preprocessing of an older solver gave this house no schedule at all.

    It returned impossible values for phase 1, which locked an import volume
    that no schedule can reach, so phase 2 was infeasible.
    """
    policy, last_full = _OVERDUE["soc_ratchet"], _OVERDUE["last_full_utc"]
    config = household(
        static_loads={"house": {}},
        batteries={
            "bat0": _battery(**_SINGLE, soc_ratchet=policy),
            "bat1": _battery(**_LOSSY, soc_ratchet=policy),
        },
        solver={"threads": 1},
    )
    inputs = bundle(
        16,
        strategy="minimize_consumption",
        load=1.0,
        prices=_PRICES,
        export_prices=[p - 0.02 for p in _PRICES],
        battery_inputs={
            "bat0": {"soc_kwh": 8.0, "last_full_utc": last_full},
            "bat1": {"soc_kwh": 7.0, "last_full_utc": last_full},
        },
    )
    case = solve(config, inputs)
    assert case.result.solve_status == "optimal"
    assert not case.result.strategy_degraded
    assert_valid(case)


@pytest.mark.parametrize("start", [4.0, 10.0], ids=["to-be-charged", "held-full"])
@pytest.mark.parametrize("seconds", [-300, -1, 0, 1], ids=["5-min-before", "before", "on", "after"])
def test_solved_full_charge_due_around_the_end_of_the_first_step_is_valid(
    seconds: int, start: float
) -> None:
    """The first step is executed, so a battery that is held full must stay full in it."""
    due_at = T0 + timedelta(minutes=15, seconds=seconds)
    due_soon = {"soc_ratchet": _POLICY, "last_full_utc": due_at - timedelta(days=7)}
    case = _solved(start=start, **_SINGLE, **due_soon)
    assert_valid(case)
    if start == 10.0:
        assert case.result.schedule[0].devices["bat0"].soc_kwh == pytest.approx(10.0)
