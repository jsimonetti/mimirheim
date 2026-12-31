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
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any, ClassVar

from mimirheim.config.schema import EvConfig, max_power_kw
from mimirheim.core.bundle import DeviceSetpoint, DeviceType, EvInputs, SolveBundle, SolveResult
from mimirheim.core.context import ModelContext
from mimirheim.core.recovery import allow_shortfall
from mimirheim.core.start_plan import StartPlan
from mimirheim.core.steps import first_step_from, last_step_by
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy
from mimirheim.devices.derating import ceiling_kw, charge_ceiling_line
from mimirheim.devices.efficiency import average_discharge_efficiency
from mimirheim.devices.inputs import require_inputs
from mimirheim.devices.storage import (
    allow_charge_recovery,
    headroom_kw,
    is_outside_range,
    segment_efficiency,
)


def charge_derate_line(config: EvConfig) -> tuple[float, float] | None:
    """Return the charge ceiling line of a charger, see ``charge_ceiling_line``."""
    return charge_ceiling_line(
        max_power_kw(config.charge_segments),
        config.capacity_kwh,
        config.reduce_charge_above_soc_kwh,
        config.reduce_charge_min_kw,
    )


def max_charge_energy_kwh(config: EvConfig, soc_start_kwh: float, dt_hours: float) -> float:
    """Return the most energy the solver can store in one step, in kWh.

    The power cap is the full segment power, or the derate line at
    start-of-step SOC when that is lower, filled highest-efficiency segment
    first (the energy-maximising allocation). Does not apply the
    ``capacity_kwh`` limit; callers cap the resulting SOC.
    """
    remaining_kw = ceiling_kw(
        charge_derate_line(config), max_power_kw(config.charge_segments), 0.0, soc_start_kwh
    )
    stored_kwh = 0.0
    for seg in sorted(config.charge_segments, key=lambda s: s.efficiency, reverse=True):
        kw = min(seg.power_max_kw, remaining_kw)
        stored_kwh += kw * seg.efficiency * dt_hours
        remaining_kw -= kw
    return stored_kwh


def reachable_soc_kwh(
    config: EvConfig, soc_kwh: float, charge_steps: int, dt_hours: float
) -> float:
    """Return the highest SOC that charging in whole steps can reach.

    A charger with ``min_charge_kw`` cannot store less than one step at that
    power, so a vehicle that is almost full cannot be filled completely. See
    ADR 0005, "The departure target of a car", also for why V2H discharge is
    not counted.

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
    can_reach_minimum = min_charge_kw <= max_power_kw(config.charge_segments)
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
    takes_what_is_left: ClassVar[bool] = True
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
        # Used by stored_energy to determine whether the SOC variable
        # at the last step is physically meaningful.
        self._available: bool = False
        self._initial_soc_kwh: float = 0.0
        # First step in which the vehicle may charge, from window_earliest.
        self._first_charge_step: int = 0
        # Steps in which the vehicle may charge. Set by add_constraints when it is
        # plugged in.
        self._charge_steps = range(0)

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
        # floor needs an explicit rest state. See ADR 0004, "The idle state".
        if self._needs_active_binary():
            for t in ctx.T:
                self._active[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

        # derate_floor_relaxed[t]: region-indicator binary, 1 when start-of-step
        # SOC is far enough into the derated zone that the ceiling itself falls
        # below min_charge_kw, 0 otherwise. Declared only when the floor would
        # otherwise conflict with the ceiling. See ADR 0005, "Minimum power of
        # an EV charger near full".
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
        max_charge_kw = max_power_kw(self.config.charge_segments)
        max_discharge_kw = max_power_kw(self.config.discharge_segments)

        # Record availability for stored_energy. The SOC tracking variables
        # exist for all steps regardless of availability, but when the vehicle
        # is not plugged in they are unconstrained free variables. Attaching a
        # terminal value to a free variable would distort the objective without
        # reflecting any physical reality.
        self._available = inputs.available
        self._initial_soc_kwh = inputs.soc_kwh
        self._first_charge_step = (
            0
            if inputs.window_earliest is None
            else first_step_from(inputs.window_earliest, solve_time_utc, ctx.dt)
        )

        if not inputs.available:
            # Availability gate: vehicle not plugged in. Force all power to
            # zero; no SOC update constraint is added. See ADR 0005, "A car
            # that is not plugged in".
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
            step = last_step_by(inputs.window_latest, solve_time_utc, ctx.dt)
            if step < len(ctx.T):
                departs_in_horizon = True
                if step >= 0:
                    window_step = step

        # Charging may not begin before window_earliest: force the charge
        # segments to zero for every step that starts before it. Discharge
        # (V2H) is unaffected — the window constrains charging only.
        for t in ctx.T[: self._first_charge_step]:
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
        # its window and the charger allow, as in Battery.
        steps_connected = len(ctx.T)
        if departs_in_horizon:
            steps_connected = 0 if window_step is None else window_step + 1
        self._charge_steps = range(self._first_charge_step, steps_connected)
        self.soc, within_range, start_within_range = allow_charge_recovery(
            ctx,
            device=self.name,
            soc=self.soc,
            start_kwh=inputs.soc_kwh,
            lowest_kwh=self.config.min_soc_kwh,
            highest_kwh=self.config.capacity_kwh,
            most_stored_kwh=max_charge_energy_kwh(self.config, self.config.min_soc_kwh, ctx.dt),
            most_drawn_kwh=ctx.dt
            * sum(s.power_max_kw / s.efficiency for s in self.config.discharge_segments),
            charge_steps=self._charge_steps,
            discharge_steps=range(steps_connected),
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

            # Minimum operating power floors (min_charge_kw /
            # min_discharge_kw). See ADR 0004, "The idle state", for why
            # mode[t] alone cannot express these and for the constraint shapes
            # below (V2H-with-both-floors, charge-only-with-a-floor, and
            # at-most-one-floor-on-V2H). relaxed[t]: 0 in the normal zone
            # (floor below applies as-is), 1 once the derate ceiling has fallen
            # below min_charge_kw (floor subtracted out below, see the
            # region-indicator Big-M constraints added after this loop).
            # .get(t, 0) defaults to the "always normal zone" constant 0 when
            # _needs_derate_floor_relaxation() is False, so configs without
            # this interaction keep today's floor shape unchanged.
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
        # Battery device's charge derating. See ADR 0005, "Reduced power near
        # full and near empty", for the two points and why start-of-step SOC.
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
        # crosses min_charge_kw. See ADR 0005, "Minimum power of an EV charger
        # near full".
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
        # complete a journey is a safety failure, not a cost inefficiency.
        # Only applied when both fields are present; otherwise the
        # solver charges opportunistically based on price and terminal value.
        if window_step is not None and inputs.target_soc_kwh is not None:
            missing: Any = 0.0
            if ctx.limits_may_give:
                # missing: charge in kWh that the car leaves short, when for example
                # the connection cannot carry the charger. ADR 0013.
                [missing] = allow_shortfall(
                    ctx,
                    device=self.name,
                    limit=f"a charge of {inputs.target_soc_kwh:.2f} kWh at departure",
                    unit="kWh",
                    most=[inputs.target_soc_kwh],
                )
            ctx.solver.add_constraint(
                self.soc[window_step] >= inputs.target_soc_kwh - missing
            )

    def set_external_mode(self, mode_vars: dict[int, Any]) -> None:
        """Replace per-step mode variables with externally-supplied shared ones.

        Called by ``build_and_solve`` when two or more EV chargers are present,
        to prevent an anti-roundtrip loss by forcing all EVs with V2H to share
        one charge/discharge direction binary. A charge-only EV ignores it and
        may charge while another EV discharges. See ADR 0004, "A shared
        direction".

        Must be called before ``add_variables``, which skips creating a
        per-device binary for any step already present in ``self.mode``.

        Args:
            mode_vars: Dict mapping step index ``t`` to the shared binary
                solver variable for that step.
        """
        self.mode = dict(mode_vars)
        self._mode_is_shared = True

    def start_plan(
        self, ctx: ModelContext, bundle: SolveBundle, spare_kw: Sequence[float]
    ) -> StartPlan:
        """Return a plan that charges to the target as soon as there is power left.

        Only charging or not is suggested, so the solver still chooses the power.
        """
        cfg = self.config
        inputs = bundle.ev_inputs[self.name]
        missing_kwh = (inputs.target_soc_kwh or 0.0) - inputs.soc_kwh
        most_kw = max_power_kw(cfg.charge_segments)
        # Counts every kWh at the lowest efficiency, so the car is never charged too late.
        efficiency = min(segment.efficiency for segment in cfg.charge_segments)
        power_kw = [0.0] * len(ctx.T)
        for t in self._charge_steps:
            kw = min(most_kw, spare_kw[t])
            if missing_kwh > 0.0 and kw > 0.0 and kw >= (cfg.min_charge_kw or 0.0):
                power_kw[t] = kw
                missing_kwh -= kw * efficiency * ctx.dt
        values = [(var, float(power_kw[t] > 0.0)) for t, var in self._active.items()]
        # The direction stays on charging, so that no car discharges. Only where the
        # minimum power applies to every step in that direction, it follows the plan.
        always = bool(self._active) or cfg.min_charge_kw is None
        values += [(var, float(always or power_kw[t] > 0.0)) for t, var in self.mode.items()]
        return StartPlan(values=values, power_kw=power_kw)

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
        """Return the energy in the car, if it is plugged in and can discharge.

        Without a value for it, the solver could drain such a car near the end of
        the horizon. There is none in two cases:

        - The car is not plugged in. Nothing constrains its SOC variables then,
          and the solver would set a valued one to an arbitrary extreme.
        - The charger cannot discharge. Energy in the car never returns to the
          house, so it has no value there. Valuing it would reward charging
          beyond the target whenever the price is below the horizon average.
          Now that happens only when it lowers the cost on its own, for example
          at a negative import price.
        """
        if not self._available or not self.config.discharge_segments:
            return None
        return StoredEnergy(
            [self.soc[t] for t in ctx.T],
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
            step_kw = ceiling_kw(derate_line, full_kw, 0.0, soc_kwh)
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

    def idle_soc_kwh(self, bundle: SolveBundle) -> float | None:
        """Return the measured charge, or None if no car is plugged in."""
        return bundle.ev_inputs[self.name].soc_kwh if self.is_connected(bundle) else None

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
        """The wear cost of the battery of the car."""
        return self.config.wear_cost_eur_per_kwh

    def enforcer_headroom_kw(
        self, result: SolveResult, bundle: SolveBundle, margin_kw: float
    ) -> list[float | None]:
        """Return how much more the car can charge, if one is plugged in.

        Its state of charge is not considered.
        """
        if not self.is_connected(bundle):
            return [None] * len(result.schedule)
        limit_kw = max_power_kw(self.config.charge_segments)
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
        """Return the solved setpoint for step ``t``.

        A car that is not plugged in has no state of charge: the model does not
        track it, so the solver can give its variable any value.
        """
        # Arbitration sets the flags later. None means no such capability.
        caps = self.config.capabilities
        return DeviceSetpoint(
            kw=power_kw,
            type=self.setpoint_type,
            zero_exchange_active=False if caps.zero_exchange else None,
            loadbalance_active=False if caps.loadbalance else None,
            soc_kwh=ctx.solver.var_value(self.soc[t]) if self._available else None,
        )
