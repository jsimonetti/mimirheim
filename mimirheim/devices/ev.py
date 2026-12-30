"""EV charger device — models a vehicle battery with optional V2H discharge.

This module is structurally similar to ``battery.py`` with three key differences:

1. **Availability gate**: when the vehicle is not plugged in (``available=False``),
   all charge and discharge variables are forced to zero and no SOC tracking
   is performed.

2. **Charging window constraint**: when ``available=True``,
   ``inputs.window_latest`` is set, and ``inputs.target_soc_kwh`` is set,
   the SOC must reach ``inputs.target_soc_kwh`` by the step that corresponds
   to ``window_latest``. This is a hard constraint — the solver is not allowed
   to deliver the vehicle below its target charge.

3. **Discharge segments optional**: if ``config.discharge_segments`` is empty,
   no discharge variables are declared and the mode guard is skipped.

``solve_time_utc`` is accepted as an argument to ``add_constraints`` so that
window datetimes can be translated to step indices. It must be supplied by the
model builder; it is not fetched from the IO layer.

This module does not import from ``mimirheim.io``. All solver interactions go through
``ModelContext.solver`` (a ``SolverBackend``); ``python-mip`` is never imported here.
"""

import math
from collections.abc import Collection
from datetime import datetime
from typing import Any, ClassVar

from mimirheim.config.schema import EvConfig
from mimirheim.core.bundle import DeviceSetpoint, DeviceType, EvInputs, SolveBundle, SolveResult
from mimirheim.core.context import ModelContext
from mimirheim.core.recovery import allow_recovery
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy
from mimirheim.devices.efficiency import average_discharge_efficiency
from mimirheim.devices.inputs import require_inputs
from mimirheim.devices.storage import headroom_kw, is_outside_range, segment_efficiency


def _datetime_to_step(dt_value: datetime, solve_time: datetime, dt_hours: float) -> int:
    """Convert a wall-clock datetime to a horizon step index.

    Args:
        dt_value: The datetime to convert (e.g. ``window_latest``).
        solve_time: The UTC timestamp at which this solve cycle began.
        dt_hours: Duration of each step in hours (e.g. 0.25 for quarter-hourly).

    Returns:
        Zero-based step index. Clamped to a non-negative integer; no upper
        bound clamping is applied here (callers should clamp to ``len(ctx.T)-1``
        if needed).
    """
    delta_hours = (dt_value - solve_time).total_seconds() / 3600.0
    return max(0, int(delta_hours / dt_hours))


def _earliest_to_step(dt_value: datetime, solve_time: datetime, dt_hours: float) -> int:
    """Convert an earliest-charging time to the first step starting at or after it.

    Steps starting before ``dt_value`` may not charge, so the conversion
    rounds UP: an earliest time of 12:20 at quarter-hourly resolution maps
    to step 2 (starting 12:30) — rounding down would permit charging in the
    12:15–12:30 interval, before the window opens.

    Args:
        dt_value: The earliest charging datetime (``window_earliest``).
        solve_time: The UTC timestamp at which this solve cycle began.
        dt_hours: Duration of each step in hours (e.g. 0.25 for quarter-hourly).

    Returns:
        Zero-based step index, clamped to a non-negative integer. The 1e-9
        epsilon absorbs float error so an exact step boundary maps to the
        step starting on it.
    """
    delta_hours = (dt_value - solve_time).total_seconds() / 3600.0
    return max(0, math.ceil(delta_hours / dt_hours - 1e-9))


def _deadline_to_step(dt_value: datetime, solve_time: datetime, dt_hours: float) -> int:
    """Convert a departure deadline to the last step that ends at or before it.

    ``soc[t]`` is the state of charge at the END of step ``t``, so a deadline
    constraint must anchor to the last step whose end does not pass the
    deadline. A deadline exactly one hour after ``solve_time`` at
    quarter-hourly resolution maps to step 3 (ending at +1:00), not step 4
    (ending at +1:15) — anchoring at step 4 would count post-departure
    charging towards the target.

    Args:
        dt_value: The departure deadline (e.g. ``window_latest``).
        solve_time: The UTC timestamp at which this solve cycle began.
        dt_hours: Duration of each step in hours (e.g. 0.25 for quarter-hourly).

    Returns:
        Zero-based step index, or a negative value when no step ends at or
        before the deadline (deadline in the past or inside the first
        interval) — callers must treat that as "no usable step" rather than
        anchoring at step 0, which ends after the deadline. The 1e-9 epsilon
        absorbs float error so an exact step boundary maps to the step
        ending on it.
    """
    delta_hours = (dt_value - solve_time).total_seconds() / 3600.0
    return int(delta_hours / dt_hours + 1e-9) - 1


def charge_derate_line(config: EvConfig) -> tuple[float, float] | None:
    """Return the charge ceiling line ``(slope, intercept)`` or None.

    The ceiling on total charge power in kW at start-of-step SOC ``s`` is
    ``slope * s + intercept``. Shared by the solver constraint and the
    deliverability clamp so the two cannot diverge.
    """
    if config.reduce_charge_above_soc_kwh is None:
        return None
    max_charge_kw = sum(s.power_max_kw for s in config.charge_segments)
    slope = (config.reduce_charge_min_kw - max_charge_kw) / (
        config.capacity_kwh - config.reduce_charge_above_soc_kwh
    )
    return slope, max_charge_kw - slope * config.reduce_charge_above_soc_kwh


def max_charge_energy_kwh(config: EvConfig, soc_start_kwh: float, dt_hours: float) -> float:
    """Return the most energy the solver can store in one step, in kWh.

    The power cap is the full segment power, or the derate line at
    start-of-step SOC when that is lower, filled highest-efficiency segment
    first (the energy-maximising allocation). Does not apply the
    ``capacity_kwh`` limit; callers cap the resulting SOC.
    """
    line = charge_derate_line(config)
    remaining_kw = sum(s.power_max_kw for s in config.charge_segments)
    if line is not None:
        remaining_kw = min(remaining_kw, line[0] * soc_start_kwh + line[1])
    stored_kwh = 0.0
    for seg in sorted(config.charge_segments, key=lambda s: s.efficiency, reverse=True):
        kw = min(seg.power_max_kw, max(remaining_kw, 0.0))
        stored_kwh += kw * seg.efficiency * dt_hours
        remaining_kw -= kw
    return stored_kwh


def reachable_soc_kwh(
    config: EvConfig, soc_kwh: float, charge_steps: int, dt_hours: float
) -> float:
    """Return the highest SOC that charging in whole steps can reach.

    A charger with ``min_charge_kw`` cannot store less than one step at that
    power, so a vehicle that is almost full cannot be filled completely. See
    IMPLEMENTATION_DETAILS.md §8, subsection "Departure target and minimum
    charge power", also for why V2H discharge is not counted.

    Only the charger and the vehicle limit the result. The grid connection and
    other devices are not considered.

    Args:
        config: The charger.
        soc_kwh: SOC before the first charging step.
        charge_steps: Number of steps in which the vehicle may charge. Zero or
            less gives ``soc_kwh``.
        dt_hours: Duration of each step in hours.

    Returns:
        An SOC in kWh. The solver can reach it, and every lower target too.
    """
    min_charge_kw = config.min_charge_kw or 0.0
    can_reach_minimum = min_charge_kw <= sum(s.power_max_kw for s in config.charge_segments)
    # The least a charging step stores: minimum power, least efficient segments.
    least_kwh = 0.0
    remaining_kw = min_charge_kw
    for seg in sorted(config.charge_segments, key=lambda s: s.efficiency):
        kw = min(seg.power_max_kw, remaining_kw)
        least_kwh += kw * seg.efficiency * dt_hours
        remaining_kw -= kw
    line = charge_derate_line(config)

    highest = soc_kwh
    for steps in range(1, charge_steps + 1):
        # Where the taper is below the minimum power, the minimum is relaxed
        # and a step of any size fits. Elsewhere this many steps must fit below
        # capacity at minimum power. The 1e-9 absorbs float error.
        relaxed = line is not None and line[0] * highest + line[1] < min_charge_kw
        fits = soc_kwh + steps * least_kwh <= config.capacity_kwh + 1e-9
        if not relaxed and not (can_reach_minimum and fits):
            break
        highest = min(
            config.capacity_kwh, highest + max_charge_energy_kwh(config, highest, dt_hours)
        )
    return highest


class EvDevice:
    """Models an EV charger with optional V2H discharge as a MILP sub-problem.

    Each instance corresponds to one entry in ``config.ev``. The model builder
    creates one ``EvDevice`` per named EV in the config, calls
    ``add_variables`` once, then calls ``add_constraints`` with the live state
    from MQTT and the solve cycle's start time.

    Attributes:
        name: Device name matching the key in ``config.ev``.
        config: Static EV charger configuration.
        charge_seg: Maps ``(t, i)`` to the solver variable for the power
            delivered to the vehicle via charge segment ``i`` at step ``t``,
            in kW. Populated by ``add_variables``.
        discharge_seg: Maps ``(t, i)`` to the solver variable for power drawn
            from the vehicle (V2H) via segment ``i`` at step ``t``, in kW.
            Empty if ``config.discharge_segments`` is empty.
        soc: Maps ``t`` to the solver variable for vehicle SOC at the end of
            step ``t``, in kWh. Empty when ``available=False``.
        mode: Maps ``t`` to the binary mode variable. Only populated when
            discharge segments exist.
    """

    setpoint_type: ClassVar[DeviceType] = "ev_charger"
    baseline_total: ClassVar[HouseholdTotal | None] = None
    is_load: ClassVar[bool] = True
    enforcer_priority: ClassVar[int] = 2
    stops_load_balancing: ClassVar[bool] = False

    def __init__(self, name: str, config: EvConfig) -> None:
        """Initialise the EV device.

        Args:
            name: Device name, matching the key in ``MimirheimConfig.ev``.
            config: Validated static configuration for this EV charger.
        """
        self.name = name
        self.config = config
        self.charge_seg: dict[tuple[int, int], Any] = {}
        self.discharge_seg: dict[tuple[int, int], Any] = {}
        self.soc: dict[int, Any] = {}
        self.mode: dict[int, Any] = {}
        # Populated only when a minimum power floor needs an explicit idle
        # state. active[t] is 1 when the charger runs at step t and 0 when it
        # is at rest. See _needs_active_binary and add_constraints.
        self._active: dict[int, Any] = {}
        # Populated only when min_charge_kw must be relaxed inside the charge
        # derating zone. 1 when start-of-step SOC is far enough into the
        # derated zone that the ceiling is below min_charge_kw. See
        # _needs_derate_floor_relaxation and add_constraints.
        self._derate_floor_relaxed: dict[int, Any] = {}
        # True when build_and_solve handed this charger the direction binary
        # that all chargers share. Set by set_external_mode, which runs before
        # add_variables.
        self._mode_is_shared: bool = False
        self._dt: float = 0.25
        # Set to True by add_constraints when the vehicle is plugged in.
        # Used by terminal_soc_var to determine whether the SOC variable
        # at the last step is physically meaningful.
        self._available: bool = False
        self._initial_soc_kwh: float = 0.0
        # First step in which the vehicle may charge, from window_earliest.
        self._first_charge_step: int = 0

    def add_variables(self, ctx: ModelContext) -> None:
        """Declare all MIP variables for this EV charger.

        For each time step ``t`` in ``ctx.T`` and each charge segment ``i``:

        - ``charge_seg[t, i]``: Power delivered to the vehicle via segment
          ``i`` in kW. Bounded ``[0, segment.power_max_kw]``.

        For each time step ``t`` and each discharge segment ``i`` (only when
        ``config.discharge_segments`` is non-empty):

        - ``discharge_seg[t, i]``: Power drawn from the vehicle via segment
          ``i`` in kW (V2H discharge). Bounded ``[0, segment.power_max_kw]``.

        For each time step ``t``:

        - ``soc[t]``: Vehicle SOC in kWh. Bounded
          ``[config.min_soc_kwh, config.capacity_kwh]``.

        - ``mode[t]``: Binary direction variable. Only declared when
          discharge segments exist, to prevent simultaneous charge and
          discharge.

        Args:
            ctx: The current solve context.
        """
        self._dt = ctx.dt
        has_v2h = len(self.config.discharge_segments) > 0

        for t in ctx.T:
            for i, seg in enumerate(self.config.charge_segments):
                # charge_seg[t, i]: power delivered to the vehicle in kW via
                # segment i at step t. Upper bound = seg.power_max_kw (the
                # maximum that segment can carry). Ranges like 0–3.7 kW
                # (single-phase 16 A) or 0–7.4 kW (single-phase 32 A) are
                # typical.
                self.charge_seg[t, i] = ctx.solver.add_var(lb=0.0, ub=seg.power_max_kw)

            if has_v2h:
                for i, seg in enumerate(self.config.discharge_segments):
                    # discharge_seg[t, i]: power drawn from the vehicle to the
                    # home (V2H) via segment i at step t, in kW. Only created
                    # when the hardware supports bidirectional flow.
                    self.discharge_seg[t, i] = ctx.solver.add_var(
                        lb=0.0, ub=seg.power_max_kw
                    )

                # mode[t]: binary direction variable. 1 = charging, 0 = V2H
                # discharging. Required to prevent the LP from simultaneously
                # charging and discharging (see battery.py for a full
                # explanation of the Big-M pattern).
                #
                # Skipped when build_and_solve has already installed a shared
                # system-wide direction binary via set_external_mode; creating
                # one here as well would leave a free integer variable per step
                # that no constraint references.
                if t not in self.mode:
                    self.mode[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

            # soc[t]: vehicle state of charge at end of step t, in kWh.
            # Bounded by [min_soc_kwh, capacity_kwh] to protect the battery
            # and respect physical limits.
            self.soc[t] = ctx.solver.add_var(
                lb=self.config.min_soc_kwh,
                ub=self.config.capacity_kwh,
            )

        # active[t]: idle-state binary, declared only when a minimum power
        # floor needs an explicit rest state. See IMPLEMENTATION_DETAILS.md
        # §8, subsection "Idle-state binary (active[t])".
        if self._needs_active_binary():
            for t in ctx.T:
                self._active[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

        # derate_floor_relaxed[t]: region-indicator binary, 1 when start-of-step
        # SOC is far enough into the derated zone that the ceiling itself falls
        # below min_charge_kw, 0 otherwise. Declared only when the floor would
        # otherwise conflict with the ceiling. See IMPLEMENTATION_DETAILS.md §8,
        # subsection "EV charge derating floor relaxation".
        if self._needs_derate_floor_relaxation():
            for t in ctx.T:
                self._derate_floor_relaxed[t] = ctx.solver.add_var(
                    lb=0.0, ub=1.0, integer=True
                )

    def _needs_active_binary(self) -> bool:
        """Return True when a minimum power floor requires an explicit idle state.

        Three configurations need one:

        - A V2H charger with both ``min_charge_kw`` and ``min_discharge_kw``
          set. The direction binary cannot also encode "neither direction".
        - A V2H charger with either of them set that shares its direction with
          other chargers. A neighbour can then choose the direction that has
          the floor, also when this vehicle is full, empty or gone.
        - A charge-only charger with ``min_charge_kw`` set. There is no
          direction binary at all, so the floor would otherwise apply
          unconditionally and force the vehicle to charge on every step.

        Returns:
            True if ``add_variables`` should declare ``active[t]``.
        """
        has_v2h = len(self.config.discharge_segments) > 0
        if has_v2h:
            floors = (
                self.config.min_charge_kw is not None,
                self.config.min_discharge_kw is not None,
            )
            return all(floors) or (self._mode_is_shared and any(floors))
        return self.config.min_charge_kw is not None

    def _needs_derate_floor_relaxation(self) -> bool:
        """Return True when the derate ceiling can fall below min_charge_kw.

        Only relevant when charge derating and min_charge_kw are both
        configured, and only matters when the ceiling at capacity_kwh
        (reduce_charge_min_kw) is actually below the floor — otherwise the
        floor and the ceiling never conflict and the normal all-or-nothing
        floor already behaves correctly everywhere.

        Returns:
            True if add_variables should declare the region-indicator binary.
        """
        return (
            self.config.reduce_charge_above_soc_kwh is not None
            and self.config.min_charge_kw is not None
            and self.config.min_charge_kw > self.config.reduce_charge_min_kw
        )

    def add_constraints(
        self,
        ctx: ModelContext,
        inputs: EvInputs,
        solve_time_utc: datetime,
    ) -> None:
        """Add availability, SOC tracking, and window constraints.

        **Availability gate** — when ``inputs.available`` is ``False``, the
        vehicle is not plugged in. All charge and discharge variables are forced
        to zero. No SOC tracking constraint is added because the vehicle is off
        the charger and its SOC is not meaningful in the model.

        This constraint is critical for correctness: without it the solver
        could schedule charge power for an unplugged vehicle, which cannot
        be delivered and would corrupt the power balance.

        **SOC update** — when ``available=True``, a SOC equality constraint is
        added per step (identical in structure to the Battery device):

        .. code-block::

            soc[t] = soc[t-1]
                     + Σ_i (charge_efficiency_i × charge_seg[t,i] × dt)
                     - Σ_i ((1/discharge_efficiency_i) × discharge_seg[t,i] × dt)

        **Target SOC window constraint** — when ``available=True``,
        ``inputs.window_latest`` is set, and ``inputs.target_soc_kwh`` is set,
        the vehicle must reach ``inputs.target_soc_kwh`` by the step
        corresponding to ``window_latest``. This is a hard constraint, not a
        soft penalty: the solver must satisfy the user's departure requirement.

        If either field is absent, or if the window_latest step is beyond the
        horizon, no constraint is added.

        **Simultaneous charge/discharge guard** (Big-M) — only added when
        discharge segments exist; identical to the Battery implementation.

        Args:
            ctx: The current solve context.
            inputs: Validated live EV state including SOC, availability, and
                optional charging window.
            solve_time_utc: UTC timestamp at the start of this solve cycle.
                Used to translate ``window_latest`` to a step index.
        """
        has_v2h = len(self.config.discharge_segments) > 0
        max_charge_kw = sum(s.power_max_kw for s in self.config.charge_segments)
        max_discharge_kw = (
            sum(s.power_max_kw for s in self.config.discharge_segments)
            if has_v2h else 0.0
        )

        # Record availability for terminal_soc_var. The SOC tracking variables
        # exist for all steps regardless of availability, but when the vehicle
        # is not plugged in they are unconstrained free variables. Attaching a
        # terminal value to a free variable would distort the objective without
        # reflecting any physical reality.
        self._available = inputs.available
        self._initial_soc_kwh = inputs.soc_kwh
        self._first_charge_step = (
            0
            if inputs.window_earliest is None
            else _earliest_to_step(inputs.window_earliest, solve_time_utc, ctx.dt)
        )

        if not inputs.available:
            # Availability gate: vehicle not plugged in. Force all power to
            # zero; no SOC update constraint is added. See
            # IMPLEMENTATION_DETAILS.md §8, subsection "EV availability gate".
            for t in ctx.T:
                for i in range(len(self.config.charge_segments)):
                    ctx.solver.add_constraint(self.charge_seg[t, i] == 0.0)
                if has_v2h:
                    for i in range(len(self.config.discharge_segments)):
                        ctx.solver.add_constraint(self.discharge_seg[t, i] == 0.0)
            return

        # window_step: last step ending at or before window_latest (None if it
        # anchors no step in this horizon). departs_in_horizon gates the
        # post-departure zero constraints below; it is False for a deadline
        # already in the past (window_latest is retained, so a stale value
        # must not zero every step) and True even when the deadline falls
        # inside step 0 (window_step stays None, but every step is
        # post-departure — see last_dispatch_step below).
        window_step: int | None = None
        departs_in_horizon = False
        if inputs.window_latest is not None and inputs.window_latest > solve_time_utc:
            step = _deadline_to_step(inputs.window_latest, solve_time_utc, ctx.dt)
            if step < len(ctx.T):
                departs_in_horizon = True
                if step >= 0:
                    window_step = step

        # Charging may not begin before window_earliest: force the charge
        # segments to zero for every step that starts before it. Discharge
        # (V2H) is unaffected — the window constrains charging only.
        if inputs.window_earliest is not None:
            earliest_step = _earliest_to_step(
                inputs.window_earliest, solve_time_utc, ctx.dt
            )
            for t in ctx.T:
                if t >= earliest_step:
                    break
                for i in range(len(self.config.charge_segments)):
                    ctx.solver.add_constraint(self.charge_seg[t, i] == 0.0)

        # The vehicle leaves at window_latest: no charge or V2H discharge may
        # be scheduled after it. last_dispatch_step is -1 (gating every step)
        # when the deadline falls inside step 0.
        if departs_in_horizon:
            last_dispatch_step = window_step if window_step is not None else -1
            for t in ctx.T:
                if t <= last_dispatch_step:
                    continue
                for i in range(len(self.config.charge_segments)):
                    ctx.solver.add_constraint(self.charge_seg[t, i] == 0.0)
                if has_v2h:
                    for i in range(len(self.config.discharge_segments)):
                        ctx.solver.add_constraint(self.discharge_seg[t, i] == 0.0)

        # A vehicle measured outside its range returns to it first, as far as
        # its window and the charger allow. As in Battery, within_range[t] is
        # soc[t], moved to the nearest limit.
        within_range = self.soc
        start_within_range = min(
            max(inputs.soc_kwh, self.config.min_soc_kwh), self.config.capacity_kwh
        )
        too_low = inputs.soc_kwh < self.config.min_soc_kwh
        first_step = 0
        if too_low:
            step_kwh = max_charge_energy_kwh(self.config, start_within_range, ctx.dt)
            first_step = self._first_charge_step
        else:
            step_kwh = -ctx.dt * sum(
                s.power_max_kw / s.efficiency for s in self.config.discharge_segments
            )
        steps_connected = len(ctx.T)
        if departs_in_horizon:
            steps_connected = 0 if window_step is None else window_step + 1
        self.soc = allow_recovery(
            ctx,
            device=self.name,
            state=within_range,
            start=inputs.soc_kwh,
            low=self.config.min_soc_kwh,
            high=self.config.capacity_kwh,
            best=lambda t, soc: soc + (step_kwh if first_step <= t < steps_connected else 0.0),
            kwh_per_unit=1.0,
            worst=0.0 if too_low else inputs.soc_kwh,
        )

        for t in ctx.T:
            # --- Energy balance for SOC update ---
            energy_stored = sum(
                seg.efficiency * self.charge_seg[t, i] * ctx.dt
                for i, seg in enumerate(self.config.charge_segments)
            )
            energy_drawn = sum(
                (1.0 / seg.efficiency) * self.discharge_seg[t, i] * ctx.dt
                for i, seg in enumerate(self.config.discharge_segments)
            ) if has_v2h else 0.0

            soc_prev = inputs.soc_kwh if t == 0 else self.soc[t - 1]
            ctx.solver.add_constraint(
                self.soc[t] - energy_stored + energy_drawn == soc_prev
            )

            total_charge = sum(
                self.charge_seg[t, i]
                for i in range(len(self.config.charge_segments))
            )
            total_discharge = sum(
                self.discharge_seg[t, i]
                for i in range(len(self.config.discharge_segments))
            ) if has_v2h else 0.0

            # --- Big-M simultaneous charge/discharge guard ---
            if has_v2h:
                ctx.solver.add_constraint(
                    total_charge <= max_charge_kw * self.mode[t]
                )
                ctx.solver.add_constraint(
                    total_discharge <= max_discharge_kw * (1 - self.mode[t])
                )

            # Minimum operating power floors (min_charge_kw / min_discharge_kw).
            # See IMPLEMENTATION_DETAILS.md §8, subsection "Idle-state binary
            # (active[t])" for why mode[t] alone cannot express these and for
            # the constraint shapes below (V2H-with-both-floors,
            # charge-only-with-a-floor, and at-most-one-floor-on-V2H).
            # relaxed[t]: 0 in the normal zone (floor below applies as-is), 1
            # once the derate ceiling has fallen below min_charge_kw (floor
            # subtracted out below, see the region-indicator Big-M constraints
            # added after this loop). .get(t, 0) defaults to the "always
            # normal zone" constant 0 when _needs_derate_floor_relaxation() is
            # False, so configs without this interaction keep today's floor
            # shape unchanged.
            relaxed = self._derate_floor_relaxed.get(t, 0)

            if t in self._active:
                if has_v2h:
                    ctx.solver.add_constraint(
                        total_charge <= max_charge_kw * self._active[t]
                    )
                    ctx.solver.add_constraint(
                        total_discharge <= max_discharge_kw * self._active[t]
                    )
                    # With a shared direction, one of the two floors can be
                    # missing here (see _needs_active_binary).
                    if self.config.min_charge_kw is not None:
                        ctx.solver.add_constraint(
                            total_charge
                            >= self.config.min_charge_kw
                            * (self.mode[t] + self._active[t] - 1 - relaxed)
                        )
                    if self.config.min_discharge_kw is not None:
                        ctx.solver.add_constraint(
                            total_discharge
                            >= self.config.min_discharge_kw
                            * (self._active[t] - self.mode[t])
                        )
                else:
                    ctx.solver.add_constraint(
                        total_charge <= max_charge_kw * self._active[t]
                    )
                    ctx.solver.add_constraint(
                        total_charge
                        >= self.config.min_charge_kw * (self._active[t] - relaxed)
                    )
            elif has_v2h:
                if self.config.min_charge_kw is not None:
                    ctx.solver.add_constraint(
                        total_charge
                        >= self.config.min_charge_kw * (self.mode[t] - relaxed)
                    )
                if self.config.min_discharge_kw is not None:
                    ctx.solver.add_constraint(
                        total_discharge
                        >= self.config.min_discharge_kw * (1 - self.mode[t])
                    )

        # Power derating near full capacity: linear charge power reduction
        # evaluated against start-of-step SOC, identical in shape to the
        # Battery device's charge derating. See IMPLEMENTATION_DETAILS.md §8,
        # subsection "Power derating near SOC extremes" for the two-point
        # derivation and why start-of-step SOC.
        derate_line = charge_derate_line(self.config)
        if derate_line is not None:
            slope_c, rhs_c = derate_line
            for t in ctx.T:
                soc_prev = start_within_range if t == 0 else within_range[t - 1]
                total_charge = sum(
                    self.charge_seg[t, i]
                    for i in range(len(self.config.charge_segments))
                )
                # total_charge[t], in kW, may not exceed the ceiling line
                # evaluated at soc_prev; slack (non-binding) below the
                # threshold since rhs_c then exceeds max_charge_kw.
                ctx.solver.add_constraint(total_charge - slope_c * soc_prev <= rhs_c)

        # Region-indicator binary linking derate_floor_relaxed[t] to start-of-step
        # SOC: 1 once the ceiling at soc_prev has fallen below min_charge_kw, 0
        # below that point. soc_break is the SOC at which the ceiling line
        # crosses min_charge_kw. See IMPLEMENTATION_DETAILS.md §8, subsection
        # "EV charge derating floor relaxation" for the Big-M derivation.
        if self._needs_derate_floor_relaxation():
            soc_break = (
                (self.config.min_charge_kw - rhs_c) / slope_c
            )
            # big_m bounds the largest possible gap between soc_prev and
            # soc_break, so the inactive side of each Big-M pair is always slack.
            big_m = self.config.capacity_kwh - self.config.min_soc_kwh
            for t in ctx.T:
                soc_prev = start_within_range if t == 0 else within_range[t - 1]
                relaxed = self._derate_floor_relaxed[t]
                # relaxed[t]=0 forces soc_prev <= soc_break (normal zone);
                # relaxed[t]=1 forces soc_prev >= soc_break (relaxed zone).
                ctx.solver.add_constraint(
                    soc_prev - soc_break <= big_m * relaxed
                )
                ctx.solver.add_constraint(
                    soc_break - soc_prev <= big_m * (1 - relaxed)
                )

        # Target SOC window constraint: a hard lower bound on soc[window_step],
        # not a penalty, because a partially-charged vehicle that cannot
        # complete a journey is a safety failure, not a cost inefficiency. If
        # unreachable the solve goes infeasible rather than silently falling
        # short. Only applied when both fields are present; otherwise the
        # solver charges opportunistically based on price and terminal value.
        if window_step is not None and inputs.target_soc_kwh is not None:
            ctx.solver.add_constraint(
                self.soc[window_step] >= inputs.target_soc_kwh
            )

    def terminal_soc_var(self, ctx: ModelContext) -> Any | None:
        """Return the solver variable for the vehicle's SOC at the last step.

        The terminal value prices each kWh retained at the end of the horizon
        at the average import price, after discharge losses, because a V2H-capable vehicle can
        discharge it later to displace grid import. Without that value the
        solver could drain a V2H vehicle near the end of the horizon.

        Returns ``None`` in two cases:

        - The vehicle is not plugged in. The SOC tracking constraints are then
          absent, making the SOC variables free (unconstrained). Attaching a
          terminal value to a free variable would cause the solver to set it
          to an arbitrary extreme without any physical meaning.
        - The charger has no discharge segments (charge-only). Energy charged
          into the vehicle can never return to the house, so it has no future
          value to the household. Valuing it would reward charging beyond the
          target whenever the price is below the horizon average. Without the
          terminal value, energy beyond the target is charged only when that
          lowers the cost on its own, for example at a negative import price.

        Args:
            ctx: The current solve context. Used to identify the last step.

        Returns:
            The solver variable ``soc[T-1]`` if the vehicle is available and
            V2H-capable, otherwise ``None``.
        """
        if not self._available or not self.config.discharge_segments:
            return None
        return self.soc.get(ctx.T[-1])

    def set_external_mode(self, mode_vars: dict[int, Any]) -> None:
        """Replace per-step mode variables with externally-supplied shared ones.

        Called by ``build_and_solve`` when two or more EV chargers are present,
        to prevent an anti-roundtrip loss by forcing all EVs with V2H to share
        one charge/discharge direction binary. A charge-only EV ignores it and
        may charge while another EV discharges. See IMPLEMENTATION_DETAILS.md
        §8, subsection "Anti-roundtrip direction binary".

        Must be called before ``add_variables``, which skips creating a
        per-device binary for any step already present in ``self.mode``.

        Args:
            mode_vars: Dict mapping step index ``t`` to the shared binary
                solver variable for that step.
        """
        self.mode = dict(mode_vars)
        self._mode_is_shared = True

    def net_power(self, t: int) -> Any:
        """Return the net power expression at step ``t``.

        Positive = V2H discharge (producing power for the home). Negative =
        charging (consuming power from the home bus).

        Args:
            t: Time step index.

        Returns:
            A linear expression or float representing net power in kW.
        """
        total_discharge = sum(
            self.discharge_seg[t, i]
            for i in range(len(self.config.discharge_segments))
        ) if self.discharge_seg else 0.0

        total_charge = sum(
            self.charge_seg[t, i]
            for i in range(len(self.config.charge_segments))
        )
        return total_discharge - total_charge

    def objective_terms(self, t: int) -> Any:
        """Return the wear cost penalty at step ``t``.

        Identical in structure to ``Battery.objective_terms``: a positive term
        in the minimisation objective that discourages unnecessary throughput.

        Args:
            t: Time step index.

        Returns:
            A linear expression in EUR, or ``0`` if wear cost is zero.
        """
        if self.config.wear_cost_eur_per_kwh == 0.0:
            return 0

        total_charge = sum(
            self.charge_seg[t, i]
            for i in range(len(self.config.charge_segments))
        )
        total_discharge = sum(
            self.discharge_seg[t, i]
            for i in range(len(self.config.discharge_segments))
        ) if self.discharge_seg else 0.0

        return (
            self.config.wear_cost_eur_per_kwh
            * (total_charge + total_discharge)
            * self._dt
        )

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return the energy in the car, if it is plugged in and can discharge."""
        final_kwh = self.terminal_soc_var(ctx)
        if final_kwh is None:
            return None
        return StoredEnergy(
            final_kwh,
            self._initial_soc_kwh,
            average_discharge_efficiency(self.config.discharge_segments, None),
        )

    def baseline_power_kw(self, ctx: ModelContext) -> list[float]:
        """Return the power of a car that charges at full power as soon as it may.

        That is from the first step, or from ``window_earliest`` if that is
        later, because the plan cannot charge before it either. It stops when
        the car holds the energy that it holds at the end of the plan. Zero for a car that can discharge, because that is storage, and
        for a car that is not plugged in.
        """
        power = [0.0] * len(ctx.T)
        if not self._available or self.config.discharge_segments:
            return power
        full_kw = sum(seg.power_max_kw for seg in self.config.charge_segments)
        derate_line = charge_derate_line(self.config)
        soc_kwh = self._initial_soc_kwh
        needed_kwh = ctx.solver.var_value(self.soc[ctx.T[-1]]) - soc_kwh
        for t in ctx.T[self._first_charge_step :]:
            step_kw = full_kw
            if derate_line is not None:
                step_kw = min(full_kw, max(0.0, derate_line[0] * soc_kwh + derate_line[1]))
            step_kwh = max_charge_energy_kwh(self.config, soc_kwh, ctx.dt)
            # A remainder this small is solver rounding, not energy to deliver.
            if needed_kwh <= 1e-9 or step_kwh <= 0.0:
                break
            share = min(1.0, needed_kwh / step_kwh)
            power[t] = -step_kw * share
            needed_kwh -= step_kwh * share
            soc_kwh += step_kwh * share
        return power

    def idle_power_kw(self, bundle: SolveBundle) -> list[float] | None:
        """Return zero power: the car keeps its charge."""
        return [0.0] * len(bundle.horizon_prices)

    def must_act(self, bundle: SolveBundle) -> bool:
        """Return whether a connected car has a deadline ahead or must return to its range.

        Too much charge does not count without V2H, because the charger cannot
        discharge the car.
        """
        inputs = bundle.ev_inputs[self.name]
        if not inputs.available:
            return False
        if (
            inputs.target_soc_kwh is not None
            and inputs.window_latest is not None
            and inputs.window_latest > bundle.solve_time_utc
        ):
            return True
        highest_kwh = self.config.capacity_kwh if self.config.discharge_segments else math.inf
        return is_outside_range(inputs.soc_kwh, self.config.min_soc_kwh, highest_kwh)

    def is_connected(self, bundle: SolveBundle) -> bool:
        """Return whether a car is plugged in. Without a signal there is none."""
        inputs = bundle.ev_inputs.get(self.name)
        return inputs is not None and inputs.available

    @property
    def can_balance_load(self) -> bool:
        """Whether the charger has a load-balancing mode and a topic for it."""
        return self.config.has_loadbalance_output

    @property
    def can_enforce(self) -> bool:
        """Whether the charger has a zero-exchange mode."""
        return self.config.capabilities.zero_exchange

    @property
    def enforcer_wear_eur_per_kwh(self) -> float:
        """Zero: arbitration does not count the wear cost of a car."""
        return 0.0

    def enforcer_headroom_kw(
        self, result: SolveResult, bundle: SolveBundle, margin_kw: float
    ) -> list[float | None]:
        """Return how much more the car can charge, if one is plugged in.

        Its state of charge is not considered.
        """
        if not self.is_connected(bundle):
            return [None] * len(result.schedule)
        limit_kw = sum(s.power_max_kw for s in self.config.charge_segments)
        setpoints = [step.devices.get(self.name) for step in result.schedule]
        return [None if sp is None else headroom_kw(limit_kw, sp.kw) for sp in setpoints]

    def enforcer_efficiency(self, power_kw: float) -> float:
        """Return the charge efficiency at this power."""
        return segment_efficiency(self.config.charge_segments, power_kw)

    @classmethod
    def check_inputs(cls, bundle: SolveBundle, names: Collection[str]) -> None:
        """Require an entry in ``bundle.ev_inputs`` for each device."""
        require_inputs(bundle, "ev_inputs", "EV charger", names)

    def add_constraints_from(self, ctx: ModelContext, bundle: SolveBundle) -> None:
        """Add the constraints with the inputs of this device in the bundle."""
        self.add_constraints(
            ctx, bundle.ev_inputs[self.name], solve_time_utc=bundle.solve_time_utc
        )

    def read_setpoint(self, ctx: ModelContext, t: int, power_kw: float) -> DeviceSetpoint:
        """Return the solved setpoint for step ``t``."""
        # Arbitration sets the flags later. None means no such capability.
        caps = self.config.capabilities
        return DeviceSetpoint(
            kw=power_kw,
            type=self.setpoint_type,
            zero_exchange_active=False if caps.zero_exchange else None,
            loadbalance_active=False if caps.loadbalance else None,
            soc_kwh=ctx.solver.var_value(self.soc[t]),
        )
