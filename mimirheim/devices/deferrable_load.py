"""Deferrable load device — schedules a fixed-duration load within a time window.

A deferrable load (washing machine, dishwasher, EV pre-conditioning, etc.) has
three properties:

- It draws power according to ``config.power_profile`` while running: one kW
  value per step, consumed in sequence from the first step of the run.
- It must run for exactly ``len(config.power_profile)`` consecutive time steps.
- The operator provides a window [``earliest``, ``latest``] within which the
  run must start and complete.

The solver chooses the optimal start time within the window to minimise cost.
This is a classic "fixed-duration scheduling" MIP formulation using a single
binary variable per eligible start step.

Once the load physically starts, the external automation publishes the actual
start datetime to ``topic_committed_start_time`` (see ``DeferrableLoadConfig``). From
that point mimirheim observes one of four states, determined by comparing
``solve_start`` against the committed ``start_time``:

1. **No start_time, window present** — binary optimisation. The solver picks
   the optimal start time. This is the pre-start state.

2. **start_time present, run entirely in the past** (``solve_start >= start_time
   + duration``) — the previous run has completed. Fall through to scheduling:
   if a window is present, re-schedule for a new run; otherwise no-op.

3. **start_time present, run currently active** (``start_time <= solve_start <
   start_time + duration``) — the load is running. Add fixed power draws for
   the remaining profile steps. No binary variable is used.

4. **start_time present, run starts in the future** (``solve_start < start_time``)
   — committed: the automation has accepted and programmed the start time. mimirheim
   does not re-optimise. ``net_power`` returns the profile values at the
   committed horizon step offsets, any window is ignored.

A run that does not fit on the grid connection gives no schedule in the first
attempt of a solve. In the second one (``ctx.limits_may_give``) state 1 also has the
starts after the window, and a variable that leaves the run out. States 3 and 4
do not change: the appliance draws its power whatever the plan says. See ADR
0013, "An appliance that does not fit".

If no window and no start_time are provided, the device adds no variables and
contributes zero power to the balance.

This module does not import from ``mimirheim.io``. All solver interactions go
through ``ModelContext.solver``. Window datetimes are translated to step
indices here, not in the IO layer.
"""

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any, ClassVar

from mimirheim.config.schema import DeferrableLoadConfig
from mimirheim.core.bundle import DeferrableWindow, DeviceSetpoint, DeviceType, SolveBundle
from mimirheim.core.context import ModelContext
from mimirheim.core.recovery import allow_overrun
from mimirheim.core.start_plan import StartPlan
from mimirheim.core.steps import STEP, STEP_HOURS, first_step_from, last_step_by, whole_steps
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy


def run_has_not_ended(config: DeferrableLoadConfig, start: datetime, now: datetime) -> bool:
    """Return whether a run with this published start is still to come or going on.

    The solver then follows the start, and does not plan the appliance itself.

    Args:
        config: The configuration of the appliance, for the length of its run.
        start: The start that the automation published.
        now: The time to judge at, normally the start of the solve.
    """
    return start + STEP * len(config.power_profile) > now


class DeferrableLoad:
    """Models a fixed-profile deferrable load as a binary scheduling problem.

    The only decision variable is ``start[t]`` — a binary variable that is 1
    if the load starts at step ``t``. Power at step ``t`` is derived from the
    profile and the active start variable, keeping the model compact.

    Once ``topic_committed_start_time`` has been received (the load has physically
    started), the device switches to fixed-draw mode: ``start`` is empty and
    ``net_power(t)`` returns the profile value for the profile offset
    ``_elapsed_steps + t`` for each still-running step and 0 afterwards. See
    the module-level docstring for the full state machine.

    Attributes:
        name: Device name matching the key in ``config.deferrable_loads``.
        config: Static deferrable load configuration.
        start: Maps eligible step indices to their binary start variable
            handle. Only the steps at which the load may begin appear, in the
            second attempt of a solve also those after its window; the rest
            of the horizon is absent rather than pinned to zero. Empty before
            ``add_constraints`` is called, if ``window`` is None, or when in
            fixed-draw or committed state.
        _fixed_steps: Number of horizon steps in which the load is fixed-on
            due to an active run (``start_time`` is in the past). Zero unless
            in running state. ``net_power(t)`` returns the profile value at
            ``_elapsed_steps + t`` for ``t < _fixed_steps``.
        _elapsed_steps: Profile steps already consumed before this horizon.
            Zero unless in running state.
        _committed_start_step: When the automation has published a future
            ``start_time`` (committed state), this is the horizon step at which
            the run is scheduled to begin. ``net_power(t)`` returns
            ``-profile[t - _committed_start_step]`` for the run's active steps.
            ``None`` unless in committed state.
        _left_out: Binary variable that is 1 if the schedule leaves the run out.
            ``None`` in the first attempt of a solve, where that is not allowed.
    """

    setpoint_type: ClassVar[DeviceType] = "deferrable_load"
    baseline_total: ClassVar[HouseholdTotal | None] = None
    is_load: ClassVar[bool] = True
    takes_what_is_left: ClassVar[bool] = False

    def __init__(self, name: str, config: DeferrableLoadConfig) -> None:
        """Initialise the deferrable load device.

        Args:
            name: Device name.
            config: Validated static configuration for this load.
        """
        self.name = name
        self.config = config
        self.start: dict[int, Any] = {}
        self._fixed_steps: int = 0  # non-zero only in "running" (active) state
        self._elapsed_steps: int = 0  # profile steps already consumed before this horizon
        self._committed_start_step: int | None = None  # set in "committed" (future) state
        self._left_out: Any = None  # set in the second attempt of a solve

    def add_variables(self, ctx: ModelContext) -> None:
        """No-op — variables are created in ``add_constraints``.

        Which start steps are eligible depends on the runtime window
        datetimes, and those are not known until ``add_constraints`` is
        called. This method exists to satisfy the Device Protocol.

        Args:
            ctx: The current solve context (unused).
        """

    def add_constraints(
        self,
        ctx: ModelContext,
        window: DeferrableWindow | None,
        solve_time_utc: datetime,
        start_time: datetime | None = None,
    ) -> None:
        """Add scheduling constraints for this run cycle.

        Determines the device state from ``start_time`` and ``solve_time_utc``
        and applies the matching modelling approach — see the module
        docstring for the four states and the order they are evaluated in.

        Args:
            ctx: The current solve context.
            window: The scheduling window for this cycle, or None if no run is
                scheduled.
            solve_time_utc: UTC timestamp at the start of this solve cycle,
                used to convert window datetimes to step indices.
            start_time: Actual start datetime published by the external
                automation when the load physically began. None if the load
                has not started yet.
        """
        duration = len(self.config.power_profile)
        horizon = len(ctx.T)

        # --- States 2 / 3 / 4: start_time is known ---
        if start_time is not None:
            elapsed_steps = whole_steps(start_time, solve_time_utc, ctx.dt)

            # State 2: run is entirely in the past — reschedule.
            # The retained start_time is stale; a new run should be scheduled
            # if a window is present. Fall through to the scheduling block.
            if elapsed_steps >= duration:
                pass  # fall through to State 1 scheduling logic

            # State 4: start_time is in the future — committed.
            # The automation has accepted and programmed this start time.
            # mimirheim must not alter the schedule. Convert the future datetime to
            # a horizon step index and record it; net_power will return the
            # profile values at those steps without any solver variable.
            elif elapsed_steps < 0:
                self._committed_start_step = whole_steps(solve_time_utc, start_time, ctx.dt)
                return

            else:
                # State 3: load is currently running.
                # remaining_steps = duration - elapsed_steps, capped to horizon.
                self._fixed_steps = min(duration - elapsed_steps, horizon)
                self._elapsed_steps = elapsed_steps
                return

        # --- State 1: binary scheduling ---
        if window is None:
            return

        # A window without room for a run leaves the load silent. An empty sum of
        # starts below would be ``0 == 1``, a plain bool that is no constraint.
        starts = self._possible_starts(window, solve_time_utc, horizon, ctx.dt)
        if not starts:
            return

        # start[t]: binary, 1 if the load begins at step t. Declared only for
        # steps in which it may start — every reader of self.start already skips
        # absent keys, so a fixed-zero variable for the rest of the horizon
        # would add an integer variable that could only ever be zero.
        # In the second attempt, the steps after the window follow, up to the
        # last one in which a whole run fits in the horizon.
        end = max(starts.stop, horizon - duration + 1) if ctx.limits_may_give else starts.stop
        for t in range(starts.start, end):
            self.start[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

        # Exactly one start within the window: without this, the solver would
        # either skip the load entirely or start it at every cheap step.
        eligible_starts = sum(self.start.values())
        if ctx.limits_may_give:
            # The first late start is one step later than the last one in time.
            late = {t - starts.stop + 1: self.start[t] for t in range(starts.stop, end)}
            self._left_out = allow_overrun(
                ctx, device=self.name, latest=window.latest, late_starts=late
            )
            eligible_starts = eligible_starts + self._left_out
        ctx.solver.add_constraint(eligible_starts == 1)

    def _possible_starts(
        self, window: DeferrableWindow, solve_time_utc: datetime, horizon: int, dt: float
    ) -> range:
        """Return the steps in which a run can start.

        The whole run must lie inside both the window and the horizon. There is no
        such step when the window has passed, has too little time left, or opens
        too late for this horizon.

        Args:
            window: The scheduling window.
            solve_time_utc: The start of step 0.
            horizon: The number of steps in this solve.
            dt: Length of a step in hours.
        """
        # The opening rounds up and the end rounds down, so that no part of the
        # run is outside the window.
        first = first_step_from(window.earliest, solve_time_utc, dt)
        last_step = min(last_step_by(window.latest, solve_time_utc, dt), horizon - 1)
        # Example: a run of 2 steps that must end with step 5 starts in step 4.
        return range(first, last_step - len(self.config.power_profile) + 2)

    def start_plan(
        self, ctx: ModelContext, bundle: SolveBundle, spare_kw: Sequence[float]
    ) -> StartPlan:
        """Return a plan that starts the run as soon as it fits on the connection."""
        profile = self.config.power_profile
        chosen = next(
            (
                k
                for k in sorted(self.start)
                if all(kw <= spare_kw[k + i] for i, kw in enumerate(profile))
            ),
            None,
        )
        values = [(var, float(k == chosen)) for k, var in self.start.items()]
        if self._left_out is not None:
            values.append((self._left_out, float(chosen is None)))
        power_kw = [0.0] * len(ctx.T)
        if chosen is not None:
            power_kw[chosen : chosen + len(profile)] = profile
        return StartPlan(values=values, power_kw=power_kw)

    def net_power(self, t: int) -> Any:
        """Return the net power at step ``t``, negative (consuming) when running.

        Checks device state in priority order (see module docstring): fixed-draw
        (running), committed, scheduling, or unscheduled/completed (returns 0).
        In scheduling state, the power at step ``t`` sums profile-weighted start
        variables for every start time that would place a running step at ``t``:

        .. code-block::

            net_power(t) = -Σ_{k = max(0, t - d + 1)}^{t} profile[t - k] × start[k]

        where ``d = len(profile)``. This is a linear expression in the binary
        variables.

        Args:
            t: Time step index.

        Returns:
            A linear expression representing net power in kW (negative when
            running), or a plain float in fixed-draw or committed state.
        """
        # Fixed-draw state: start_time is known and the load is running.
        if self._fixed_steps > 0:
            if t < self._fixed_steps:
                profile_idx = self._elapsed_steps + t
                return -self.config.power_profile[profile_idx]
            return 0.0

        # Committed state: start_time is set to a future time. The run is
        # modelled as a fixed-power draw at the scheduled horizon steps without
        # any solver variable.
        if self._committed_start_step is not None:
            step_in_run = t - self._committed_start_step
            if 0 <= step_in_run < len(self.config.power_profile):
                return -self.config.power_profile[step_in_run]
            return 0.0

        if not self.start:
            return 0

        profile = self.config.power_profile
        duration = len(profile)
        # For each eligible start step k that would cause the load to be
        # running at step t, multiply the corresponding profile offset
        # (t - k) by the binary start variable. The sum is weighted by the
        # actual power level for that offset in the run cycle.
        running = sum(
            profile[t - k] * self.start[k]
            for k in range(max(0, t - duration + 1), t + 1)
            if k in self.start
        )
        return -running

    def objective_terms(self, t: int) -> int:
        """Return zero — DeferrableLoad has no wear cost or objective penalty.

        Deferrable loads are purely demand devices. Their electricity
        consumption appears in the objective indirectly via the grid import
        cost: when the load runs at step ``t`` it displaces grid import (or
        export revenue) and the objective reflects this through the power
        balance. No additional objective term is required here.

        Args:
            t: Time step index (unused).

        Returns:
            Zero, always.
        """
        return 0

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return None: a load stores nothing."""
        return None

    def baseline_power_kw(self, ctx: ModelContext) -> list[float]:
        """Return the power of a run that starts as soon as its window allows.

        A load that is running or has a committed start is not planned by this
        solve, so it draws the same as in the plan. So does one that the plan
        leaves out, because the baseline delivers the same service.
        """
        if not self.start:
            return [float(self.net_power(t)) for t in ctx.T]
        power = [0.0] * len(ctx.T)
        if self._left_out is not None and ctx.solver.var_value(self._left_out) > 0.5:
            return power
        # The run fits: every step in ``start`` leaves room for the whole run.
        first = min(self.start)
        for offset, kw in enumerate(self.config.power_profile):
            power[first + offset] = -kw
        return power

    def idle_power_kw(self, bundle: SolveBundle) -> list[float] | None:
        """Return zero power: ``must_act`` rules idling out when a run is due."""
        return [0.0] * len(bundle.horizon_prices)

    def must_act(self, bundle: SolveBundle) -> bool:
        """Return whether a run must start in this horizon, or has not ended yet.

        A window counts only if the solver plans a run in it, see
        ``_possible_starts``. A retained start time from a run that has ended does
        not count.
        """
        start = bundle.deferrable_start_times.get(self.name)
        if start is not None and run_has_not_ended(self.config, start, bundle.solve_time_utc):
            return True
        window = bundle.deferrable_windows.get(self.name)
        return window is not None and bool(
            self._possible_starts(
                window, bundle.solve_time_utc, len(bundle.horizon_prices), STEP_HOURS
            )
        )

    @classmethod
    def check_inputs(cls, bundle: SolveBundle, names: Collection[str]) -> None:
        """Accept any bundle: a load without a window need not run."""

    def add_constraints_from(self, ctx: ModelContext, bundle: SolveBundle) -> None:
        """Add the constraints with the inputs of this device in the bundle."""
        self.add_constraints(
            ctx,
            window=bundle.deferrable_windows.get(self.name),
            solve_time_utc=bundle.solve_time_utc,
            start_time=bundle.deferrable_start_times.get(self.name),
        )

    def read_setpoint(self, ctx: ModelContext, t: int, power_kw: float) -> DeviceSetpoint:
        """Return the solved setpoint for step ``t``."""
        return DeviceSetpoint(kw=power_kw, type=self.setpoint_type)

    def chosen_start_step(self, ctx: ModelContext) -> int | None:
        """Return the first step of the planned run in which the load draws power.

        None if no run is planned, also when it did not fit and was left out.
        """
        if not self.start:
            return None
        for t in ctx.T:
            power = self.net_power(t)
            kw = power if isinstance(power, (int, float)) else ctx.solver.var_value(power)
            if abs(kw) > 1e-9:
                return t
        return None
