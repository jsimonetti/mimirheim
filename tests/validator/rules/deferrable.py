"""Rules for deferrable loads: DL-01 to DL-04, and DL-09.

A run is one pass through ``power_profile``. It is placed by the step in which
it starts, which is negative for a run that began before the solve. DL-01 asks
whether the power looks like one run at all, DL-02 whether that run is where it
may be. A run that does not fit on the grid connection may be late or left out.
DL-03 asks whether it could have started sooner, DL-04 whether it had to be left out.
DL-09 compares the recommended start with the run.

What fits is judged with simple plans, see ``_Room``. The house can carry those
out, so a schedule may do better but never worse. An appliance can also fit when
the simple plans fail, for example with a battery that is charged for it. Tests
find that by trying every start.

Restated from the spec of deferrable loads, README, "Deferrable load" and
"Deferrable start time", and the docstring of ``DeferrableLoadConfig``.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta

from tests.validator.connection import cannot_be_limited
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.forecasts import own_forecast

# Times are compared in steps. This is about a millisecond.
_TIME_TOLERANCE = 1e-6

# How far a simple plan may be above a limit in kW. Only float error.
_ROUNDING_KW = 1e-9


@dataclass(frozen=True)
class _Load:
    """One deferrable load, with all times in steps from the solve.

    Attributes:
        name: Device name.
        profile: Power per step of a run, in kW.
        drawn: Scheduled power per step, in kW.
        window: Earliest start and latest end, None if there is no window.
        committed: Published start of a run that has not ended, else None.
    """

    name: str
    profile: list[float]
    drawn: list[float]
    window: tuple[float, float] | None
    committed: float | None

    def placements(self) -> list[int]:
        """Return every start whose run, as far as the horizon shows it, is what is scheduled.

        A run without a published start must lie completely inside the horizon.
        """
        steps, length = len(self.drawn), len(self.profile)
        if self.committed is None:
            starts = range(steps - length + 1)
        else:
            # The outermost two show no power: a run that has just ended or
            # that starts after the horizon.
            starts = range(-length, steps + 1)
        return [
            start
            for start in starts
            if all(
                abs(kw - (self.profile[t - start] if 0 <= t - start < length else 0.0)) <= TOLERANCE
                for t, kw in enumerate(self.drawn)
            )
        ]

    def fits_window(self, start: int) -> bool:
        """Return whether a run from ``start`` begins and ends inside the window."""
        if self.window is None:
            return False
        earliest, latest = self.window
        return (
            start >= earliest - _TIME_TOLERANCE
            and start + len(self.profile) <= latest + _TIME_TOLERANCE
        )

    def starts_in_window(self) -> list[int]:
        """Return the starts of which the run is inside both the window and the horizon."""
        return [s for s in range(len(self.drawn) - len(self.profile) + 1) if self.fits_window(s)]

    def late_starts(self) -> list[int]:
        """Return the starts after the window, if a run could have been in the window."""
        in_time = self.starts_in_window()
        if not in_time:
            return []
        return list(range(in_time[-1] + 1, len(self.drawn) - len(self.profile) + 1))

    def follows_commitment(self, start: int) -> bool:
        """Return whether ``start`` is a boundary of the step with the published start.

        A run that starts within a step cannot be placed exactly on the grid,
        so either end of that step is right.
        """
        assert self.committed is not None
        first, last = -len(self.profile), len(self.drawn)
        # All starts beyond the horizon look the same: no power.
        committed = min(max(self.committed, first), last)
        return abs(start - committed) < 1 - _TIME_TOLERANCE


@dataclass(frozen=True)
class _Room:
    """What the grid connection has left for one appliance, judged with simple plans.

    In the first, the rest of the house does what the schedule says. In the others,
    everything that has a choice is off, except that the panels which can be limited
    give all or nothing, whichever fits in a step. Other appliances stay where they
    are scheduled. A battery that rests, a cold room and a car that leaves with too
    little are always possible, because those limits give way before a window does.

    All lists have the import in kW per step without this appliance. Negative is export.

    Attributes:
        as_scheduled: The rest of the house follows the schedule.
        panels_on: Only the loads and all panels.
        panels_off: Only the loads and the panels that cannot be limited.
        lowest: Minus the export limit in kW per step.
        highest: The import limit in kW per step. In a step in which the schedule is
            above a limit, both are what the schedule has: GRID-02 and GRID-04 judge
            that, and a run fits if it makes no step worse.
    """

    as_scheduled: list[float]
    panels_on: list[float]
    panels_off: list[float]
    lowest: list[float]
    highest: list[float]

    def fits(self, load: _Load, start: int) -> bool:
        """Return whether some simple plan has room for a run from ``start``."""
        run = [0.0] * len(load.drawn)
        run[start : start + len(load.profile)] = load.profile

        def within(t: int, import_kw: float) -> bool:
            low, high = self.lowest[t], self.highest[t]
            return low - _ROUNDING_KW <= import_kw <= high + _ROUNDING_KW

        return all(within(t, kw + run[t]) for t, kw in enumerate(self.as_scheduled)) or all(
            within(t, self.panels_on[t] + kw) or within(t, self.panels_off[t] + kw)
            for t, kw in enumerate(run)
        )


def _room(case: Case, load: _Load) -> _Room:
    config, schedule = case.config, case.result.schedule
    others = [n for n in [*config.static_loads, *config.deferrable_loads] if n != load.name]
    panels_off = [-sum(step.devices[n].kw for n in others if n in step.devices) for step in schedule]
    panels_on = list(panels_off)
    for name, panels in config.pv_arrays.items():
        forecast = own_forecast(
            name, case.bundle.pv_forecasts, case.bundle.pv_forecast, len(config.pv_arrays)
        )
        most_kw = min([panels.max_power_kw, *(panels.production_stages or [])[-1:]])
        fixed = cannot_be_limited(panels)
        for t in range(len(schedule)):
            available = min(most_kw, max(0.0, forecast[t]))
            panels_on[t] -= available
            panels_off[t] -= available if fixed else 0.0
    grid, caps = config.grid, config.constraints
    most_export = min(kw for kw in (grid.export_limit_kw, caps.max_export_kw) if kw is not None)
    most_import = min(kw for kw in (grid.import_limit_kw, caps.max_import_kw) if kw is not None)
    return _Room(
        as_scheduled=[
            step.grid_import_kw - step.grid_export_kw - kw
            for step, kw in zip(schedule, load.drawn, strict=True)
        ],
        panels_on=panels_on,
        panels_off=panels_off,
        lowest=[-max(most_export, step.grid_export_kw) for step in schedule],
        highest=[max(most_import, step.grid_import_kw) for step in schedule],
    )


def _loads(case: Case) -> Iterator[_Load]:
    solve = case.bundle.solve_time_utc

    def step_of(moment: datetime) -> float:
        return (moment - solve).total_seconds() / 3600 / STEP_HOURS

    for name, config in case.config.deferrable_loads.items():
        window = case.bundle.deferrable_windows.get(name)
        start = case.bundle.deferrable_start_times.get(name)
        committed = None if start is None else step_of(start)
        if committed is not None and committed + len(config.power_profile) <= _TIME_TOLERANCE:
            # That run has ended. A window asks for a new one.
            committed = None
        yield _Load(
            name=name,
            profile=config.power_profile,
            drawn=[-setpoint.kw for _, setpoint in case.setpoints(name)],
            window=(step_of(window.earliest), step_of(window.latest)) if window else None,
            committed=committed,
        )


@rule("DL-01")
def one_run_follows_the_profile(case: Case) -> Iterator[Finding]:
    """The load makes one complete, unbroken run with the power of its profile.

    It makes none when there is no window, or when its window or the grid
    connection has no room for a run. DL-04 judges a run after the window. A run with a
    published start may lie partly outside the horizon.
    """
    for load in _loads(case):
        idle = all(abs(kw) <= TOLERANCE for kw in load.drawn)
        if idle and load.committed is None:
            starts = load.starts_in_window()
            if starts and any(_room(case, load).fits(load, s) for s in starts):
                yield Finding("does not run, though its window has room for a run", device=load.name)
        elif not load.placements():
            yield Finding(
                f"power {[round(kw, 4) for kw in load.drawn]} is not one run of {load.profile}",
                device=load.name,
            )
        elif idle and not any(load.follows_commitment(s) for s in load.placements()):
            yield Finding("does not run, though its start is published", device=load.name)


@rule("DL-02")
def the_run_is_where_it_may_be(case: Case) -> Iterator[Finding]:
    """The run starts and ends inside the window, or follows the published start.

    A published start takes the place of the window until that run has ended. A run
    starts after the window only if the grid connection has no room for it inside.
    """
    for load in _loads(case):
        placements = load.placements()
        # DL-01 reports a load that does not run but must.
        if not placements or all(abs(kw) <= TOLERANCE for kw in load.drawn):
            continue
        if load.committed is not None:
            if not any(load.follows_commitment(s) for s in placements):
                yield Finding(
                    f"starts at step {placements[0]}, but its start is published for "
                    f"step {load.committed:g}",
                    max(0, placements[0]),
                    load.name,
                )
        elif not any(load.fits_window(s) for s in placements):
            if placements[0] in load.late_starts():
                room = _room(case, load)
                fitting = [s for s in load.starts_in_window() if room.fits(load, s)]
                if fitting:
                    yield Finding(
                        f"runs after its window, but a run from step {fitting[0]} fits",
                        placements[0],
                        load.name,
                    )
                continue
            allowed = "it has no window"
            if load.window is not None:
                allowed = f"its window is from step {load.window[0]:g} to {load.window[1]:g}"
            yield Finding(
                f"runs from step {placements[0]} to {placements[0] + len(load.profile)}, but "
                f"{allowed}",
                max(0, placements[0]),
                load.name,
            )


@rule("DL-03")
def a_late_run_starts_as_soon_as_it_fits(case: Case) -> Iterator[Finding]:
    """A run after the window starts in the first step in which it fits."""
    for load in _loads(case):
        placements = load.placements()
        idle = all(abs(kw) <= TOLERANCE for kw in load.drawn)
        late = load.late_starts()
        if load.committed is not None or idle or not placements or placements[0] not in late:
            continue
        room = _room(case, load)
        for start in late[: late.index(placements[0])]:
            if room.fits(load, start):
                yield Finding(
                    f"starts after its window, and not in step {start}, where it fits",
                    placements[0],
                    load.name,
                )
                break


@rule("DL-04")
def only_a_run_that_fits_nowhere_is_left_out(case: Case) -> Iterator[Finding]:
    """An appliance is left out only if its run does not fit after its window either."""
    for load in _loads(case):
        if load.committed is not None or any(abs(kw) > TOLERANCE for kw in load.drawn):
            continue
        room = _room(case, load) if load.late_starts() else None
        for start in load.late_starts():
            # DL-01 reports a run that fits inside the window.
            if room and room.fits(load, start) and not any(
                room.fits(load, s) for s in load.starts_in_window()
            ):
                yield Finding(
                    f"is left out, though a run after its window fits from step {start}",
                    device=load.name,
                )
                break


@rule("DL-09")
def the_recommended_start_is_the_start_of_the_run(case: Case) -> Iterator[Finding]:
    """The recommended start is the first step in which the appliance draws power.

    Without a run there is none. An appliance with a published start follows that.
    """
    result = case.result
    for load in _loads(case):
        if load.committed is not None:
            continue
        runs = [t for t, kw in enumerate(load.drawn) if abs(kw) > TOLERANCE]
        planned = (
            result.solve_time_utc + timedelta(hours=runs[0] * STEP_HOURS) if runs else None
        )
        recommended = result.deferrable_recommended_starts.get(load.name)
        if recommended != planned:
            yield Finding(
                f"the recommended start is {recommended}, but the run starts at {planned}",
                device=load.name,
            )
