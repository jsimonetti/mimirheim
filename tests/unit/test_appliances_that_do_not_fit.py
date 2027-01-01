"""Tests for appliances, loads and panels that the grid connection cannot carry.

An appliance with a window must not cost the house its schedule. It starts after
its window when that helps, and is left out when nothing does. An appliance that
runs already, a load and fixed panels cannot be moved: they are above the limit
when nothing can help, and the log says which one is above which limit. More tests
of that are in ``test_power_above_the_grid_limit.py``.

Every case goes through ``build_and_solve``. What is possible is worked out by
hand in the comments, or found by trying every combination of starts.

The dishwasher draws 2 kW for two steps. Times are in steps of 15 minutes from
the solve.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest

from mimirheim.core.solver_backend import HighsSolverBackend
from tests.validator import Case, assert_valid
from tests.validator_support import T0, arbitrated, bundle, household, idle_version, solve

_PROFILE = [2.0, 2.0]

# So high that a penalty with a fixed weight would lose from it.
_EXTREME = 1e5

_BATTERY = {
    "capacity_kwh": 1.0,
    "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
    "discharge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
}
_HEAT_PUMP = {"elec_power_kw": 2.0, "cop": 4.0, "min_run_steps": 0}


def _at(step: float) -> datetime:
    return T0 + timedelta(minutes=15 * step)


def _house(
    load: Sequence[float],
    windows: Mapping[str, tuple[float, float]],
    *,
    profiles: Mapping[str, list[float]] | None = None,
    starts: Mapping[str, float] | None = None,
    import_kw: float = 3.0,
    export_kw: float = 10.0,
    prices: Sequence[float] | None = None,
    sections: dict[str, Any] | None = None,
    **inputs: Any,
) -> Case:
    """Solve a house with a load and appliances with these windows or published starts."""
    starts = starts or {}
    names = [*windows, *(name for name in starts if name not in windows)]
    profiles = {name: (profiles or {}).get(name, _PROFILE) for name in names}
    return solve(
        household(
            solver={"threads": 1},
            grid={"import_limit_kw": import_kw, "export_limit_kw": export_kw},
            static_loads={"load": {}},
            deferrable_loads={name: {"power_profile": p} for name, p in profiles.items()},
            **(sections or {}),
        ),
        bundle(
            len(load),
            load=load,
            prices=prices or [0.30] * len(load),
            deferrable_windows={
                name: {"earliest": _at(opens), "latest": _at(ends)}
                for name, (opens, ends) in windows.items()
            },
            deferrable_start_times={name: _at(start) for name, start in starts.items()},
            **inputs,
        ),
    )


def _start(case: Case, name: str = "dishwasher") -> int | None:
    """Return the step in which an appliance starts, or None if it does not run."""
    running = [t for t, setpoint in case.setpoints(name) if setpoint.kw < -1e-3]
    return running[0] if running else None


def _logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _check(case: Case) -> None:
    assert_valid(arbitrated(case))
    assert_valid(arbitrated(idle_version(case)))


# --- An appliance starts late or is left out ----------------------------------


@pytest.mark.rule("DL-03")
@pytest.mark.parametrize("strategy", ["minimize_cost", "minimize_consumption", "balanced"])
def test_an_appliance_that_does_not_fit_in_its_window_starts_soon_after(
    strategy: str, caplog: pytest.LogCaptureFixture
) -> None:
    # The load leaves 1 kW until step 5. The window ends with step 3, and later
    # steps get cheaper, which must not delay the run any further.
    prices = [0.50, 0.50, 0.50, 0.50, 0.50, 0.50, 0.50, _EXTREME, 0.10, -_EXTREME]
    case = _house([2.0] * 5 + [0.5] * 5, {"dishwasher": (0, 4)}, prices=prices, strategy=strategy)
    assert _start(case) == 5
    assert case.result.deferrable_recommended_starts == {"dishwasher": _at(5)}
    _check(case)
    # In time, the run would start at step 2.
    [warning] = _logged(caplog)
    assert "dishwasher" in warning and "45 minutes" in warning and "13:00" in warning


def test_the_last_start_in_the_horizon_counts() -> None:
    case = _house([2.0] * 6 + [0.5] * 2, {"dishwasher": (0, 4)})
    assert _start(case) == 6
    _check(case)


@pytest.mark.rule("DL-04")
def test_an_appliance_that_fits_nowhere_is_left_out(caplog: pytest.LogCaptureFixture) -> None:
    case = _house([0.5] * 8, {"dishwasher": (0, 4)}, import_kw=2.0)
    assert _start(case) is None
    # The publisher then clears the start of an earlier schedule.
    assert case.result.deferrable_recommended_starts == {}
    # The baseline delivers what the plan delivers, so without the appliance too.
    assert case.result.naive_cost_eur == pytest.approx(case.result.optimised_cost_eur)
    _check(case)
    [warning] = _logged(caplog)
    assert "dishwasher" in warning and "leaves it out" in warning


def test_two_appliances_that_must_run_together_run_after_each_other(
    caplog: pytest.LogCaptureFixture,
) -> None:
    case = _house([0.0] * 8, {"dishwasher": (0, 2), "washer": (0, 2)})
    assert {_start(case), _start(case, "washer")} == {0, 2}
    _check(case)
    assert len(_logged(caplog)) == 1


def test_an_appliance_moves_for_one_that_runs_already() -> None:
    # The washer still runs in steps 0 and 1.
    case = _house(
        [0.0] * 6,
        {"dishwasher": (0, 2)},
        profiles={"washer": [2.0] * 3},
        starts={"washer": -1},
    )
    assert (_start(case, "washer"), _start(case)) == (0, 2)
    _check(case)


@pytest.mark.rule("DL-03")
@pytest.mark.rule("DL-04")
@pytest.mark.parametrize("load", [(1.5, 0.5, 1.5, 0.5, 0.5, 1.5, 0.5, 0.5), (0.0,) * 8])
@pytest.mark.parametrize("windows", [((0, 3), (1, 4)), ((0, 2), (0, 2)), ((2, 5), (0, 4))])
@pytest.mark.parametrize("profiles", [([2.0, 1.0], [1.5, 1.5]), ([2.5, 2.5, 2.0], [2.0])])
def test_no_choice_of_starts_leaves_out_fewer_or_is_less_late(
    load: tuple[float, ...],
    windows: tuple[tuple[int, int], tuple[int, int]],
    profiles: tuple[list[float], list[float]],
) -> None:
    limit = 3.0

    def judge(starts: Sequence[int | None]) -> tuple[int, int] | None:
        """Return how many are left out and the steps too late, or None if it does not fit."""
        used = list(load)
        left_out = late = 0
        for start, profile, (opens, ends) in zip(starts, profiles, windows, strict=True):
            if start is None:
                left_out += 1
                continue
            if start < opens or start + len(profile) > 8:
                return None
            late += max(0, start + len(profile) - ends)
            for offset, kw in enumerate(profile):
                used[start + offset] += kw
        return None if max(used) > limit + 1e-9 else (left_out, late)

    options = [None, *range(8)]
    # A window that is too short for the run asks for nothing.
    allowed = [
        options if ends - opens >= len(profile) else [None]
        for profile, (opens, ends) in zip(profiles, windows, strict=True)
    ]
    best = min(score for s in itertools.product(*allowed) if (score := judge(s)) is not None)
    case = _house(
        load,
        {"a": windows[0], "b": windows[1]},
        profiles={"a": profiles[0], "b": profiles[1]},
        prices=[0.9, 0.1, 0.8, 0.2, 0.7, -0.3, 0.6, -0.5],
    )
    assert judge([_start(case, "a"), _start(case, "b")]) == best
    _check(case)


# --- An appliance that fits runs in its window --------------------------------


@pytest.mark.rule("DL-01")
@pytest.mark.parametrize("price", [_EXTREME, -_EXTREME])
@pytest.mark.parametrize("import_kw", [10.0, 2.0])
def test_an_appliance_makes_exactly_one_run_with_its_profile(price: float, import_kw: float) -> None:
    """Also when another device needs the second attempt, at 2 kW."""
    case = _house(
        [0.0] * 8,
        {"dishwasher": (0, 8), "washer": (3, 4)},
        profiles={"dishwasher": [1.5, 0.5, 1.0]},
        import_kw=import_kw,
        prices=[price] * 8,
        sections={"space_heating_hps": {"hp": _HEAT_PUMP}},
        space_heating_inputs={"hp": {"heat_needed_kwh": 16.0}},
    )
    start = _start(case)
    assert start is not None
    drawn = [round(-setpoint.kw, 3) + 0.0 for _, setpoint in case.setpoints("dishwasher")]
    assert drawn == [0.0] * start + [1.5, 0.5, 1.0] + [0.0] * (5 - start)
    # The window of the washer has no room for its two steps.
    assert _start(case, "washer") is None
    _check(case)


@pytest.mark.rule("DL-02")
@pytest.mark.parametrize("price", [_EXTREME, -_EXTREME])
def test_no_price_moves_an_appliance_out_of_its_window(
    price: float, caplog: pytest.LogCaptureFixture
) -> None:
    case = _house([0.5] * 8, {"dishwasher": (2, 4)}, prices=[price] * 4 + [-price] * 4)
    assert _start(case) == 2
    _check(case)
    assert not _logged(caplog)


def test_a_battery_lets_an_appliance_run_in_its_window(caplog: pytest.LogCaptureFixture) -> None:
    # 1 kW is missing for two steps, which the battery has.
    case = _house(
        [2.0] * 4 + [0.0] * 4,
        {"dishwasher": (0, 4)},
        sections={"batteries": {"battery": _BATTERY}},
        battery_inputs={"battery": {"soc_kwh": 0.6}},
    )
    assert _start(case) in (0, 1, 2)
    _check(case)
    assert not _logged(caplog)


@pytest.mark.rule("DL-05")
def test_other_limits_give_way_before_a_window_does(caplog: pytest.LogCaptureFixture) -> None:
    """The heat demand needs every step, and the connection carries one of the two."""
    case = _house(
        [0.0] * 6,
        {"dishwasher": (0, 3)},
        sections={"space_heating_hps": {"hp": _HEAT_PUMP}},
        space_heating_inputs={"hp": {"heat_needed_kwh": 12.0}},
    )
    assert _start(case) in (0, 1)
    assert sum(-setpoint.kw for _, setpoint in case.setpoints("hp")) == pytest.approx(8.0)
    _check(case)
    [warning] = _logged(caplog)
    assert warning.startswith("hp:")


def test_a_lost_window_does_not_give_away_another_limit() -> None:
    """The dishwasher never fits, and the car can still have all of its charge."""
    case = _house(
        [0.0] * 8,
        {"dishwasher": (0, 4)},
        import_kw=1.5,
        prices=[_EXTREME] * 8,
        sections={
            "ev_chargers": {
                "car": {
                    "capacity_kwh": 40.0,
                    "charge_segments": [{"power_max_kw": 4.0, "efficiency": 1.0}],
                }
            }
        },
        ev_inputs={
            "car": {
                "available": True,
                "soc_kwh": 10.0,
                "target_soc_kwh": 12.0,
                "window_latest": _at(8),
            }
        },
    )
    assert _start(case) is None
    assert sum(-s.kw for _, s in case.setpoints("car")) / 4 == pytest.approx(2.0, abs=1e-3)
    _check(case)


@pytest.mark.parametrize("proved", [True, False])
def test_the_warning_about_a_late_run_says_what_is_not_proven(
    proved: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Without a proof from either attempt, the window might still be possible."""
    real = HighsSolverBackend.solve

    def out_of_time(self: HighsSolverBackend, limit: float = 59.0, *, exact: bool = False) -> str:
        status = real(self, limit, exact=exact)
        if status == "infeasible":
            self.last_status_proved_infeasible = proved
        return "feasible" if exact else status

    monkeypatch.setattr(
        HighsSolverBackend,
        "solve",
        lambda self, time_limit_seconds=59.0, **options: out_of_time(
            self, time_limit_seconds, **options
        ),
    )
    case = _house([2.0] * 5 + [0.5] * 5, {"dishwasher": (0, 4)})
    assert case.result.schedule
    [warning] = _logged(caplog)
    assert ("cannot be kept. The schedule" in warning) == proved
    assert "no proof" in warning


# --- What cannot move may exceed a limit ---------------------------------------


@pytest.mark.rule("DL-06")
@pytest.mark.parametrize(("start", "clock"), [(-1, "12:00"), (3, "12:45")])
def test_an_appliance_with_a_published_start_is_not_moved(
    start: int, clock: str, caplog: pytest.LogCaptureFixture
) -> None:
    case = _house([0.5] * 8, {}, starts={"dishwasher": start}, import_kw=2.0)
    _check(case)
    # The steps of its run that lie in the horizon.
    above = [t for t, step in enumerate(case.result.schedule) if step.grid_import_kw > 2.0 + 1e-4]
    assert above == [t for t in (start, start + 1) if t >= 0]
    [message] = _logged(caplog)
    for part in ("dishwasher (2.00 kW)", "load (0.50 kW)", "0.50 kW", "import limit of 2 kW", clock):
        assert part in message


@pytest.mark.rule("DL-07")
@pytest.mark.parametrize("cap", ["connection", "constraint"])
def test_a_load_above_the_import_limit_is_named(
    cap: str, caplog: pytest.LogCaptureFixture
) -> None:
    case = _house(
        [1.5] * 4 + [2.0] * 4,  # above the limit from the start, and most from step 4
        {"dishwasher": (0, 4)},
        import_kw=1.0 if cap == "connection" else 10.0,
        sections={} if cap == "connection" else {"constraints": {"max_import_kw": 1.0}},
    )
    _check(case)
    # The appliance may not add to the excess, so it does not run at all.
    imports = [step.grid_import_kw for step in case.result.schedule]
    assert imports == pytest.approx([1.5] * 4 + [2.0] * 4, abs=1e-4)
    [message, left_out] = _logged(caplog)
    assert "load (2.00 kW)" in message and "13:00" in message
    # Only what cannot move is to blame.
    assert "dishwasher" not in message
    assert left_out.startswith("dishwasher") and "leaves it out" in left_out
    assert ("max_import_kw of 1 kW" if cap == "constraint" else "import limit of 1 kW") in message


@pytest.mark.rule("DL-07")
@pytest.mark.parametrize("cap", ["connection", "constraint"])
def test_fixed_panels_above_the_export_limit_are_named(
    cap: str, caplog: pytest.LogCaptureFixture
) -> None:
    case = _house(
        [0.5] * 4,
        {},
        export_kw=1.0 if cap == "connection" else 10.0,
        pv=[0.0, 1.2, 3.0, 2.0],
        pv_forecasts={"roof": [0.0, 1.2, 3.0, 2.0]},
        sections={"pv_arrays": {"roof": {"max_power_kw": 5.0}}}
        | ({} if cap == "connection" else {"constraints": {"max_export_kw": 1.0}}),
    )
    _check(case)
    [message] = _logged(caplog)
    # The step with the most above the limit: 3 kW, of which the load uses 0.5.
    assert "roof (3.00 kW)" in message and "12:30" in message and "1.50 kW" in message
    assert ("max_export_kw of 1 kW" if cap == "constraint" else "export limit of 1 kW") in message


@pytest.mark.rule("DL-02")
def test_an_excess_elsewhere_does_not_cost_an_appliance_its_window() -> None:
    """The load is above the limit after the window, and nothing can help that."""
    case = _house([0.5] * 4 + [4.0] * 2 + [0.5] * 4, {"dishwasher": (0, 4)})
    start = _start(case)
    assert start is not None and start <= 2
    assert case.result.schedule[4].grid_import_kw == pytest.approx(4.0, abs=1e-4)
    _check(case)


@pytest.mark.rule("DL-03")
def test_an_appliance_never_runs_in_the_extra_room() -> None:
    """Its window is where the load is above the limit, so it starts right after that."""
    case = _house([4.0] * 4 + [0.5] * 6, {"dishwasher": (0, 4)}, prices=[-_EXTREME] * 10)
    assert _start(case) == 4
    _check(case)


def test_a_load_that_a_battery_can_carry_is_no_problem(caplog: pytest.LogCaptureFixture) -> None:
    case = _house(
        [3.5, 3.5, 0.0, 0.0],
        {},
        sections={"batteries": {"battery": _BATTERY}},
        battery_inputs={"battery": {"soc_kwh": 1.0}},
    )
    _check(case)
    assert not _logged(caplog)
