"""Tests for the DL rules of the validator.

Every rule is shown to fail on a schedule that breaks only that rule. The
schedules are written by hand, so these tests do not depend on the solver. The
last tests validate solved schedules, to show that the rules accept what the
solver is meant to produce.

The hand-written load runs for three steps, at 2.0, 0.5 and 1.0 kW. Times are
given in steps of 15 minutes from the solve; 0.5 is halfway the first step.
"""

from datetime import datetime, timedelta

import pytest

from mimirheim.config.schema import MimirheimConfig, PvConfig
from mimirheim.core.bundle import DeviceSetpoint, SolveBundle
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

_PROFILE = [2.0, 0.5, 1.0]


def _at(step: float) -> datetime:
    return T0 + timedelta(minutes=15 * step)


def _inputs(
    steps: int, window: tuple[float, float] | None, start: float | None, **fields: object
) -> tuple[MimirheimConfig, SolveBundle]:
    """A dishwasher with a window or a published start, as its only device."""
    if window:
        limits = {"earliest": _at(window[0]), "latest": _at(window[1])}
        fields["deferrable_windows"] = {"dishwasher": limits}
    if start is not None:
        fields["deferrable_start_times"] = {"dishwasher": _at(start)}
    config = household(deferrable_loads={"dishwasher": {"power_profile": _PROFILE}})
    return config, bundle(steps, **fields)


def _case(
    kw: list[float], window: tuple[float, float] | None = None, start: float | None = None
) -> Case:
    """The dishwasher draws ``kw`` per step, all from the grid."""
    config, inputs = _inputs(len(kw), window, start)
    devices = {"dishwasher": ("deferrable_load", [-p for p in kw], None)}
    return Case(config=config, bundle=inputs, result=schedule(kw, devices))


# --- DL-01 ------------------------------------------------------------------


@pytest.mark.parametrize(
    "kw",
    [
        [0.0, 2.0, 0.5, 1.0, 0.0, 0.0],
        [2.0, 0.5, 1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 2.0, 0.5, 1.0],
    ],
)
def test_dl_01_accepts_one_complete_run(kw: list[float]) -> None:
    assert check(_case(kw, window=(0, 6))) == []


@pytest.mark.parametrize(
    "kw",
    [
        [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],  # never runs
        [2.0, 0.5, 0.0, 1.0, 0.0, 0.0],  # interrupted
        [2.0, 0.5, 1.0, 2.0, 0.5, 1.0],  # runs twice
        [1.0, 0.5, 2.0, 0.0, 0.0, 0.0],  # the profile in another order
        [2.0, 0.5, 0.9, 0.0, 0.0, 0.0],  # too little power
        [0.0, 0.0, 0.0, 0.0, 2.0, 0.5],  # cut short by the end of the horizon
        [0.5, 1.0, 0.0, 0.0, 0.0, 0.0],  # already running, but no start was published
    ],
)
def test_dl_01_not_one_complete_run(kw: list[float]) -> None:
    assert_breaks(_case(kw, window=(0, 6)), "DL-01", step=None, device="dishwasher")


def test_dl_01_a_started_load_stops_drawing_power() -> None:
    # It started one step before the solve, so two steps remain.
    assert check(_case([0.5, 1.0, 0.0], start=-1)) == []
    assert_breaks(_case([0.0, 0.0, 0.0], start=-1), "DL-01", step=None, device="dishwasher")


# --- DL-02 ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("window", "valid"),
    # The run lasts from step 1 to the start of step 4.
    [((1, 4), True), ((-5, 4), True), ((0.5, 4.5), True), ((1.5, 5), False), ((0, 3.5), False)],
)
def test_dl_02_run_inside_its_window(window: tuple[float, float], valid: bool) -> None:
    case = _case([0.0, 2.0, 0.5, 1.0, 0.0], window=window)
    if valid:
        assert check(case) == []
    else:
        assert_breaks(case, "DL-02", step=1, device="dishwasher")


@pytest.mark.parametrize("window", [None, (0, 2.5), (-9, -1), (3, 6)])
def test_dl_02_runs_without_a_window_that_fits(window: tuple[float, float] | None) -> None:
    """With no room for a complete run in the window and the horizon, the load stays off."""
    assert check(_case([0.0] * 5, window=window)) == []
    case = _case([2.0, 0.5, 1.0, 0.0, 0.0], window=window)
    assert_breaks(case, "DL-02", step=0, device="dishwasher")


@pytest.mark.parametrize(
    ("start", "kw"),
    [
        (2, [0.0, 0.0, 2.0, 0.5]),  # committed, and continues after the horizon
        (-2, [1.0, 0.0, 0.0, 0.0]),  # in its last step
        (9, [0.0, 0.0, 0.0, 0.0]),  # committed to a time after the horizon
        (1.5, [0.0, 2.0, 0.5, 1.0]),  # a start within a step may move to either end
        (1.5, [0.0, 0.0, 2.0, 0.5]),
        (-0.5, [2.0, 0.5, 1.0, 0.0]),
        (-0.5, [0.5, 1.0, 0.0, 0.0]),
        (-2.5, [0.0, 0.0, 0.0, 0.0]),  # half a step remains
    ],
)
def test_dl_02_run_follows_its_committed_start(start: float, kw: list[float]) -> None:
    # The window no longer counts once the start is committed.
    assert check(_case(kw, window=(0, 3), start=start)) == []


@pytest.mark.parametrize("start", [0, 2, -1])
def test_dl_02_run_ignores_its_committed_start(start: float) -> None:
    case = _case([0.0, 2.0, 0.5, 1.0, 0.0], window=(0, 5), start=start)
    assert_breaks(case, "DL-02", step=1, device="dishwasher")


def test_dl_02_a_start_time_of_a_finished_run_does_not_count() -> None:
    """The run ended when the solve starts, so the window applies again."""
    case = _case([0.0, 2.0, 0.5, 1.0, 0.0], window=(0, 5), start=-3)
    assert check(case) == []


# --- A run that does not fit on the connection ------------------------------


def _full_house(
    kw: list[float], load: list[float]
) -> Case:
    """The dishwasher has a window from step 0 to 3, on a connection of 3 kW with a load."""
    config, inputs = _inputs(len(kw), (0, 3), None, load=load)
    sections = config.model_dump(exclude_unset=True) | {
        "grid": {"import_limit_kw": 3.0, "export_limit_kw": 3.0},
        "static_loads": {"load": {}},
    }
    devices = {
        "dishwasher": ("deferrable_load", [-p for p in kw], None),
        "load": ("static_load", [-p for p in load], None),
    }
    grid = [a + b for a, b in zip(kw, load, strict=True)]
    return Case(
        config=MimirheimConfig.model_validate(sections),
        bundle=inputs,
        result=schedule(grid, devices),
    )


def _run_from(start: int | None, steps: int = 7) -> list[float]:
    kw = [0.0] * steps
    if start is not None:
        kw[start : start + 3] = _PROFILE
    return kw


# The run needs 2.0 kW in its first step. The load leaves 1.5 kW for it in steps 0 and 1.
_BUSY_START = [1.5, 1.5, 0.0, 0.0, 0.0, 0.0, 0.0]


def test_dl_03_a_late_run_starts_as_soon_as_it_fits() -> None:
    assert check(_full_house(_run_from(2), _BUSY_START)) == []
    for late in (3, 4):
        case = _full_house(_run_from(late), _BUSY_START)
        assert_breaks(case, "DL-03", step=late, device="dishwasher")


def test_dl_04_a_run_is_left_out_only_if_it_fits_nowhere() -> None:
    case = _full_house(_run_from(None), _BUSY_START)
    assert_breaks(case, "DL-04", step=None, device="dishwasher")
    assert check(_full_house(_run_from(None), [1.5] * 7)) == []


def test_dl_01_and_dl_02_a_run_that_fits_in_its_window_may_not_leave_it() -> None:
    load = [0.0, 0.0, 0.0, 2.6, 0.0, 0.0, 0.0]
    assert check(_full_house(_run_from(0), load)) == []
    assert_breaks(_full_house(_run_from(None), load), "DL-01", step=None, device="dishwasher")
    # Step 4 is the first late start with room.
    assert_breaks(_full_house(_run_from(4), load), "DL-02", step=4, device="dishwasher")


# --- DL-09 ------------------------------------------------------------------


@pytest.mark.parametrize("recommended", [None, 0, 2])
def test_dl_09_the_recommended_start_is_the_start_of_the_run(recommended: int | None) -> None:
    case = _case([0.0, *_PROFILE, 0.0], window=(0, 5))
    assert check(case) == []
    starts = {} if recommended is None else {"dishwasher": _at(recommended)}
    result = case.result.model_copy(update={"deferrable_recommended_starts": starts})
    wrong = Case(config=case.config, bundle=case.bundle, result=result)
    assert_breaks(wrong, "DL-09", step=None, device="dishwasher")


def test_dl_09_an_appliance_that_is_left_out_has_no_recommended_start() -> None:
    case = _full_house(_run_from(None), [3.0] * 7)
    assert check(case) == []
    result = case.result.model_copy(
        update={"deferrable_recommended_starts": {"dishwasher": _at(1)}}
    )
    wrong = Case(config=case.config, bundle=case.bundle, result=result)
    assert_breaks(wrong, "DL-09", step=None, device="dishwasher")


def test_dl_01_counts_on_panels_that_are_switched_off() -> None:
    """The run fits beside the load only with the 2 kW of the panels."""
    case = _full_house(_run_from(None), [1.5] * 7)
    panels = {"max_power_kw": 5.0, "capabilities": {"on_off": True}}
    steps = [
        step.model_copy(
            update={
                "devices": step.devices
                | {"roof": DeviceSetpoint(kw=0.0, type="pv", on_off_active=False)}
            }
        )
        for step in case.result.schedule
    ]
    with_panels = Case(
        config=case.config.model_copy(
            update={"pv_arrays": {"roof": PvConfig.model_validate(panels)}}
        ),
        bundle=case.bundle.model_copy(
            update={"pv_forecast": [2.0] * 7, "pv_forecasts": {"roof": [2.0] * 7}}
        ),
        result=case.result.model_copy(update={"schedule": steps}),
    )
    assert_breaks(with_panels, "DL-01", step=None, device="dishwasher")


# --- Solved schedules -------------------------------------------------------

_PRICES = [0.40, 0.30, 0.10, 0.12, 0.11, 0.35, 0.05, 0.30]


@pytest.mark.parametrize(
    ("window", "start", "first_step"),
    [
        ((0, 8), None, 2),
        ((3, 7.5), None, 4),
        ((-4, 4), None, 1),
        ((6, 20), None, None),  # does not fit in this horizon
        (None, None, None),
        ((0, 8), 4, 4),
        ((0, 8), 6, 6),  # continues after the horizon
        ((0, 8), 0.5, 0),
        ((0, 8), -5, 2),
    ],
)
def test_solved_deferrable_loads_are_valid(
    window: tuple[float, float] | None, start: float | None, first_step: int | None
) -> None:
    case = solve(*_inputs(8, window, start, prices=_PRICES))
    running = [t for t, setpoint in case.setpoints("dishwasher") if setpoint.kw < -0.1]
    assert running[:1] == ([] if first_step is None else [first_step])
    assert_valid(case)
    assert_valid(idle_version(case))


@pytest.mark.parametrize("start", [-1, -1.5, -2])
def test_solved_running_load_is_valid(start: float) -> None:
    case = solve(*_inputs(8, None, start, prices=_PRICES))
    assert next(case.setpoints("dishwasher"))[1].kw < -0.1
    assert_valid(case)


@pytest.mark.parametrize(
    ("opens", "first_step"),
    # The run lasts three steps, so step 4 is the last start that ends by step 7.
    [
        (-0.1, 0),  # opened before the solve
        (0.0, 0),
        (1.9, 2),  # just before step 2 starts
        (2.0, 2),
        (2.1, 3),  # just after it started
        (2.5, 3),
        (4.0, 4),
        (4.1, None),  # no start is left that also ends in time
    ],
)
def test_solved_load_starts_when_its_window_has_opened(opens: float, first_step: int | None) -> None:
    """Prices rise, so the load starts as early as it may."""
    prices = [0.10, 0.12, 0.14, 0.16, 0.18, 0.20, 0.22, 0.24]
    case = solve(*_inputs(8, (opens, 7), None, prices=prices))
    running = [t for t, setpoint in case.setpoints("dishwasher") if setpoint.kw < -0.1]
    assert running[:1] == ([] if first_step is None else [first_step])
    if first_step is not None:
        # The run cannot be cheaper, so the baseline must place it there as well.
        assert case.result.naive_cost_eur == pytest.approx(case.result.optimised_cost_eur)
    assert_valid(case)


def test_solved_load_with_a_window_that_opens_within_a_step_is_valid() -> None:
    """The cheapest step is 2, but the window opens halfway that step."""
    prices = [0.40, 0.40, 0.10, 0.20, 0.20, 0.20, 0.40, 0.40]
    assert_valid(solve(*_inputs(8, (2.5, 8), None, prices=prices)))
