"""Rules for deferrable loads: DL-01 and DL-02.

A run is one pass through ``power_profile``. It is placed by the step in which
it starts, which is negative for a run that began before the solve. DL-01 asks
whether the power looks like one run at all, DL-02 whether that run is where it
may be.

Restated from README, "Deferrable load" and "Deferrable start time", and the
docstring of ``DeferrableLoadConfig``. README also says that a start time in
the future is ignored. Rule DL-02 of the spec, and the product, keep to it.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule

# Times are compared in steps. This is about a millisecond.
_TIME_TOLERANCE = 1e-6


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

    def must_run(self) -> bool:
        """Return whether some complete run fits both the window and the horizon."""
        return any(self.fits_window(s) for s in range(len(self.drawn) - len(self.profile) + 1))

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

    It makes none when no complete run fits, or when there is no window. A run
    with a published start may lie partly outside the horizon.
    """
    for load in _loads(case):
        idle = all(abs(kw) <= TOLERANCE for kw in load.drawn)
        if idle and load.committed is None:
            if load.must_run():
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

    A published start takes the place of the window until that run has ended.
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
            allowed = "it has no window"
            if load.window is not None:
                allowed = f"its window is from step {load.window[0]:g} to {load.window[1]:g}"
            yield Finding(
                f"runs from step {placements[0]} to {placements[0] + len(load.profile)}, but "
                f"{allowed}",
                max(0, placements[0]),
                load.name,
            )
