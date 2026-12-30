"""Battery device — models a DC-coupled residential battery in the MILP.

This module implements the Device Protocol for a battery. It declares MIP
variables for each charge and discharge segment and each time step, adds SOC
tracking constraints, enforces the simultaneous charge/discharge guard, and
contributes a wear cost term to the objective.

This module does not import from ``mimirheim.io``. It receives its runtime state
(current SOC) as a ``BatteryInputs`` argument to ``add_constraints`` and reads
its static parameters from ``BatteryConfig``. All solver interactions go through
``ModelContext.solver`` (a ``SolverBackend``); ``python-mip`` is never imported here.
"""

from collections.abc import Collection
from datetime import datetime
from itertools import pairwise
from typing import Any, ClassVar

from mimirheim.config.schema import BatteryConfig
from mimirheim.core.battery_care import CarePlan, care_plan
from mimirheim.core.bundle import (
    BatteryCareStatus,
    BatteryInputs,
    DeviceSetpoint,
    DeviceType,
    SolveBundle,
    SolveResult,
)
from mimirheim.core.context import ModelContext
from mimirheim.core.enforcement import ROUNDING_TOLERANCE
from mimirheim.core.recovery import allow_recovery
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy
from mimirheim.devices.derating import ceiling_kw, charge_ceiling_line, discharge_ceiling_line
from mimirheim.devices.efficiency import average_discharge_efficiency
from mimirheim.devices.inputs import require_inputs
from mimirheim.devices.storage import (
    bound_tolerance_kwh,
    headroom_kw,
    is_outside_range,
    near_bounds,
    segment_efficiency,
    soc_trajectory,
)

# Battery power in kW at or below which a step counts as idle. Solver output
# carries small rounding noise; this stops such noise being read as a planned
# charge or discharge that would lend a full or empty battery headroom.
_IDLE_KW: float = 0.05


class Battery:
    """Models a DC-coupled residential battery as a MILP sub-problem.

    Each instance corresponds to one entry in ``config.batteries``. The model
    builder creates one ``Battery`` per named battery in the config, calls
    ``add_variables`` once, then calls ``add_constraints`` with the live SOC
    from MQTT.

    Attributes:
        name: Device name matching the key in ``config.batteries``. Used by
            the power balance assembler and the MQTT publisher.
        config: Static battery configuration.
        charge_seg: Maps ``(t, i)`` to the solver variable for the power
            delivered to the battery via charge segment ``i`` at step ``t``,
            in kW. Populated by ``add_variables``.
        discharge_seg: Maps ``(t, i)`` to the solver variable for the power
            drawn from the battery via discharge segment ``i`` at step ``t``,
            in kW. Populated by ``add_variables``.
        soc: Maps ``t`` to the solver variable for the battery state of charge
            at the end of step ``t``, in kWh. Populated by ``add_variables``.
        mode: Maps ``t`` to the binary mode variable at step ``t``.
            1 = charging, 0 = discharging. Populated by ``add_variables``.
    """

    setpoint_type: ClassVar[DeviceType] = "battery"
    baseline_total: ClassVar[HouseholdTotal | None] = None
    is_load: ClassVar[bool] = False
    enforcer_priority: ClassVar[int] = 3
    stops_load_balancing: ClassVar[bool] = True

    def __init__(self, name: str, config: BatteryConfig) -> None:
        """Initialise the Battery device.

        Args:
            name: Device name, matching the key in ``MimirheimConfig.batteries``.
            config: Validated static configuration for this battery.
        """
        self.name = name
        self.config = config
        self.charge_seg: dict[tuple[int, int], Any] = {}
        self.discharge_seg: dict[tuple[int, int], Any] = {}
        self.soc: dict[int, Any] = {}
        self.mode: dict[int, Any] = {}
        # soc_low[t]: SOC deficit below optimal_lower_soc_kwh at step t, in kWh.
        # Populated only when optimal_lower_soc_kwh > min_soc_kwh.
        self._soc_low: dict[int, Any] = {}
        # active[t]: idle-state binary, populated only when a minimum power
        # floor needs an explicit rest state. See IMPLEMENTATION_DETAILS.md
        # §8, subsection "Idle-state binary (active[t])".
        self._active: dict[int, Any] = {}
        # True when build_and_solve handed this battery a system-wide direction
        # binary instead of letting it create its own. Set by set_external_mode,
        # which runs before add_variables.
        self._mode_is_shared: bool = False
        self._dt: float = 0.25  # set from ctx in add_variables

        # SOS2 piecewise-linear efficiency model fields.
        # Populated when config.charge_efficiency_curve is not None.
        self._use_sos2: bool = config.charge_efficiency_curve is not None
        # Weight solver variables keyed by (t, s) where s is breakpoint index.
        self._w_charge: dict[tuple[int, int], Any] = {}
        self._w_discharge: dict[tuple[int, int], Any] = {}
        # Precomputed linear expressions (solver objects) for AC and DC power.
        # charge_ac_kw[t] = Σ_s (w_charge[t, s] × P_c[s])
        # charge_dc_kw[t] = Σ_s (w_charge[t, s] × P_c[s] × η_c[s])
        # The full-charge policy's demands for the current solve cycle, set by
        # add_constraints. Read by the publisher for the status topic; None
        # until a solve has run, and inert when the policy is disabled.
        self.care: CarePlan | None = None
        # True when build_and_solve handed this battery a system-wide direction
        # binary instead of letting it create its own. Set by set_external_mode,
        # which runs before add_variables.
        self._mode_is_shared: bool = False
        # The full-charge target actually imposed on the model as
        # (step, soc_kwh), or None when none was. Set by
        # enforce_care_target after the builder has probed for a reachable
        # anchor; read for the status topic, where a target below
        # care.full_target_kwh is the signal that the policy could not be
        # honoured in full this cycle.
        self.care_target: tuple[int, float, int] | None = None
        # The measured SOC this solve started from. Recorded so the probe can
        # tell whether the battery arrived at the top already: the starting
        # state is a boundary like any soc[t], and a hold that begins there
        # needs one fewer constrained step.
        self.initial_soc_kwh: float | None = None
        self._last_full_utc: datetime | None = None
        self._care_since_utc: datetime | None = None
        self._charge_ac_expr: dict[int, Any] = {}
        self._charge_dc_expr: dict[int, Any] = {}
        self._discharge_ac_expr: dict[int, Any] = {}
        self._discharge_dc_expr: dict[int, Any] = {}

    def add_variables(self, ctx: ModelContext) -> None:
        """Declare all MIP variables for this battery.

        For each time step ``t`` in ``ctx.T`` and each charge segment ``i``:

        - ``charge_seg[t, i]``: Power delivered to the battery via segment ``i``
          in kW. Lower bound: 0 (non-negative power flow). Upper bound:
          ``segment.power_max_kw`` — the maximum power the segment can carry.
          The sum of all segment upper bounds equals the maximum charge power.

        - ``discharge_seg[t, i]``: Power drawn from the battery via segment ``i``
          in kW. Same bound structure as charge. The SOC update applies a
          per-segment efficiency loss in the discharge direction.

        For each time step ``t``:

        - ``soc[t]``: State of charge at the end of step ``t``, in kWh.
          Lower bound: ``config.min_soc_kwh`` — the minimum depth of discharge
          allowed to protect battery longevity. Upper bound:
          ``config.capacity_kwh`` — the usable cell capacity. Without these
          bounds, the solver would discharge below safe limits or charge beyond
          the physical maximum.

        - ``mode[t]``: Binary variable. 1 = charging is permitted; 0 =
          discharging is permitted. Used in the Big-M simultaneous
          charge/discharge guard added in ``add_constraints``. The guard is
          always applied — it is a mathematical necessity, not a hardware
          setting.

        Args:
            ctx: The current solve context. Variables are registered on
                ``ctx.solver``.
        """
        self._dt = ctx.dt

        if self._use_sos2:
            # SOS2 piecewise-linear efficiency model.
            # For each direction, introduce one weight variable per breakpoint.
            # The SOS2 constraint (added here via add_sos2) enforces that the
            # operating point lies on exactly one linear segment of the curve.
            charge_curve = self.config.charge_efficiency_curve
            discharge_curve = self.config.discharge_efficiency_curve

            for t in ctx.T:
                # --- Charge weights ---
                # w_charge[t, s] is the weight placed on breakpoint s by the solver.
                # Two adjacent weights can be nonzero (via the SOS2 constraint);
                # all others are driven to zero. The operating AC power and DC
                # power are the convex combinations Σ_s (w_s × P_s) and
                # Σ_s (w_s × P_s × η_s) respectively.
                w_c = [ctx.solver.add_var(lb=0.0, ub=1.0) for _ in charge_curve]
                ctx.solver.add_sos2(w_c, [bp.power_kw for bp in charge_curve])
                for s, var in enumerate(w_c):
                    self._w_charge[t, s] = var

                # Precompute the charge AC power expression (kW from the AC bus).
                ac_c: Any = 0
                for s, bp in enumerate(charge_curve):
                    if bp.power_kw > 0.0:
                        ac_c = ac_c + w_c[s] * bp.power_kw
                self._charge_ac_expr[t] = ac_c

                # Precompute the charge DC power expression (kW stored in the cells).
                # DC power = AC power × efficiency at this breakpoint.
                dc_c: Any = 0
                for s, bp in enumerate(charge_curve):
                    if bp.power_kw > 0.0:
                        dc_c = dc_c + w_c[s] * (bp.power_kw * bp.efficiency)
                self._charge_dc_expr[t] = dc_c

                # --- Discharge weights ---
                w_d = [ctx.solver.add_var(lb=0.0, ub=1.0) for _ in discharge_curve]
                ctx.solver.add_sos2(w_d, [bp.power_kw for bp in discharge_curve])
                for s, var in enumerate(w_d):
                    self._w_discharge[t, s] = var

                # Discharge AC power expression (kW delivered to the AC bus).
                ac_d: Any = 0
                for s, bp in enumerate(discharge_curve):
                    if bp.power_kw > 0.0:
                        ac_d = ac_d + w_d[s] * bp.power_kw
                self._discharge_ac_expr[t] = ac_d

                # Discharge DC power expression (kW drawn from the cells).
                # DC power drawn = AC power / efficiency (more energy leaves cells
                # than appears at the bus when efficiency < 1).
                dc_d: Any = 0
                for s, bp in enumerate(discharge_curve):
                    if bp.power_kw > 0.0:
                        dc_d = dc_d + w_d[s] * (bp.power_kw / bp.efficiency)
                self._discharge_dc_expr[t] = dc_d

                self.soc[t] = ctx.solver.add_var(
                    lb=self.config.min_soc_kwh,
                    ub=self.config.capacity_kwh,
                )
                self._declare_mode(ctx, t)
        else:
            # Stacked-segment model (existing behaviour).
            for t in ctx.T:
                for i, seg in enumerate(self.config.charge_segments):
                    # charge_seg[t, i] is the power flowing into the battery via
                    # efficiency segment i at time step t, in kilowatts. Each
                    # segment covers a power range [0, seg.power_max_kw] with a
                    # fixed efficiency. Using multiple segments approximates the
                    # real curve where efficiency varies with power level.
                    self.charge_seg[t, i] = ctx.solver.add_var(lb=0.0, ub=seg.power_max_kw)

                for i, seg in enumerate(self.config.discharge_segments):
                    # discharge_seg[t, i] is the power drawn from the battery via
                    # segment i at time step t, in kilowatts. The SOC update
                    # divides by segment efficiency (efficiency < 1 means more
                    # energy is extracted from the cells than appears at the DC
                    # bus — conversion loss).
                    self.discharge_seg[t, i] = ctx.solver.add_var(lb=0.0, ub=seg.power_max_kw)

                # soc[t] is the state of charge at the end of time step t, in
                # kilowatt-hours. The bounds enforce the operating window:
                # [min_soc_kwh, capacity_kwh]. Without the lower bound the solver
                # would discharge below the manufacturer's recommended depth of
                # discharge, accelerating cell degradation. Without the upper bound
                # the solver would overcharge beyond the physical cell capacity.
                self.soc[t] = ctx.solver.add_var(
                    lb=self.config.min_soc_kwh,
                    ub=self.config.capacity_kwh,
                )

                # mode[t] is a binary variable that encodes the charging direction
                # at time step t. 1 means charging is permitted; 0 means discharging
                # is permitted. It is used in the Big-M constraints below to prevent
                # the LP from simultaneously charging and discharging to exploit any
                # efficiency asymmetry as free energy. The guard is always applied —
                # omitting it would produce physically meaningless solutions.
                self._declare_mode(ctx, t)

        # Add soc_low[t] variables only when an optimal lower SOC is configured.
        # In the default case (optimal = 0) the penalty is off, and the variables
        # would only make the model larger.
        soc_low_ub = self.config.optimal_lower_soc_kwh - self.config.min_soc_kwh
        if soc_low_ub > 0.0:
            for t in ctx.T:
                # soc_low[t] is the SOC deficit below optimal_lower_soc_kwh at
                # step t, in kWh. When soc[t] >= optimal_lower_soc_kwh the
                # deficit constraint (added in add_constraints) is inactive and
                # soc_low[t] = 0 at its lower bound. When soc[t] <
                # optimal_lower_soc_kwh the constraint forces soc_low[t] to
                # equal the deficit.
                #
                # Upper bound: the largest possible deficit is when soc[t] ==
                # min_soc_kwh (the absolute floor), giving a deficit of
                # optimal_lower_soc_kwh - min_soc_kwh.
                self._soc_low[t] = ctx.solver.add_var(lb=0.0, ub=soc_low_ub)

        # active[t] is added only when a minimum power floor needs an explicit
        # idle state; see IMPLEMENTATION_DETAILS.md §8, subsection "Idle-state
        # binary (active[t])" for the full reasoning, including why a shared
        # mode[t] lowers the bar from "both floors set" to "either floor set".
        floors = (
            self.config.min_charge_kw is not None,
            self.config.min_discharge_kw is not None,
        )
        if all(floors) or (self._mode_is_shared and any(floors)):
            for t in ctx.T:
                self._active[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

    def _declare_mode(self, ctx: ModelContext, t: int) -> None:
        """Create the direction binary for step ``t`` unless one was supplied.

        ``build_and_solve`` calls ``set_external_mode`` before ``add_variables``
        when two or more batteries share a system-wide direction binary. In that
        case ``self.mode`` is already populated and creating a per-device binary
        would leave a free integer variable in the model for every step, bound
        by no constraint and priced by no objective term.

        Args:
            ctx: The current solve context.
            t: Time step index.
        """
        if t not in self.mode:
            self.mode[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

    def add_constraints(
        self,
        ctx: ModelContext,
        inputs: BatteryInputs,
        solve_time_utc: datetime | None = None,
    ) -> None:
        """Add SOC tracking and mode-guard constraints.

        This method must be called after ``add_variables`` and requires a fresh
        ``BatteryInputs`` reading with a current SOC value.

        **SOC update constraint** (for each ``t`` in ``ctx.T``):

        The SOC at the end of step ``t`` equals the SOC at the start (which is
        the SOC at the end of step ``t-1``, or ``inputs.soc_kwh`` for ``t=0``)
        plus energy stored minus energy drawn:

        .. code-block::

            soc[t] = soc[t-1]
                     + Σ_i (seg_i.efficiency × charge_seg[t, i] × dt)
                     - Σ_i ((1 / seg_i.efficiency) × discharge_seg[t, i] × dt)

        The asymmetry is intentional. The efficiency describes the conversion
        between the AC bus and the cells, and the loss is on the AC side in
        both directions: charging at 1 kW from the AC bus puts less than 1 kW
        into the cells, and delivering 1 kW to the AC bus takes more than 1 kW
        out of them.

        **Simultaneous charge/discharge guard** (Big-M, for each ``t``):

        The binary ``mode[t]`` forces the solver to choose exactly one direction
        per step. Without this guard, the LP can charge and discharge
        simultaneously to exploit any efficiency difference as free energy —
        a physically impossible result that inflates the objective.

        .. code-block::

            total_charge[t]    ≤ max_charge_kw    × mode[t]
            total_discharge[t] ≤ max_discharge_kw × (1 − mode[t])

        **Full-charge policy** — see ``_add_care_constraints``. Nothing is
        added unless ``config.soc_ratchet.enabled`` and a ``solve_time_utc``
        was supplied.

        Args:
            ctx: The current solve context.
            inputs: Validated live battery state from MQTT, providing the
                initial SOC used at ``t=0`` and the timestamp of the last
                measured full charge.
            solve_time_utc: UTC timestamp at the start of this solve cycle.
                Required by the full-charge policy to turn its interval into a
                horizon step. When None the policy is skipped, which is what
                the solver-only unit tests rely on.
        """
        max_charge_kw = self._max_charge_kw()
        max_discharge_kw = self._max_discharge_kw()

        # A battery measured outside min_soc_kwh..capacity_kwh returns to that
        # range first. within_range[t] is then the nearest limit, and otherwise
        # the same as soc[t]. The derating lines and the low-SOC penalty use it,
        # because they are only defined inside the range.
        within_range = self.soc
        start_within_range = min(max(inputs.soc_kwh, self.config.min_soc_kwh), self.config.capacity_kwh)
        too_low = inputs.soc_kwh < self.config.min_soc_kwh
        step_kwh = self._most_stored_kwh(ctx.dt) if too_low else -self._most_drawn_kwh(ctx.dt)
        self.soc = allow_recovery(
            ctx,
            device=self.name,
            state=within_range,
            start=inputs.soc_kwh,
            low=self.config.min_soc_kwh,
            high=self.config.capacity_kwh,
            best=lambda t, soc: soc + step_kwh,
            kwh_per_unit=1.0,
            worst=0.0 if too_low else inputs.soc_kwh,
        )

        for t in ctx.T:
            # --- Build the energy stored and energy drawn expressions ---

            if self._use_sos2:
                # SOS2 model: convex combination constraint enforces sum of weights = 1.
                # This ensures the solver interpolates on exactly one segment rather
                # than placing fractional weight on multiple non-adjacent breakpoints.
                charge_curve = self.config.charge_efficiency_curve
                discharge_curve = self.config.discharge_efficiency_curve
                ctx.solver.add_constraint(
                    sum(self._w_charge[t, s] for s in range(len(charge_curve))) == 1.0
                )
                ctx.solver.add_constraint(
                    sum(self._w_discharge[t, s] for s in range(len(discharge_curve))) == 1.0
                )
                # energy_stored = Σ_s (w_s × P_s × η_s) × dt  (DC power into cells)
                energy_stored = self._charge_dc_expr[t] * ctx.dt
                # energy_drawn = Σ_s (w_s × P_s / η_s) × dt  (DC power out of cells)
                energy_drawn = self._discharge_dc_expr[t] * ctx.dt
            else:
                # Stacked-segment model (original).
                # energy_stored[t] = Σ_i (seg.efficiency × charge_seg[t, i] × dt)
                # This is the net energy added to the cells after accounting for
                # charger losses. For a single segment with efficiency=0.95 and
                # 1 kW of charge power over a 0.25 h step: 0.95 × 1 × 0.25 = 0.2375 kWh.
                energy_stored = sum(
                    seg.efficiency * self.charge_seg[t, i] * ctx.dt
                    for i, seg in enumerate(self.config.charge_segments)
                )

                # energy_drawn[t] = Σ_i ((1 / seg.efficiency) × discharge_seg[t, i] × dt)
                # This is the energy that leaves the cells. For efficiency=0.95,
                # delivering 1 kW to the AC bus requires (1 / 0.95) ≈ 1.053 kW
                # to leave the cells — the rest is lost as heat in the inverter.
                energy_drawn = sum(
                    (1.0 / seg.efficiency) * self.discharge_seg[t, i] * ctx.dt
                    for i, seg in enumerate(self.config.discharge_segments)
                )

            # --- SOC update ---
            # The SOC at the start of step t=0 is inputs.soc_kwh (a constant
            # from the most recent MQTT reading). For t > 0, it is the solver
            # variable soc[t-1].
            soc_prev = inputs.soc_kwh if t == 0 else self.soc[t - 1]

            # soc[t] = soc_prev + energy_stored - energy_drawn
            # Expressed as an equality constraint: soc[t] - energy_stored + energy_drawn == soc_prev
            ctx.solver.add_constraint(
                self.soc[t] - energy_stored + energy_drawn == soc_prev
            )

            # --- Simultaneous charge/discharge guard (Big-M) ---
            # charge_ac[t] <= max_charge_kw * mode[t]
            # If mode[t] = 0 (discharging), this forces charge to 0.
            # If mode[t] = 1 (charging), the bound is max_charge_kw (non-binding
            # since charge variables are individually bounded by segment/curve limits).
            # max_charge_kw is the Big-M coefficient — it must be at least as large
            # as the largest possible charge power for the constraint to be tight.
            ctx.solver.add_constraint(
                self.charge_ac_kw(t) <= max_charge_kw * self.mode[t]
            )
            ctx.solver.add_constraint(
                self.discharge_ac_kw(t) <= max_discharge_kw * (1 - self.mode[t])
            )

            # Minimum operating power floors (min_charge_kw / min_discharge_kw):
            # some hardware cannot safely run below a power threshold. See
            # IMPLEMENTATION_DETAILS.md §8, subsection "Idle-state binary
            # (active[t])" for why mode[t] alone cannot express this and for
            # the four-state constraint shape implemented below.
            if t in self._active:
                ctx.solver.add_constraint(
                    self.charge_ac_kw(t) <= max_charge_kw * self._active[t]
                )
                ctx.solver.add_constraint(
                    self.discharge_ac_kw(t) <= max_discharge_kw * self._active[t]
                )
                # Each floor is applied only if it is configured. Both are set
                # in the common case, but a shared direction binary also brings
                # a battery here with just one of them (see add_variables), and
                # multiplying by a missing floor would fail.
                if self.config.min_charge_kw is not None:
                    ctx.solver.add_constraint(
                        self.charge_ac_kw(t)
                        >= self.config.min_charge_kw
                        * (self.mode[t] + self._active[t] - 1)
                    )
                if self.config.min_discharge_kw is not None:
                    ctx.solver.add_constraint(
                        self.discharge_ac_kw(t)
                        >= self.config.min_discharge_kw
                        * (self._active[t] - self.mode[t])
                    )
            else:
                # At most one floor is configured, so mode[t] alone is
                # sufficient (see the idle-state binary section referenced
                # above) and this path stays variable-free.
                if self.config.min_charge_kw is not None:
                    ctx.solver.add_constraint(
                        self.charge_ac_kw(t) >= self.config.min_charge_kw * self.mode[t]
                    )
                if self.config.min_discharge_kw is not None:
                    ctx.solver.add_constraint(
                        self.discharge_ac_kw(t)
                        >= self.config.min_discharge_kw * (1 - self.mode[t])
                    )

        # Soft lower SOC bound — only when optimal_lower_soc_kwh is configured.
        #
        # The variable soc_low[t] is defined in add_variables as:
        #   lb=0, ub=(optimal_lower_soc_kwh - min_soc_kwh)
        #
        # The constraint below forces:
        #   soc_low[t] >= optimal_lower_soc_kwh - soc[t]
        #
        # Combined with the non-negativity bound on soc_low[t], this models:
        #   soc_low[t] = max(0, optimal_lower_soc_kwh - soc[t])
        #
        # This is a soft bound, not a hard floor: the solver may still dispatch
        # the battery below optimal_lower_soc_kwh when the price spread justifies
        # the penalty cost. Removing this constraint would allow soc_low[t] to
        # remain at 0 regardless of actual SOC, eliminating the penalty entirely.
        if self._soc_low:
            for t in ctx.T:
                ctx.solver.add_constraint(
                    self._soc_low[t] >= self.config.optimal_lower_soc_kwh - within_range[t]
                )

        # Power derating near SOC extremes: linear charge/discharge power
        # reduction near full/empty, evaluated against start-of-step SOC. See
        # IMPLEMENTATION_DETAILS.md §8, subsection "Power derating near SOC
        # extremes" for the two-point derivation and why start-of-step SOC.

        charge_line = charge_ceiling_line(
            max_charge_kw,
            self.config.capacity_kwh,
            self.config.reduce_charge_above_soc_kwh,
            self.config.reduce_charge_min_kw,
        )
        if charge_line is not None:
            slope_c, rhs_c = charge_line
            for t in ctx.T:
                soc_prev = start_within_range if t == 0 else within_range[t - 1]
                ctx.solver.add_constraint(
                    self.charge_ac_kw(t) - slope_c * soc_prev <= rhs_c
                )

        # Mirror image of the charge derating above; slope_d is positive.
        discharge_line = discharge_ceiling_line(
            max_discharge_kw,
            self.config.min_soc_kwh,
            self.config.reduce_discharge_below_soc_kwh,
            self.config.reduce_discharge_min_kw,
        )
        if discharge_line is not None:
            slope_d, rhs_d = discharge_line
            for t in ctx.T:
                soc_prev = start_within_range if t == 0 else within_range[t - 1]
                ctx.solver.add_constraint(
                    self.discharge_ac_kw(t) - slope_d * soc_prev <= rhs_d
                )

        self._add_care_constraints(ctx, inputs, solve_time_utc)

    def _most_stored_kwh(self, dt: float) -> float:
        """Return the most energy that one step of charging adds to the cells, in kWh."""
        cfg = self.config
        if cfg.charge_efficiency_curve is not None:
            return dt * max(p.power_kw * p.efficiency for p in cfg.charge_efficiency_curve)
        return dt * sum(s.power_max_kw * s.efficiency for s in cfg.charge_segments or [])

    def _most_drawn_kwh(self, dt: float) -> float:
        """Return the most energy that one step of discharging takes from the cells, in kWh."""
        cfg = self.config
        if cfg.discharge_efficiency_curve is not None:
            return dt * max(p.power_kw / p.efficiency for p in cfg.discharge_efficiency_curve)
        return dt * sum(s.power_max_kw / s.efficiency for s in cfg.discharge_segments or [])

    def _add_care_constraints(
        self,
        ctx: ModelContext,
        inputs: BatteryInputs,
        solve_time_utc: datetime | None,
    ) -> None:
        """Apply the ratchet floor and work out what the policy is asking for.

        The policy is described in ``SocRatchetConfig`` and computed in
        ``core/battery_care.py``. This method adds only the floor
        (``soc[t] >= min(ratchet_floor_kwh, inputs.soc_kwh)`` for every step);
        the full-charge target is a separate constraint added later by
        ``enforce_care_target``, because the step it can safely be pinned to is
        not known until the builder has probed the model for one.

        See README.md's "Periodic full charge (`soc_ratchet`)" section for the
        user-facing policy behaviour, and IMPLEMENTATION_DETAILS.md §8,
        subsection "SOC ratchet floor clamp", for why the floor is clamped to
        the current SOC and the known limitation that follows from it.

        Args:
            ctx: The current solve context.
            inputs: Live battery state, providing the current SOC and the last
                measured full charge.
            solve_time_utc: Start of this solve cycle, or None to skip the
                policy entirely.
        """
        self.initial_soc_kwh = inputs.soc_kwh
        self._last_full_utc = inputs.last_full_utc
        self._care_since_utc = inputs.care_since_utc
        if not self.config.soc_ratchet.enabled or solve_time_utc is None:
            self.care = None
            return

        plan = care_plan(
            config=self.config.soc_ratchet,
            capacity_kwh=self.config.capacity_kwh,
            last_full_utc=inputs.last_full_utc,
            care_since_utc=inputs.care_since_utc,
            solve_time_utc=solve_time_utc,
            horizon=len(ctx.T),
            dt=ctx.dt,
        )
        self.care = plan

        floor = min(plan.floor_kwh, inputs.soc_kwh)
        if floor > self.config.min_soc_kwh:
            # Below this the variable bound already binds, so adding the
            # constraint would only enlarge the model.
            for t in ctx.T:
                ctx.solver.add_constraint(self.soc[t] >= floor)

    def enforce_care_target(
        self,
        ctx: ModelContext,
        step: int,
        target_kwh: float,
        boundaries: int = 1,
        hold_steps: int = 0,
    ) -> None:
        """Require the SOC to reach ``target_kwh`` at ``step`` and stay there.

        .. code-block::

            soc[t] >= target_kwh    for t in [step, step + boundaries)

        A hard constraint (like the EV departure target), because a partially
        completed balance charge is not a balance charge and a soft penalty
        would be invisible to ``minimize_consumption`` and would compete with
        ``balanced``'s weights.

        The caller — ``model_builder._probe_care_targets`` — is responsible
        for passing a ``step``, ``target_kwh`` and ``hold_steps`` the model can
        actually deliver, read off a witness trajectory the solver has already
        produced; this method does not re-check reachability. See
        IMPLEMENTATION_DETAILS.md §8, subsection "Full-charge target probe
        (two-phase witness solve)", for why reachability is only ever
        estimated by the solver, and README.md's "Periodic full charge
        (`soc_ratchet`)" section for the boundaries-vs-intervals distinction
        between ``boundaries`` and ``hold_steps``.

        Args:
            ctx: The current solve context.
            step: First horizon step the target applies to.
            target_kwh: SOC required across the run, in kWh. 0 requires
                nothing: it is recorded, but adds no constraint.
            boundaries: Consecutive ``soc[t]`` to constrain, from ``step``.
                At least one is always pinned. Clipped to the horizon.
            hold_steps: Whole intervals at the top this represents, recorded
                in ``care_target`` for the status topic. 0 is a touch.
        """
        run = range(step, min(step + max(1, boundaries), len(ctx.T)))
        if target_kwh > 0.0:
            # soc[t] is never below 0, so a target of 0 needs no constraint.
            for t in run:
                ctx.solver.add_constraint(self.soc[t] >= target_kwh)
        # If the horizon clipped the run, the intervals shrink by the same
        # number of boundaries lost.
        lost = max(1, boundaries) - len(run)
        self.care_target = (step, target_kwh, max(0, hold_steps - lost))

    def set_external_mode(self, mode_vars: dict[int, Any]) -> None:
        """Replace per-step mode variables with externally-supplied shared ones.

        Called by ``build_and_solve`` when two or more batteries are present,
        to prevent an anti-roundtrip loss by forcing all batteries to share one
        charge/discharge direction binary. See IMPLEMENTATION_DETAILS.md §8,
        subsection "Anti-roundtrip direction binary".

        Must be called before ``add_variables``, which skips creating a
        per-device binary for any step already present in ``self.mode``.

        Args:
            mode_vars: Dict mapping step index ``t`` to the shared binary
                solver variable for that step.
        """
        self.mode = dict(mode_vars)
        self._mode_is_shared = True

    def net_power(self, t: int) -> Any:
        """Return the net power expression at time step ``t``.

        Net power is defined as total discharge minus total charge, both
        measured at the AC bus. A positive value means the battery is producing
        power (discharging into the home); a negative value means it is
        consuming power (charging). This sign convention matches the system
        power balance constraint in ``build_and_solve()``.

        Args:
            t: Time step index within ``ctx.T``.

        Returns:
            A linear expression representing net power in kW.
        """
        return self.discharge_ac_kw(t) - self.charge_ac_kw(t)

    def charge_ac_kw(self, t: int) -> Any:
        """Return the AC charge power expression at step ``t``, in kW.

        In the SOS2 model, this is the precomputed convex-combination expression
        ``Σ_s (w_charge[t, s] × P_c[s])``. In the stacked-segment model, it is
        the sum of all charge-segment variables.

        Args:
            t: Time step index.

        Returns:
            A solver expression (or 0 if no power is possible).
        """
        if self._use_sos2:
            return self._charge_ac_expr[t]
        return sum(
            self.charge_seg[t, i]
            for i in range(len(self.config.charge_segments))
        )

    def discharge_ac_kw(self, t: int) -> Any:
        """Return the AC discharge power expression at step ``t``, in kW.

        Args:
            t: Time step index.

        Returns:
            A solver expression (or 0 if no power is possible).
        """
        if self._use_sos2:
            return self._discharge_ac_expr[t]
        return sum(
            self.discharge_seg[t, i]
            for i in range(len(self.config.discharge_segments))
        )

    def _max_charge_kw(self) -> float:
        """Return the maximum charge power in kW from the configured model.

        In the SOS2 model, this is the last breakpoint's power_kw (the maximum
        AC power on the curve). In the stacked-segment model, it is the sum of
        all segment upper bounds.
        """
        if self._use_sos2:
            return self.config.charge_efficiency_curve[-1].power_kw
        return sum(s.power_max_kw for s in self.config.charge_segments)

    def _max_discharge_kw(self) -> float:
        """Return the maximum discharge power in kW from the configured model."""
        if self._use_sos2:
            return self.config.discharge_efficiency_curve[-1].power_kw
        return sum(s.power_max_kw for s in self.config.discharge_segments)

    def terminal_soc_var(self, ctx: ModelContext) -> Any | None:
        """Return the solver variable for the battery's state of charge at the last step.

        This variable is used by the objective builder to attach a terminal
        value to stored energy. Without a terminal value, the solver treats
        kWh remaining at the end of the horizon as worthless and will drain
        the battery whenever there is any positive export price.

        The terminal value attached to this variable in the objective is the
        average import price over the horizon — the best estimate of the
        import that the energy will save after the horizon — times the
        discharge efficiency, and divided by the step duration so that it is
        commensurate with the per-step power terms.
        ``ObjectiveBuilder._terminal_soc_terms`` explains the division.

        Args:
            ctx: The current solve context. Used to identify the last step.

        Returns:
            The solver variable ``soc[T-1]``, or ``None`` if ``add_variables``
            has not been called yet.
        """
        return self.soc.get(ctx.T[-1])

    def objective_terms(self, t: int) -> Any:
        """Return cost contributions to the objective at step ``t``.

        Two optional cost terms are accumulated:

        1. **Wear cost** — a per-kWh throughput charge that discourages
           unnecessary cycling. Enabled when ``wear_cost_eur_per_kwh > 0``.

           .. code-block::

               wear_term(t) = wear_cost × (total_charge[t] + total_discharge[t]) × dt

        2. **SOC low penalty** — a cost applied when the battery SOC drops below
           ``optimal_lower_soc_kwh``. The magnitude is proportional to the
           deficit. Enabled when ``soc_low_penalty_eur_per_kwh_h > 0`` and
           ``optimal_lower_soc_kwh > min_soc_kwh``.

           .. code-block::

               soc_penalty(t) = soc_low_penalty_eur_per_kwh_h × soc_low[t] × dt

        Both terms are zero by default. The periodic full-charge policy
        contributes nothing here: it is a constraint, not a cost. See
        ``_add_care_constraints``.

        Args:
            t: Time step index within ``ctx.T``.

        Returns:
            A linear expression in EUR representing the total cost penalty at
            step ``t``, or ``0`` if all penalty rates are zero.
        """
        terms: Any = 0

        if self.config.wear_cost_eur_per_kwh > 0.0:
            # Use the AC power expressions which are model-agnostic (work for
            # both stacked-segment and SOS2 modes).
            terms = (
                self.config.wear_cost_eur_per_kwh
                * (self.charge_ac_kw(t) + self.discharge_ac_kw(t))
                * self._dt
            )

        if self.config.soc_low_penalty_eur_per_kwh_h > 0.0 and t in self._soc_low:
            # soc_low[t] is the kWh deficit below optimal_lower_soc_kwh at step t.
            # Multiplying by dt (hours) converts the rate from EUR/kWh-hour to EUR/step.
            # Adding to terms means the solver treats staying below the preferred
            # lower bound as costly — it will charge sooner or more aggressively
            # to avoid a large deficit, but will still discharge when the arbitrage
            # revenue exceeds this penalty.
            penalty = self.config.soc_low_penalty_eur_per_kwh_h * self._soc_low[t] * self._dt
            terms = terms + penalty

        return terms

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return the energy in the cells."""
        final_kwh = self.terminal_soc_var(ctx)
        if final_kwh is None:
            return None
        return StoredEnergy(
            final_kwh,
            self.initial_soc_kwh,
            average_discharge_efficiency(
                self.config.discharge_segments, self.config.discharge_efficiency_curve
            ),
        )

    def baseline_power_kw(self, ctx: ModelContext) -> list[float]:
        """Return zero power: without optimisation the battery stays idle."""
        return [0.0] * len(ctx.T)

    def idle_power_kw(self, bundle: SolveBundle) -> list[float] | None:
        """Return zero power: the battery keeps its charge."""
        return [0.0] * len(bundle.horizon_prices)

    def must_act(self, bundle: SolveBundle) -> bool:
        """Return whether the battery is outside its range and must return to it."""
        soc_kwh = bundle.battery_inputs[self.name].soc_kwh
        return is_outside_range(soc_kwh, self.config.min_soc_kwh, self.config.capacity_kwh)

    @property
    def can_enforce(self) -> bool:
        """Whether the inverter has a zero-exchange mode."""
        return self.config.capabilities.zero_exchange

    @property
    def enforcer_wear_eur_per_kwh(self) -> float:
        """The wear cost of the battery."""
        return self.config.wear_cost_eur_per_kwh

    def enforcer_headroom_kw(
        self, result: SolveResult, bundle: SolveBundle, margin_kw: float
    ) -> list[float | None]:
        """Return how much more power the battery can absorb, where it can regulate both ways.

        A battery that cannot move ``margin_kw`` in both directions is ruled
        out, and so is the hold of a periodic full charge. With a margin of 0, a
        full or empty battery is still ruled out. See IMPLEMENTATION_DETAILS.md
        §9, subsections "Battery eligibility" and "Protected holds".
        """
        inputs = bundle.battery_inputs.get(self.name)
        measured_kwh = inputs.soc_kwh if inputs is not None else None
        care = result.battery_care.get(self.name)
        floor_kwh = self._enforcer_floor_kwh(care, measured_kwh)
        trajectory = soc_trajectory(
            self.name, measured_kwh, self.config.capacity_kwh, result.schedule, fill_from_power=True
        )
        headroom: list[float | None] = []
        for step, (start_kwh, end_kwh) in zip(result.schedule, trajectory, strict=True):
            sp = step.devices.get(self.name)
            if sp is None or _in_care_hold(step.t, care):
                headroom.append(None)
                continue
            # Without a measured charge, the published charge at the end of the
            # step is the best reference. With neither, only the power counts.
            soc_kwh = start_kwh if start_kwh is not None else end_kwh
            if soc_kwh is None:
                headroom.append(headroom_kw(self._max_charge_kw(), sp.kw))
                continue
            absorb, supply = self._two_way_headroom(sp.kw, soc_kwh, end_kwh, floor_kwh, margin_kw)
            weakest = min(absorb, supply)
            stuck = weakest < margin_kw - ROUNDING_TOLERANCE or weakest <= ROUNDING_TOLERANCE
            headroom.append(None if stuck else absorb)
        return headroom

    def _enforcer_floor_kwh(
        self, care: BatteryCareStatus | None, measured_kwh: float | None
    ) -> float:
        """Return the lowest SoC in kWh the plan lets the battery reach.

        That is ``min_soc_kwh``, raised by the battery-care ratchet floor. The
        solver applies the floor as ``soc >= min(floor_kwh, measured SoC)`` (see
        ``_add_care_constraints``), so a battery that starts below the floor is
        held where it is. A closed-loop controller would discharge below this
        level to cover house load and undo the floor.

        Args:
            care: The published state of the full-charge policy, or None.
            measured_kwh: Measured SoC, or None.
        """
        if care is None or care.floor_kwh <= 0.0 or measured_kwh is None:
            return self.config.min_soc_kwh
        return max(self.config.min_soc_kwh, min(care.floor_kwh, measured_kwh))

    def _two_way_headroom(
        self,
        kw: float,
        start_kwh: float,
        end_kwh: float | None,
        floor_kwh: float,
        margin_kw: float,
    ) -> tuple[float, float]:
        """Return the battery's absorb and supply headroom in kW for one step.

        The forecast error an enforcer corrects has no known sign, so both
        directions matter:

        - absorb = charge limit (zero when near full) - planned charge + planned discharge
        - supply = discharge limit (zero when near empty) - planned discharge + planned charge

        A battery at the top that is idle or charging therefore has no absorb
        headroom: the plan holds it there. One that is discharging can still
        absorb by discharging less.

        Args:
            kw: Planned power in kW (positive is discharge). Power within
                ``_IDLE_KW`` of zero, give or take rounding, is solver noise and
                counts as zero, so it cannot lend a full or empty battery headroom.
            start_kwh: Start-of-step SoC in kWh.
            end_kwh: End-of-step SoC in kWh, or None if unknown.
            floor_kwh: Effective lower SoC bound, from ``_enforcer_floor_kwh``.
            margin_kw: ``control.headroom_margin_kw``.

        Returns:
            ``(absorb_kw, supply_kw)``. Either may be zero.
        """
        cfg = self.config
        if abs(kw) <= _IDLE_KW + ROUNDING_TOLERANCE:
            kw = 0.0
        max_charge_kw, max_discharge_kw = self._max_charge_kw(), self._max_discharge_kw()
        charge_line = charge_ceiling_line(
            max_charge_kw, cfg.capacity_kwh, cfg.reduce_charge_above_soc_kwh, cfg.reduce_charge_min_kw
        )
        discharge_line = discharge_ceiling_line(
            max_discharge_kw, cfg.min_soc_kwh, cfg.reduce_discharge_below_soc_kwh, cfg.reduce_discharge_min_kw
        )
        near_full, near_empty = near_bounds(
            start_kwh, end_kwh, floor_kwh, cfg.capacity_kwh, bound_tolerance_kwh(cfg.capacity_kwh, margin_kw)
        )
        charge_limit_kw = 0.0 if near_full else ceiling_kw(
            charge_line, max_charge_kw, cfg.reduce_charge_min_kw or 0.0, start_kwh
        )
        discharge_limit_kw = 0.0 if near_empty else ceiling_kw(
            discharge_line, max_discharge_kw, cfg.reduce_discharge_min_kw or 0.0, start_kwh
        )
        return headroom_kw(charge_limit_kw, kw), headroom_kw(discharge_limit_kw, -kw)

    def enforcer_efficiency(self, power_kw: float) -> float:
        """Return the charge efficiency at this power, from the segments or the curve."""
        curve = self.config.charge_efficiency_curve
        if curve is None:
            return segment_efficiency(self.config.charge_segments or [], power_kw)
        if power_kw <= curve[0].power_kw:
            return curve[0].efficiency
        for low, high in pairwise(curve):
            if power_kw <= high.power_kw:
                share = (power_kw - low.power_kw) / (high.power_kw - low.power_kw)
                return low.efficiency + share * (high.efficiency - low.efficiency)
        return curve[-1].efficiency

    @classmethod
    def check_inputs(cls, bundle: SolveBundle, names: Collection[str]) -> None:
        """Require an entry in ``bundle.battery_inputs`` for each device."""
        require_inputs(bundle, "battery_inputs", "Battery", names)

    def add_constraints_from(self, ctx: ModelContext, bundle: SolveBundle) -> None:
        """Add the constraints with the inputs of this device in the bundle."""
        self.add_constraints(
            ctx, bundle.battery_inputs[self.name], solve_time_utc=bundle.solve_time_utc
        )

    def read_setpoint(self, ctx: ModelContext, t: int, power_kw: float) -> DeviceSetpoint:
        """Return the solved setpoint for step ``t``."""
        return DeviceSetpoint(
            kw=power_kw, type=self.setpoint_type, soc_kwh=ctx.solver.var_value(self.soc[t])
        )

    def care_status(self) -> BatteryCareStatus | None:
        """Return where the full-charge policy stands, or None if it is disabled.

        The publisher puts this on a retained topic, from which the timestamps
        are read back after a restart. So they are passed on here unchanged.
        ``care_since_utc`` matters for a battery that was never seen full: its
        first interval counts from that moment, and losing it at each restart
        would postpone the first full charge forever.
        """
        if self.care is None:
            return None
        step, target_kwh, held_steps = self.care_target or (None, None, None)
        return BatteryCareStatus(
            last_full_utc=self._last_full_utc,
            care_since_utc=self._care_since_utc,
            floor_kwh=self.care.floor_kwh,
            hours_since_full=self.care.hours_since_full,
            full_target_kwh=self.care.full_target_kwh,
            deadline_step=self.care.deadline_step,
            enforced_target_kwh=target_kwh,
            enforced_step=step,
            hold_steps=self.care.hold_steps,
            enforced_hold_steps=held_steps,
        )


def _in_care_hold(t: int, care: BatteryCareStatus | None) -> bool:
    """Return True if horizon step ``t`` lies inside the battery-care hold.

    The hold covers ``enforced_step`` through ``enforced_step +
    enforced_hold_steps`` inclusive, by horizon step index ``t``. It applies
    only when a target above 0 was enforced; 0 requires nothing. Closed-loop regulation drops the
    planned target, so the hold would be drained by the house load.

    Args:
        t: Horizon step index of the schedule step.
        care: Battery-care status of the battery, or None.

    Returns:
        True if the step is part of the enforced hold.
    """
    if care is None or care.enforced_step is None:
        return False
    if care.enforced_target_kwh is None or care.enforced_target_kwh <= 0.0:
        return False
    last = care.enforced_step + (care.enforced_hold_steps or 0)
    return care.enforced_step <= t <= last
