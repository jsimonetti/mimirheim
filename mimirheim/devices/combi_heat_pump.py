"""CombiHeatPumpDevice — models a combined DHW and space heating heat pump in the MILP.

This module implements the Device Protocol for a combined heat pump that can operate
in two mutually exclusive modes:

**DHW mode**: The compressor heats the domestic hot water storage tank. The tank
temperature model is identical to ``ThermalBoilerDevice``: temperature
dynamics, hard upper and lower bounds, and a terminal value crediting stored energy.

**Space heating (SH) mode**: The compressor delivers heat to the space heating circuit
(underfloor heating, radiators). By default the demand model is identical to
``SpaceHeatingDevice`` in on/off mode: a total-heat lower-bound constraint
derived from the externally computed degree-days demand. When that demand is zero, SH
mode is off at every step, also when prices are negative; DHW mode stays available.

When ``config.building_thermal`` is set, the SH mode uses the **building thermal
model (BTM)** instead of the degree-days demand: the solver tracks indoor temperature
as a per-step state variable and maintains a comfort band [comfort_min_c, comfort_max_c].
DHW mode is unaffected by the BTM setting.

**Mutual exclusion**: The HP has one refrigerant circuit. It cannot operate in both
modes simultaneously. A Big-M style constraint limits ``dhw_mode[t] + sh_mode[t] <= 1``
at every step.

**Minimum run length**: Applied to the shared ``hp_on[t]`` binary, which equals the
sum of the two mode binaries. Once the compressor starts (in any mode), it must run
for at least ``min_run_steps`` consecutive steps, until the end of the horizon, or
until the tank is full and the house has no use for heat either. Mode switches within
a running block are allowed; only the overall on/off transition is constrained.

The module does not import from ``mimirheim.io``. All runtime inputs are passed as a
``CombiHeatPumpInputs`` argument to ``add_constraints``. Solver interactions go
through ``ModelContext.solver``.
"""

import math
from collections.abc import Callable, Collection, Sequence
from typing import Any, ClassVar

from mimirheim.config.schema import BuildingThermalConfig, CombiHeatPumpConfig
from mimirheim.core.building_thermal import (
    add_building_thermal_constraints,
    allow_room_recovery,
    room_store,
    share_lost_per_step,
)
from mimirheim.core.bundle import (
    CombiHeatPumpInputs,
    DeviceSetpoint,
    DeviceType,
    HeatPumpMode,
    SolveBundle,
)
from mimirheim.core.context import ModelContext
from mimirheim.core.recovery import reachable_demand
from mimirheim.core.start_plan import StartPlan, demand_store, simple_plan
from mimirheim.devices.baseline import from_first_step
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy
from mimirheim.devices.inputs import require_inputs
from mimirheim.devices.minimum_run import StopCondition, add_min_run
from mimirheim.devices.thermal_boiler import (
    TEMP_SLACK_K,
    add_tank_limits,
    allow_tank_recovery,
    reachable_tank_range,
    tank_full_condition,
    tank_kwh_per_k,
    tank_rise_k,
    tank_store,
)


class CombiHeatPumpDevice:
    """Models a combined DHW and space heating heat pump as a MILP sub-problem.

    Each instance corresponds to one entry in ``config.combi_heat_pumps``. The model
    builder creates one ``CombiHeatPumpDevice`` per named device in the config, calls
    ``add_variables`` once, then calls ``add_constraints`` with the live state from
    the current ``SolveBundle``.

    Variables after ``add_variables``:

        _T_tank[t]    — DHW water temperature at the end of step t, in °C.
        _dhw_mode[t]  — Binary; 1 = HP heating DHW tank at step t.
        _sh_mode[t]   — Binary; 1 = HP delivering space heating at step t.
        _hp_on[t]     — Binary; 1 = HP running in any mode at step t.
                        Equals dhw_mode[t] + sh_mode[t] by constraint.

    Attributes:
        name: Device name matching the key in ``config.combi_heat_pumps``.
        config: Static combined heat pump configuration.
    """

    setpoint_type: ClassVar[DeviceType] = "combi_heat_pump"
    baseline_total: ClassVar[HouseholdTotal | None] = None
    is_load: ClassVar[bool] = True
    takes_what_is_left: ClassVar[bool] = False

    def __init__(self, name: str, config: CombiHeatPumpConfig) -> None:
        """Initialise the CombiHeatPumpDevice.

        Args:
            name: Device name, matching the key in ``MimirheimConfig.combi_heat_pumps``.
            config: Validated static configuration for this combined heat pump.
        """
        self.name = name
        self.config = config

        # Solver variables — populated by add_variables.
        self._T_tank: dict[int, Any] = {}
        self._dhw_mode: dict[int, Any] = {}
        self._sh_mode: dict[int, Any] = {}
        self._hp_on: dict[int, Any] = {}
        # _T_indoor[t] = indoor temperature variable at the end of step t, in °C.
        # Only populated when config.building_thermal is set.
        self._T_indoor: dict[int, Any] = {}

        self._dt: float = 0.25  # overwritten in add_variables from ctx.dt

    def add_variables(self, ctx: ModelContext) -> None:
        """Declare all MILP variables for this combined heat pump.

        For each time step t in ctx.T:

        - ``_T_tank[t]``: Continuous variable representing the DHW water
          temperature at the end of step t in °C. Bounds are
          ``[min_temp_c − 5, setpoint_c + 5]`` — a small slack outside the hard
          temperature bounds prevents LP infeasibility from numerical noise. The
          hard bounds are added as explicit constraints in ``add_constraints``.

        - ``_dhw_mode[t]``: Binary. 1 = HP is heating the DHW tank at step t.

        - ``_sh_mode[t]``: Binary. 1 = HP is delivering space heating at step t.

        - ``_hp_on[t]``: Binary. 1 = HP is running in any mode at step t.
          Constrained to equal ``dhw_mode[t] + sh_mode[t]`` in ``add_constraints``.
          Kept as a separate variable (rather than a derived expression) so the
          minimum run constraint can reference it directly.

        Args:
            ctx: The current solve context. Variables are registered on
                ``ctx.solver``.
        """
        self._dt = ctx.dt
        cfg = self.config

        for t in ctx.T:
            # _T_tank[t]: water temperature at the end of step t, in C. The 5 K
            # beyond the limits avoids infeasibility from rounding; add_constraints
            # adds the limits themselves.
            self._T_tank[t] = ctx.solver.add_var(
                lb=cfg.min_temp_c - 5.0,
                ub=cfg.setpoint_c + 5.0,
            )
            # _dhw_mode[t]: 1 when the heat pump heats the tank in step t, else 0.
            # A whole number, because the compressor serves one circuit at a time.
            self._dhw_mode[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)
            # _sh_mode[t]: 1 when it heats the house in step t, else 0. Its power
            # is fixed, so a share of a step at lower power is not possible.
            self._sh_mode[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)
            # _hp_on[t]: 1 when the compressor runs in step t, for either purpose.
            # Power, wear and the minimum run depend on this and not on the mode.
            self._hp_on[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

        if cfg.building_thermal is not None:
            # _T_indoor[t]: indoor temperature at the end of step t, in C. Its
            # bounds are the comfort band. _add_btm_sh_constraints links it to
            # _sh_mode, without which the solver could choose any temperature.
            btm = cfg.building_thermal
            for t in ctx.T:
                self._T_indoor[t] = ctx.solver.add_var(
                    lb=btm.comfort_min_c,
                    ub=btm.comfort_max_c,
                )

    def add_constraints(
        self, ctx: ModelContext, inputs: CombiHeatPumpInputs
    ) -> None:
        """Add all MILP constraints for this combined heat pump.

        Adds, per step: mutual exclusion (``dhw_mode[t] + sh_mode[t] <= 1`` —
        one refrigerant circuit cannot serve both at once), the on-indicator
        linkage (``hp_on[t] == dhw_mode[t] + sh_mode[t]``, which stays binary
        because mutual exclusion caps the sum at 1), DHW tank dynamics
        (identical model to ``ThermalBoilerDevice`` — see ADR 0007, "The tank"
        — driven by ``dhw_mode[t]`` only, since the tank still cools at the
        standard rate during SH-mode steps), and DHW hard bounds. Adds the SH
        total heat constraint (degree-days, only when ``heat_needed_kwh > 0``
        and no BTM is configured) or delegates to ``_add_btm_sh_constraints``.
        Adds the minimum run length constraint via
        ``_add_min_run_constraints``, applied to ``hp_on[t]``.

        Args:
            ctx: The current solve context.
            inputs: Live state for this device. ``current_temp_c`` initialises
                the DHW tank; ``heat_needed_kwh`` sets the SH demand lower bound,
                and zero rules out SH mode unless a BTM is configured.
        """
        cfg = self.config

        # Pre-compute thermal parameters (pure Python floats — not solver variables).
        cool_per_step = cfg.cooling_rate_k_per_hour * ctx.dt
        # Temperature rise per step in DHW mode.
        dhw_heat_rise = tank_rise_k(cfg, cfg.cop_dhw, ctx.dt)

        # A tank measured outside its limits returns to them first. The real
        # temperature is then no longer the variable that the limits hold.
        reachable = reachable_tank_range(ctx, cfg, cfg.cop_dhw, inputs.current_temp_c)
        within_limits = self._T_tank
        self._T_tank = allow_tank_recovery(
            ctx,
            cfg,
            device=self.name,
            cop=cfg.cop_dhw,
            tank_temp=within_limits,
            current_temp_c=inputs.current_temp_c,
            reachable=reachable,
        )
        for t in ctx.T:
            # Water or house, not both: there is one refrigerant circuit. The
            # next constraint implies this, because _hp_on is at most 1; this one
            # states the rule on its own.
            ctx.solver.add_constraint(
                self._dhw_mode[t] + self._sh_mode[t] <= 1
            )
            # The compressor runs exactly when one of the two modes is active.
            # Without this, heating would cost no electricity.
            ctx.solver.add_constraint(
                self._hp_on[t] == self._dhw_mode[t] + self._sh_mode[t]
            )

            # Tank temperature in C: what it was, minus the loss through the
            # insulation, plus the rise from heating it for one whole step. The
            # tank also cools while the house is heated.
            prior_temp: Any = inputs.current_temp_c if t == 0 else self._T_tank[t - 1]
            ctx.solver.add_constraint(
                self._T_tank[t]
                == prior_temp - cool_per_step + dhw_heat_rise * self._dhw_mode[t]
            )
            add_tank_limits(ctx, cfg, within_limits[t], self._T_tank[t], reachable[t])

        if ctx.limits_may_give:
            for t in ctx.T:
                # Hot water comes first: no heat for the house in a step that leaves
                # the water, in C, below min_temp_c while a step of heat would fit.
                # Without this row a cold house could take the heat that keeps the
                # tank warm, because both count in the same total. ``coldest`` is
                # the temperature without any heat, so without heat for the house
                # the row asks nothing. See ADR 0013, "A tank that cannot stay warm".
                coldest = inputs.current_temp_c - cool_per_step * (t + 1)
                enough = min(reachable[t])
                ctx.solver.add_constraint(
                    self._T_tank[t]
                    >= coldest - TEMP_SLACK_K + (enough - coldest) * self._sh_mode[t]
                )

        # BTM path replaces the degree-days lower bound with indoor
        # temperature dynamics and comfort constraints; heat_needed_kwh is
        # intentionally ignored, the comfort envelope drives SH scheduling.
        if cfg.building_thermal is not None:
            self._add_btm_sh_constraints(ctx, inputs, cfg.building_thermal)
        elif inputs.heat_needed_kwh > 0.0:
            sh_thermal_per_step = cfg.elec_power_kw * cfg.cop_sh * ctx.dt
            required = reachable_demand(
                ctx,
                device=self.name,
                needed_kwh=inputs.heat_needed_kwh,
                most_kwh=sum(self._steps_free_for_house(ctx, inputs)) * sh_thermal_per_step,
            )
            # Heat to the house over the whole horizon, in kWh, covers the demand.
            # Without this the cheapest plan never heats. More is allowed, because
            # whole steps rarely add up to the exact demand.
            ctx.solver.add_constraint(
                sum(sh_thermal_per_step * self._sh_mode[t] for t in ctx.T) >= required
            )
        else:
            # No heat needed: the HP does not heat the house in any step, but may
            # still heat water. Cost alone would not do that, because at a
            # negative price running earns money.
            for t in ctx.T:
                ctx.solver.add_constraint(self._sh_mode[t] == 0)

        self._add_min_run_constraints(ctx, inputs, reachable)

    def _steps_free_for_house(self, ctx: ModelContext, inputs: CombiHeatPumpInputs) -> list[bool]:
        """Return the steps that can heat the house when water is heated as late as allowed.

        Hot water comes first. A step is needed for it when the tank would
        otherwise end that step, or a later one, below ``min_temp_c``. No schedule
        that keeps the tank warm leaves the house more heat by the end of any step.

        When nothing can keep the tank warm, or with ``ctx.limits_may_give``, the
        tank may be too cold, so only the step itself counts. With
        ``ctx.limits_may_give`` a step is also free when its heat does not fit in the
        tank below ``setpoint_c``.

        Args:
            ctx: The current solve context.
            inputs: Live state for this device, with the tank temperature.

        Returns:
            For each step, whether it is free.
        """
        if not ctx.limits_may_give:
            free, stays_in_range = self._wait_with_water(ctx, inputs, looks_ahead=True)
            if stays_in_range:
                return free
        free, _ = self._wait_with_water(ctx, inputs, looks_ahead=False)
        return free

    def _wait_with_water(
        self, ctx: ModelContext, inputs: CombiHeatPumpInputs, *, looks_ahead: bool
    ) -> tuple[list[bool], bool]:
        """Heat the tank as late as allowed, and return the steps that are left.

        Args:
            ctx: The current solve context.
            inputs: Live state for this device, with the tank temperature.
            looks_ahead: Whether to heat in time for the steps that follow. That
                makes a difference only for a tank that cools faster than it is heated.

        Returns:
            For each step whether it is free, and whether the tank stays in its range.
        """
        cfg = self.config
        rise = tank_rise_k(cfg, cfg.cop_dhw, ctx.dt)
        cool = cfg.cooling_rate_k_per_hour * ctx.dt
        # What the tank loses in a step, in K, even when it is heated. It must be that
        # much warmer for each step that follows.
        lost = max(0.0, cool - rise) if looks_ahead else 0.0
        temp = inputs.current_temp_c
        free = []
        stays_in_range = True
        for t in ctx.T:
            temp -= cool
            # The small margin absorbs rounding, as in 49.999999 C.
            lowest = cfg.min_temp_c + lost * (len(ctx.T) - 1 - t) - TEMP_SLACK_K
            warm = temp >= lowest
            fits = temp + rise <= cfg.setpoint_c + TEMP_SLACK_K
            free.append(warm or (ctx.limits_may_give and not fits))
            if not free[-1]:
                temp += rise
                stays_in_range = stays_in_range and fits and temp >= lowest
        return free, stays_in_range

    def _add_btm_sh_constraints(
        self, ctx: ModelContext, inputs: CombiHeatPumpInputs, btm: BuildingThermalConfig
    ) -> None:
        """Add building thermal model dynamics for the SH mode.

        Tracks indoor temperature as a per-step state variable driven by the
        SH mode binary sh_mode[t]. DHW mode steps (sh_mode[t]=0) deliver no
        heat to the building; the building cools naturally during those steps.

        The dynamics themselves are shared with ``SpaceHeatingDevice`` and live
        in ``core.building_thermal``; see that module for the equation and its
        coefficients. This method supplies the part that differs, the thermal
        power expression:

            ``P_heat_sh[t] = elec_power_kw * cop_sh * sh_mode[t]``

        When ``sh_mode[t] = 0`` (the HP is off or in DHW mode) that is zero and
        the building cools toward outdoor temperature at the natural rate.

        Comfort bounds [comfort_min_c, comfort_max_c] are enforced by the
        variable bounds declared in add_variables. A room measured outside them
        returns first, see ``allow_room_recovery``.

        Args:
            ctx: The current solve context.
            inputs: Live state. Must contain current_indoor_temp_c and
                outdoor_temp_forecast_c at least as long as the horizon.
            btm: The configuration of the building model.

        Raises:
            ValueError: If outdoor_temp_forecast_c is shorter than the horizon,
                or if current_indoor_temp_c is None.
        """
        cfg = self.config

        def heat_power_kw(t: int) -> Any:
            """Thermal power delivered to the building at step t, in kW.

            Linear in sh_mode[t]. On a DHW step sh_mode[t] is 0 and the
            building receives nothing, so it cools toward outdoor temperature
            at the natural rate that alpha sets.
            """
            return (cfg.elec_power_kw * cfg.cop_sh) * self._sh_mode[t]

        self._T_indoor = allow_room_recovery(
            ctx,
            device_name=self.name,
            btm=btm,
            indoor_temp=self._T_indoor,
            current_indoor_temp_c=inputs.current_indoor_temp_c,
            outdoor_temp_forecast_c=inputs.outdoor_temp_forecast_c,
            most_heat_kw=[
                cfg.elec_power_kw * cfg.cop_sh * free
                for free in self._steps_free_for_house(ctx, inputs)
            ],
            cop=cfg.cop_sh,
            heats=lambda t: self._sh_mode[t],
        )
        add_building_thermal_constraints(
            ctx,
            device_name=self.name,
            btm=btm,
            indoor_temp=self._T_indoor,
            current_indoor_temp_c=inputs.current_indoor_temp_c,
            outdoor_temp_forecast_c=inputs.outdoor_temp_forecast_c,
            heat_power_kw=heat_power_kw,
        )

    def _add_min_run_constraints(
        self,
        ctx: ModelContext,
        inputs: CombiHeatPumpInputs,
        reachable: list[tuple[float, float]],
    ) -> None:
        """Add minimum consecutive run length constraints based on hp_on[t].

        Prevents the compressor from being cycled on for fewer than
        ``min_run_steps`` consecutive steps. A mode switch (DHW→SH or SH→DHW)
        within a running block counts as continuous operation. A run may end
        early when nothing can take more heat: the tank is full, and the house
        has no use for heat either. The end of the horizon may cut a run short
        too. See ADR 0007, "The minimum run".

        Args:
            ctx: The current solve context.
            inputs: Live state for this device.
            reachable: Lowest and highest allowed tank temperature after each step.
        """
        cfg = self.config
        if cfg.min_run_steps <= 1:
            return
        tank = tank_full_condition(ctx, cfg, self._T_tank, reachable, inputs.current_temp_c)
        conditions = [tank]
        if cfg.building_thermal is not None:
            conditions.append(self._room_warm_condition(ctx, inputs))
        elif inputs.heat_needed_kwh > 0.0:
            conditions.append(self._demand_met_condition(ctx, inputs.heat_needed_kwh))
        add_min_run(ctx, self._hp_on, cfg.min_run_steps, conditions)

    def _room_warm_condition(
        self, ctx: ModelContext, inputs: CombiHeatPumpInputs
    ) -> Callable[[int], StopCondition]:
        """Say when the room is warm: one more step of heat would pass ``comfort_max_c``.

        Args:
            ctx: The current solve context.
            inputs: Live state, with an outdoor temperature for every step.

        Returns:
            A function that gives the condition for a step after step 0.
        """
        cfg = self.config
        btm = cfg.building_thermal
        outdoor = inputs.outdoor_temp_forecast_c
        indoor = inputs.current_indoor_temp_c
        # _add_btm_sh_constraints has already raised if an input is missing.
        assert btm is not None and outdoor is not None and indoor is not None
        # The building dynamics of core.building_thermal for one step: kept is
        # the share of the indoor temperature that remains, the outdoor
        # temperature supplies the rest, and gain is the rise in K by the HP.
        lost = share_lost_per_step(btm, ctx.dt)
        kept = 1.0 - lost
        gain = ctx.dt * cfg.elec_power_kw * cfg.cop_sh / btm.thermal_capacity_kwh_per_k

        # coldest[t]: the lowest temperature after step t that is possible. For a
        # room that starts below its comfort band, or that may leave it, that is the
        # one without heat.
        coldest = [btm.comfort_min_c for _ in ctx.T]
        if indoor < btm.comfort_min_c or ctx.limits_may_give:
            for t in ctx.T:
                indoor = kept * indoor + lost * outdoor[t]
                coldest[t] = min(indoor, btm.comfort_min_c)

        def condition(t: int) -> StopCondition:
            when_warm = btm.comfort_max_c - gain - lost * outdoor[t]
            return kept * self._T_indoor[t - 1], kept * coldest[t - 1], when_warm

        return condition

    def _demand_met_condition(
        self, ctx: ModelContext, heat_needed_kwh: float
    ) -> Callable[[int], StopCondition]:
        """Say when the house has had all of ``heat_needed_kwh`` in earlier steps.

        Args:
            ctx: The current solve context.
            heat_needed_kwh: Heat that the house needs within the horizon.

        Returns:
            A function that gives the condition for a step after step 0.
        """
        cfg = self.config
        needed_steps = math.ceil(
            heat_needed_kwh / (cfg.elec_power_kw * cfg.cop_sh * ctx.dt) - 1e-9
        )
        # sh_steps[t]: number of steps up to and including t in which the HP
        # heated the house, so at most t + 1. Each count is the one before plus
        # this step. A running count keeps each row short.
        sh_steps: list[Any] = []
        for t in ctx.T:
            count = ctx.solver.add_var(lb=0.0, ub=float(t + 1))
            earlier: Any = sh_steps[-1] if sh_steps else 0.0
            ctx.solver.add_constraint(count == earlier + self._sh_mode[t])
            sh_steps.append(count)
        return lambda t: (sh_steps[t - 1], 0.0, float(needed_steps))

    def start_plan(
        self, ctx: ModelContext, bundle: SolveBundle, spare_kw: Sequence[float]
    ) -> StartPlan:
        """Return a plan that heats as soon as it fits, the water before the house."""
        cfg = self.config
        inputs = bundle.combi_hp_inputs[self.name]
        stores = [tank_store(cfg, cfg.cop_dhw, inputs.current_temp_c, ctx.dt)]
        heat_kw = cfg.elec_power_kw * cfg.cop_sh
        if cfg.building_thermal is not None:
            # _add_btm_sh_constraints has already raised if an input is missing.
            indoor, outdoor = inputs.current_indoor_temp_c, inputs.outdoor_temp_forecast_c
            assert indoor is not None and outdoor is not None
            stores.append(
                room_store(
                    cfg.building_thermal,
                    ctx.dt,
                    heat_kw=heat_kw,
                    current_indoor_temp_c=indoor,
                    outdoor_temp_forecast_c=outdoor,
                )
            )
        else:
            stores.append(demand_store(inputs.heat_needed_kwh, heat_kw * ctx.dt))
        plan = simple_plan(
            stores,
            power_kw=cfg.elec_power_kw,
            spare_kw=spare_kw,
            min_run_steps=cfg.min_run_steps,
            may_stop_when_full=True,
        )
        values: list[tuple[Any, float]] = []
        for t in ctx.T:
            values.append((self._hp_on[t], float(plan[t] is not None)))
            values.append((self._dhw_mode[t], float(plan[t] == 0)))
            values.append((self._sh_mode[t], float(plan[t] == 1)))
        return StartPlan(
            values=values,
            power_kw=[0.0 if heated is None else cfg.elec_power_kw for heated in plan],
        )

    def net_power(self, t: int) -> Any:
        """Net AC power drawn from the home bus at step t, in kW.

        The HP draws ``elec_power_kw`` whenever it is running, regardless of
        whether it is in DHW or SH mode. The sign convention follows the Device
        Protocol: positive = producing power, negative = consuming. The HP is
        always a consumer, so net_power is always <= 0.

        Args:
            t: Zero-based time step index.

        Returns:
            Solver expression for ``−elec_power_kw × hp_on[t]``.
        """
        return -self.config.elec_power_kw * self._hp_on[t]

    def objective_terms(self, t: int) -> list[Any]:
        """Return objective cost terms for time step t.

        The only optional term is the wear cost, which penalises electrical
        energy consumption to discourage unnecessary compressor cycling.

            wear_cost_eur_per_kwh × elec_power_kw × dt × hp_on[t]

        Args:
            t: Zero-based time step index.

        Returns:
            List of solver-expression terms to add to the minimisation objective.
            Empty when ``wear_cost_eur_per_kwh == 0.0``.
        """
        cfg = self.config
        if cfg.wear_cost_eur_per_kwh == 0.0:
            return []
        return [cfg.wear_cost_eur_per_kwh * cfg.elec_power_kw * self._dt * self._hp_on[t]]

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return the heat in the tank, as the electricity it takes to replace it.

        The same as for ``ThermalBoilerDevice``, with ``cop_dhw``: the COP with
        which the tank would be heated again after the horizon. The house is not
        counted, because heat in the building has no value here.

        It has no ``initial_kwh``, so ``soc_credit_eur`` leaves it out.
        """
        cfg = self.config
        inv_cop_dhw = 1.0 / cfg.cop_dhw
        surplus_k = self._T_tank[ctx.T[-1]] - cfg.min_temp_c
        final_kwh = surplus_k * tank_kwh_per_k(cfg) * inv_cop_dhw
        return StoredEnergy(final_kwh, initial_kwh=None, output_efficiency=1.0)

    def baseline_power_kw(self, ctx: ModelContext) -> list[float]:
        """Return the electricity of the plan, used at full power from the first step.

        Water and house share one compressor, so their electricity is one total.
        """
        return from_first_step(ctx, self.net_power, self.config.elec_power_kw)

    def idle_power_kw(self, bundle: SolveBundle) -> list[float] | None:
        """Return None: heat stays mandatory when the gain is small."""
        return None

    def must_act(self, bundle: SolveBundle) -> bool:
        """Return False: idling does not change this device."""
        return False

    @classmethod
    def check_inputs(cls, bundle: SolveBundle, names: Collection[str]) -> None:
        """Require an entry in ``bundle.combi_hp_inputs`` for each device."""
        require_inputs(bundle, "combi_hp_inputs", "Combi heat pump", names)

    def add_constraints_from(self, ctx: ModelContext, bundle: SolveBundle) -> None:
        """Add the constraints with the inputs of this device in the bundle."""
        self.add_constraints(ctx, bundle.combi_hp_inputs[self.name])

    def read_setpoint(self, ctx: ModelContext, t: int, power_kw: float) -> DeviceSetpoint:
        """Return the solved setpoint for step ``t``, with what the unit heats in it."""
        # The solver may return 0.999999 for 1, so compare with the middle.
        mode: HeatPumpMode = "off"
        if ctx.solver.var_value(self._dhw_mode[t]) > 0.5:
            mode = "dhw"
        elif ctx.solver.var_value(self._sh_mode[t]) > 0.5:
            mode = "sh"
        return DeviceSetpoint(kw=power_kw, type=self.setpoint_type, mode=mode)
