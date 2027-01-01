"""SpaceHeatingDevice — models a space heating heat pump in the MILP.

This module implements the Device Protocol for a space heating heat pump. Two
control modes are supported:

**On/off mode**: The HP runs at a single rated electrical power (kW) and COP.
One binary variable per step represents the on/off state. This is appropriate
for fixed-speed compressors.

**Power-stage (SOS2) mode**: A list of HeatingStage operating points defines
the HP's power curve. One SOS2 set of weight variables per step interpolates
between adjacent stages. This is appropriate for inverter-driven (variable-speed)
compressors that can modulate power continuously.

In both modes, a minimum run length constraint prevents the solver from scheduling
runs shorter than the compressor's minimum on-time (typically 4 steps = 1 hour).
Only the end of the horizon may cut a run short.

By default the module uses a **degree-days demand** model: ``heat_needed_kwh``
provides the total thermal energy the HP must deliver over the horizon, and the
solver schedules runs to satisfy that total at minimum cost. When
``heat_needed_kwh`` is zero, the heat pump stays off at every step, also when
prices are negative.

When ``config.building_thermal`` is set, the **building thermal model (BTM)** is
used instead. The solver tracks indoor temperature as a per-step state variable
enforced by a first-order difference equation, and maintains a comfort band
[comfort_min_c, comfort_max_c]. ``heat_needed_kwh`` is ignored, also when it is zero.

The module does not import from ``mimirheim.io``. The demand value is passed as a
``SpaceHeatingInputs`` argument to ``add_constraints``. All solver interactions go
through ``ModelContext.solver``.
"""

from collections.abc import Collection, Sequence
from typing import Any, ClassVar

from mimirheim.config.schema import BuildingThermalConfig, HeatingStage, SpaceHeatingConfig
from mimirheim.core.building_thermal import (
    add_building_thermal_constraints,
    allow_room_recovery,
    room_store,
)
from mimirheim.core.bundle import DeviceSetpoint, DeviceType, SolveBundle, SpaceHeatingInputs
from mimirheim.core.context import ModelContext
from mimirheim.core.recovery import reachable_demand
from mimirheim.core.start_plan import StartPlan, demand_store, simple_plan
from mimirheim.devices.baseline import from_first_step
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy
from mimirheim.devices.inputs import require_inputs
from mimirheim.devices.minimum_run import add_min_run


class SpaceHeatingDevice:
    """Models a space heating heat pump as a MILP sub-problem.

    Each instance corresponds to one entry in ``config.space_heating_hps``. The
    model builder creates one ``SpaceHeatingDevice`` per named device in the config,
    calls ``add_variables`` once, then calls ``add_constraints`` with the live
    heat demand from the current ``SolveBundle``.

    **On/off mode variables** (when ``config.elec_power_kw`` is set):

        _hp_on[t]   — Binary; 1 = HP running during step t, 0 = off.

    **Power-stage (SOS2) mode variables** (when ``config.stages`` is set):

        _w[t]       — List of SOS2 weight variables, one per stage, per step.
                      Weights satisfy Σ_s w[t][s] = 1 (convex combination).
                      Stage 0 is the zero-power off sentinel.
        _hp_on[t]   — Binary; 1 = HP running at any non-zero stage during step t.
                      Equals Σ_s w[t][s] for s >= 1 (sum of non-sentinel stage weights).

    Attributes:
        name: Device name matching the key in ``config.space_heating_hps``.
        config: Static space heating heat pump configuration.
    """

    setpoint_type: ClassVar[DeviceType] = "space_heating_hp"
    baseline_total: ClassVar[HouseholdTotal | None] = None
    is_load: ClassVar[bool] = True
    takes_what_is_left: ClassVar[bool] = False

    def __init__(self, name: str, config: SpaceHeatingConfig) -> None:
        """Initialise the SpaceHeatingDevice.

        Args:
            name: Device name, matching the key in ``MimirheimConfig.space_heating_hps``.
            config: Validated static configuration for this space heating heat pump.
        """
        self.name = name
        self.config = config

        # Solver variables populated by add_variables.
        self._hp_on: dict[int, Any] = {}
        # _w[t] = list of SOS2 weight variables indexed by stage.
        # Only populated in power-stage (SOS2) mode.
        self._w: dict[int, list[Any]] = {}
        # _T_indoor[t] = indoor temperature variable at the end of step t, in °C.
        # Only populated when config.building_thermal is set.
        self._T_indoor: dict[int, Any] = {}

        self._dt: float = 0.25  # overwritten in add_variables from ctx.dt

    def add_variables(self, ctx: ModelContext) -> None:
        """Declare all MILP variables for this space heating heat pump.

        **On/off mode** (``config.elec_power_kw`` is not None):

        For each time step t in ctx.T:
        - ``_hp_on[t]``: Binary variable. 1 = HP running at full rated power,
          0 = off.

        **Power-stage (SOS2) mode** (``config.stages`` is not None):

        For each time step t in ctx.T:
        - ``_w[t]``: A list of SOS2 weight variables, one per stage. Each weight
          is a continuous variable in [0, 1]. The SOS2 constraint ensures that at
          most two adjacent weights are non-zero at any step. Stage 0 with
          ``elec_kw=0.0`` represents the HP being off.
        - ``_hp_on[t]``: Binary variable. 1 = HP is running at any non-zero power
          stage. This equals the sum of all non-sentinel stage weights (s >= 1).
          Used by the minimum run constraint.

        Args:
            ctx: The current solve context. Variables are registered on
                ``ctx.solver``.
        """
        self._dt = ctx.dt
        cfg = self.config

        if cfg.stages is not None:
            # Power-stage (SOS2) mode.
            n_stages = len(cfg.stages)
            for t in ctx.T:
                # One continuous weight variable per stage. The SOS2 constraint
                # enforces that at most two adjacent weights are non-zero.
                # The ordering weights are the stage indices (0, 1, 2, ...).
                weights = [ctx.solver.add_var(lb=0.0, ub=1.0) for _ in range(n_stages)]
                sos2_weights = list(range(n_stages))
                ctx.solver.add_sos2(weights, sos2_weights)
                self._w[t] = weights

                # Binary "on" indicator: 1 when the HP is at any non-zero stage.
                # Linked to the SOS2 weights in _add_operating_point_constraints.
                self._hp_on[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)
        else:
            # On/off mode: single binary per step.
            for t in ctx.T:
                self._hp_on[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

        if cfg.building_thermal is not None:
            # Building thermal model: declare a continuous indoor temperature
            # variable at each step. Bounds enforce the comfort envelope directly.
            #
            # T_indoor[t] is bounded [comfort_min_c, comfort_max_c]. The solver
            # chooses the temperature trajectory; the BTM dynamics constraint
            # (added in add_constraints) link T_indoor to the HP on/off decisions.
            btm = cfg.building_thermal
            for t in ctx.T:
                self._T_indoor[t] = ctx.solver.add_var(
                    lb=btm.comfort_min_c,
                    ub=btm.comfort_max_c,
                )

    def add_constraints(self, ctx: ModelContext, inputs: SpaceHeatingInputs) -> None:
        """Add all MILP constraints for this space heating heat pump.

        In power-stage mode, ``_add_operating_point_constraints`` always comes
        first, because the limits of the heat pump do not depend on what asks
        for heat.

        When ``inputs.heat_needed_kwh == 0.0`` and no BTM is configured, the
        heat pump is then held off at every step and nothing else is added.
        Otherwise, delegates to ``_add_btm_constraints``,
        ``_add_constraints_staged``, or ``_add_constraints_on_off`` depending
        on configuration, then applies the minimum run length constraint with
        ``add_min_run``.

        Args:
            ctx: The current solve context.
            inputs: Live heat demand for this horizon. ``heat_needed_kwh`` is
                the total thermal energy in kWh that the HP must produce.
        """
        cfg = self.config

        if cfg.stages is not None:
            self._add_operating_point_constraints(ctx, cfg.stages)

        if inputs.heat_needed_kwh == 0.0 and cfg.building_thermal is None:
            # No heat needed: hold the HP off. Cost alone would not do that,
            # because at a negative price running earns money. In power-stage
            # mode hp_on[t] = 0 also puts all weight on the off stage.
            for t in ctx.T:
                ctx.solver.add_constraint(self._hp_on[t] == 0)
            return

        if cfg.building_thermal is not None:
            # BTM path: comfort envelope drives scheduling instead of the
            # degree-days total. heat_needed_kwh is intentionally ignored.
            self._add_btm_constraints(ctx, inputs, cfg.building_thermal)
        elif cfg.stages is not None:
            self._add_constraints_staged(ctx, inputs, cfg.stages)
        else:
            self._add_constraints_on_off(ctx, inputs)

        add_min_run(ctx, self._hp_on, cfg.min_run_steps)

    def _add_operating_point_constraints(
        self, ctx: ModelContext, stages: list[HeatingStage]
    ) -> None:
        """Tie the SOS2 weights to one operating point per step.

        Args:
            ctx: The current solve context.
            stages: The configured operating points; the first is off.
        """
        for t in ctx.T:
            # Convex combination: weights sum to 1, selecting one operating
            # point or a blend of two adjacent ones (SOS2 limits which pairs
            # can be jointly non-zero). Without it the weights could add up to
            # more than the top stage, and add_sos2 is right only with it.
            ctx.solver.add_constraint(sum(self._w[t]) == 1)

            # hp_on[t] = sum of the weights above the off stage. As hp_on is
            # binary, all weight is on the off stage or none of it is: the HP
            # cannot run between off and its lowest stage. The minimum run
            # constraints act on hp_on, so they also depend on this link.
            ctx.solver.add_constraint(
                self._hp_on[t] == sum(self._w[t][s] for s in range(1, len(stages)))
            )

    def _add_btm_constraints(
        self, ctx: ModelContext, inputs: SpaceHeatingInputs, btm: BuildingThermalConfig
    ) -> None:
        """Add building thermal model (BTM) dynamics constraints.

        Replaces the degree-days total-heat lower bound with a first-order
        difference equation that tracks indoor temperature at each step.

        The dynamics themselves are shared with ``CombiHeatPumpDevice`` and live
        in ``core.building_thermal``; see that module for the equation and its
        coefficients. This method supplies the part that differs between the two
        devices, the thermal power expression:

        - On/off: ``P_heat[t] = elec_power_kw * cop * hp_on[t]``
        - SOS2:   ``P_heat[t] = sum(w[t][s] * stages[s].elec_kw * stages[s].cop)``

        Both are linear in the solver variables, because ``cop`` and
        ``elec_power_kw`` are constants.

        The comfort bounds [comfort_min_c, comfort_max_c] are enforced by the
        variable bounds declared in ``add_variables``; no explicit inequality is
        added here. A room measured outside them returns first, see
        ``allow_room_recovery``.

        Args:
            ctx: The current solve context.
            inputs: Live heating demand. Must contain current_indoor_temp_c and
                outdoor_temp_forecast_c at least as long as the horizon.
            btm: The configuration of the building model.

        Raises:
            ValueError: If outdoor_temp_forecast_c is shorter than the horizon,
                or if current_indoor_temp_c is None.
        """
        cfg = self.config
        stages = cfg.stages

        def heat_power_kw(t: int) -> Any:
            """Thermal power delivered at step t, in kW, linear in the variables."""
            if stages is not None:
                # SOS2 mode: sum over all stages. Stage 0 has elec_kw=0 and
                # cop=0, so it contributes zero naturally.
                return sum(
                    self._w[t][s] * (stages[s].elec_kw * stages[s].cop)
                    for s in range(len(stages))
                )
            # On/off mode.
            return (cfg.elec_power_kw * cfg.cop) * self._hp_on[t]  # type: ignore[operator]

        # The heat pump at its best: the stage that gives the most heat, or on.
        if stages is not None:
            best = max(stages, key=lambda stage: stage.elec_kw * stage.cop)
            most_heat_kw, cop = best.elec_kw * best.cop, best.cop
        else:
            assert cfg.elec_power_kw is not None and cfg.cop is not None
            most_heat_kw, cop = cfg.elec_power_kw * cfg.cop, cfg.cop
        self._T_indoor = allow_room_recovery(
            ctx,
            device_name=self.name,
            btm=btm,
            indoor_temp=self._T_indoor,
            current_indoor_temp_c=inputs.current_indoor_temp_c,
            outdoor_temp_forecast_c=inputs.outdoor_temp_forecast_c,
            most_heat_kw=[most_heat_kw] * len(ctx.T),
            cop=cop,
            heats=lambda t: self._hp_on[t],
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

    def _add_constraints_on_off(
        self, ctx: ModelContext, inputs: SpaceHeatingInputs
    ) -> None:
        """Add total-heat constraint for on/off mode.

        Args:
            ctx: The current solve context.
            inputs: Live heat demand.
        """
        cfg = self.config
        # thermal_per_step: kWh of heat delivered per active step.
        # elec_power_kw × cop × dt.
        thermal_per_step = cfg.elec_power_kw * cfg.cop * ctx.dt  # type: ignore[operator]

        # The total thermal output summed over all steps must be at least
        # heat_needed_kwh, or all that the heat pump can give if that is less.
        # The solver can satisfy this with the minimum number of active steps
        # subject to the minimum run constraint.
        required = reachable_demand(
            ctx,
            device=self.name,
            needed_kwh=inputs.heat_needed_kwh,
            most_kwh=len(ctx.T) * thermal_per_step,
        )
        ctx.solver.add_constraint(
            sum(thermal_per_step * self._hp_on[t] for t in ctx.T) >= required
        )

    def _add_constraints_staged(
        self, ctx: ModelContext, inputs: SpaceHeatingInputs, stages: list[HeatingStage]
    ) -> None:
        """Add total-heat constraint for power-stage (SOS2) mode.

        Args:
            ctx: The current solve context.
            inputs: Live heat demand.
            stages: The configured operating points; the first is off.
        """
        # Total heat lower-bound: the solver must produce at least heat_needed_kwh
        # across all steps. Each stage contributes w[t][s] * elec_kw[s] * cop[s] *
        # dt kWh; the off stage (elec_kw=0, cop=0) contributes nothing. When
        # even the best stage in every step is not enough, that is required.
        required = reachable_demand(
            ctx,
            device=self.name,
            needed_kwh=inputs.heat_needed_kwh,
            most_kwh=len(ctx.T) * ctx.dt * max(s.elec_kw * s.cop for s in stages),
        )
        ctx.solver.add_constraint(
            sum(
                self._w[t][s] * stages[s].elec_kw * stages[s].cop * ctx.dt
                for t in ctx.T
                for s in range(1, len(stages))
            )
            >= required
        )

    def start_plan(
        self, ctx: ModelContext, bundle: SolveBundle, spare_kw: Sequence[float]
    ) -> StartPlan:
        """Return a plan that heats as soon as a whole run fits.

        With power stages it uses the stage with the most heat.
        """
        cfg = self.config
        inputs = bundle.space_heating_inputs[self.name]
        if cfg.stages is not None:
            best = max(cfg.stages, key=lambda stage: stage.elec_kw * stage.cop)
            power_kw, cop = best.elec_kw, best.cop
        else:
            assert cfg.elec_power_kw is not None and cfg.cop is not None
            power_kw, cop = cfg.elec_power_kw, cfg.cop
        if cfg.building_thermal is not None:
            # _add_btm_constraints has already raised if an input is missing.
            indoor, outdoor = inputs.current_indoor_temp_c, inputs.outdoor_temp_forecast_c
            assert indoor is not None and outdoor is not None
            store = room_store(
                cfg.building_thermal,
                ctx.dt,
                heat_kw=power_kw * cop,
                current_indoor_temp_c=indoor,
                outdoor_temp_forecast_c=outdoor,
            )
        else:
            store = demand_store(inputs.heat_needed_kwh, power_kw * cop * ctx.dt, cfg.min_run_steps)
        plan = simple_plan(
            [store],
            power_kw=power_kw,
            spare_kw=spare_kw,
            min_run_steps=cfg.min_run_steps,
            may_stop_when_full=False,
        )
        values = [(self._hp_on[t], float(plan[t] is not None)) for t in ctx.T]
        if cfg.stages is not None:
            # The stage in each step: without it, the solver begins between the lowest two,
            # and the heat pump draws less than the rest of this start counts on.
            running = cfg.stages.index(best)
            values += [
                (self._w[t][0 if heated is None else running], 1.0) for t, heated in enumerate(plan)
            ]
        return StartPlan(
            values=values,
            power_kw=[0.0 if heated is None else power_kw for heated in plan],
        )

    def net_power(self, t: int) -> Any:
        """Net AC power drawn from the home bus at step t, in kW.

        The sign follows the Device Protocol convention: positive = producing
        power (injection into home bus), negative = consuming power (draw from
        home bus). A heat pump is always a consumer, so net_power is always <= 0.

        **On/off mode**: Returns ``-elec_power_kw × _hp_on[t]``.

        **Power-stage (SOS2) mode**: Returns the negative sum of weighted
        electrical powers across all stages:
        ``-Σ_s (w[t][s] × stages[s].elec_kw)``.

        The return value is a solver expression because it involves solver
        variables.

        Args:
            t: Zero-based time step index.

        Returns:
            Solver expression for the net AC power at step t in kW.
        """
        cfg = self.config
        if cfg.stages is not None:
            return -sum(
                self._w[t][s] * cfg.stages[s].elec_kw
                for s in range(len(cfg.stages))
            )
        return -(cfg.elec_power_kw * self._hp_on[t])

    def objective_terms(self, t: int) -> list[Any]:
        """Return objective cost terms for time step t.

        The only cost term is the optional wear cost, which penalises electrical
        energy consumption to model compressor cycling degradation. It is added
        on top of the electricity price term in the objective.

        **On/off mode**: ``wear_cost_eur_per_kwh × elec_power_kw × dt × hp_on[t]``.

        **Power-stage (SOS2) mode**: ``wear_cost_eur_per_kwh × Σ_s (w[t][s] ×
        stages[s].elec_kw × dt)``.

        Args:
            t: Zero-based time step index.

        Returns:
            List of solver-expression terms to add to the minimisation objective.
            Empty when ``wear_cost_eur_per_kwh == 0.0``.
        """
        cfg = self.config
        if cfg.wear_cost_eur_per_kwh == 0.0:
            return []

        if cfg.stages is not None:
            elec = sum(
                self._w[t][s] * cfg.stages[s].elec_kw
                for s in range(len(cfg.stages))
            )
            return [cfg.wear_cost_eur_per_kwh * elec * self._dt]

        return [cfg.wear_cost_eur_per_kwh * cfg.elec_power_kw * self._dt * self._hp_on[t]]  # type: ignore[operator]

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return None: heat in the building is not valued."""
        return None

    def baseline_power_kw(self, ctx: ModelContext) -> list[float]:
        """Return the electricity of the plan, used at full power from the first step.

        With power stages, full power is the top stage. Its efficiency can be
        lower than that of the stages in the plan. The baseline uses the same
        electricity, not the same heat.
        """
        cfg = self.config
        if cfg.stages is not None:
            most_kw = max(stage.elec_kw for stage in cfg.stages)
        else:
            assert cfg.elec_power_kw is not None
            most_kw = cfg.elec_power_kw
        return from_first_step(ctx, self.net_power, most_kw)

    def idle_power_kw(self, bundle: SolveBundle) -> list[float] | None:
        """Return None: heat stays mandatory when the gain is small."""
        return None

    def must_act(self, bundle: SolveBundle) -> bool:
        """Return False: idling does not change this device."""
        return False

    @classmethod
    def check_inputs(cls, bundle: SolveBundle, names: Collection[str]) -> None:
        """Require an entry in ``bundle.space_heating_inputs`` for each device."""
        require_inputs(bundle, "space_heating_inputs", "Space heating HP", names)

    def add_constraints_from(self, ctx: ModelContext, bundle: SolveBundle) -> None:
        """Add the constraints with the inputs of this device in the bundle."""
        self.add_constraints(ctx, bundle.space_heating_inputs[self.name])

    def read_setpoint(self, ctx: ModelContext, t: int, power_kw: float) -> DeviceSetpoint:
        """Return the solved setpoint for step ``t``."""
        return DeviceSetpoint(kw=power_kw, type=self.setpoint_type)
