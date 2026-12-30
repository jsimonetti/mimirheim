"""ThermalBoilerDevice — models a thermal boiler (resistive or heat pump DHW) in the MILP.

This module implements the Device Protocol for a thermal boiler. Both an electric
immersion heater and a heat pump domestic hot water boiler use the same model: a
binary on/off variable per step, a linear temperature dynamics constraint (rise when
on, cooling loss when off), and hard bounds on the tank temperature. The two device
classes differ only in the coefficient of performance (COP) applied to the electrical
input: COP=1.0 for resistive elements, COP >= 2.0 for heat pumps.

The module does not import from ``mimirheim.io``. The current tank temperature is passed
as a ``ThermalBoilerInputs`` argument to ``add_constraints``. All solver interactions
go through ``ModelContext.solver``.
"""

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, ClassVar

from mimirheim.config.schema import CombiHeatPumpConfig, ThermalBoilerConfig
from mimirheim.core.bundle import DeviceSetpoint, DeviceType, SolveBundle, ThermalBoilerInputs
from mimirheim.core.context import ModelContext
from mimirheim.core.recovery import allow_recovery
from mimirheim.devices.baseline import from_first_step
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy
from mimirheim.devices.inputs import require_inputs

# Specific heat capacity of water: 4186 J/(kg·K) = 4186/3600 Wh/(kg·K).
# One litre of water weighs approximately 1 kg.
# Converting to kWh/(litre·K): 4186 / 3600 / 1000 ≈ 0.001163 kWh/(L·K).
# Used to convert electrical energy input (kWh) to temperature rise (K):
#   ΔT = kWh_thermal / (volume_L × _WATER_THERMAL_CAP_KWH_PER_LITRE_K)
_WATER_THERMAL_CAP_KWH_PER_LITRE_K: float = 4186 / 3600 / 1000  # kWh/(L·K)

# Slack in degrees on a temperature that a tank can reach, so that rounding in
# the solver does not change what is allowed. One step of heat is thousands of
# times larger.
TEMP_SLACK_K: float = 1e-6

# In a step in which nothing can take more heat, the first value is at least
# the last one. In every other step it is at least the second one.
type StopCondition = tuple[Any, float, float]


def reachable_tank_range(
    ctx: ModelContext,
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    cop: float,
    current_temp_c: float,
) -> list[tuple[float, float]]:
    """Return the lowest and highest allowed temperature the tank can have after each step.

    The heater is on or off for whole steps, so the tank can only reach a few
    temperatures: what cooling leaves of the current temperature, plus a whole
    number of steps of heat. Those between ``min_temp_c`` and ``setpoint_c``
    are allowed. When there is none, the lowest is above the highest.

    A tank that is measured above ``setpoint_c`` may stay there as long as it is
    not heated. One that is measured below ``min_temp_c`` may stay there as long
    as it is heated in every step.

    Args:
        ctx: The current solve context.
        config: The device that heats the tank.
        cop: Its coefficient of performance for heating water.
        current_temp_c: Measured temperature at the start of the horizon.

    Returns:
        For the end of each step the lowest and the highest temperature.
    """
    thermal_cap_kwh_per_k = config.volume_liters * _WATER_THERMAL_CAP_KWH_PER_LITRE_K
    rise = config.elec_power_kw * cop * ctx.dt / thermal_cap_kwh_per_k
    cool = config.cooling_rate_k_per_hour * ctx.dt
    ranges = []
    for t in ctx.T:
        unheated = current_temp_c - cool * (t + 1)
        fewest = max(0, math.ceil((config.min_temp_c - unheated - TEMP_SLACK_K) / rise))
        most = math.floor((config.setpoint_c - unheated + TEMP_SLACK_K) / rise)
        if current_temp_c < config.min_temp_c:
            fewest = min(fewest, t + 1)
        elif current_temp_c > config.setpoint_c:
            most = max(most, 0)
        ranges.append((unheated + rise * fewest, unheated + rise * most))
    return ranges


def add_tank_limits(
    ctx: ModelContext,
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    within_limits: Any,
    tank_temp: Any,
    reachable: tuple[float, float],
) -> None:
    """Keep the tank between ``min_temp_c`` and ``setpoint_c`` at the end of one step.

    Both limits are rounded to a temperature that the tank can reach, which
    allows the same schedules but lets the solver find one much sooner. See
    IMPLEMENTATION_DETAILS.md §8, subsection "Which temperatures a tank can
    reach".

    Args:
        ctx: The current solve context.
        config: The device that heats the tank.
        within_limits: The variable that the device declared for this step.
        tank_temp: The real temperature from ``allow_tank_recovery``, which is
            the same when the tank starts within its limits.
        reachable: What ``reachable_tank_range`` gives for this step.
    """
    lowest, highest = reachable
    # During recovery within_limits is the nearest limit, so there the limit
    # itself applies, and not the temperature that is reached.
    lowest = min(max(lowest, config.min_temp_c), config.setpoint_c)
    ctx.solver.add_constraint(within_limits >= lowest - TEMP_SLACK_K)
    ctx.solver.add_constraint(tank_temp <= highest + TEMP_SLACK_K)


def tank_full_condition(
    ctx: ModelContext,
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    tank_temp: Mapping[int, Any],
    reachable: Sequence[tuple[float, float]],
    current_temp_c: float,
) -> Callable[[int], StopCondition]:
    """Say when a tank is full: one more step of heat would pass ``setpoint_c``.

    The tank is full before step t when, without heat in step t, it still ends
    that step at the highest temperature that it can reach and is allowed. A
    tank above ``setpoint_c`` is full.

    Args:
        ctx: The current solve context.
        config: The device that heats the tank.
        tank_temp: Solver variables for the temperature at the end of each step.
        reachable: The result of ``reachable_tank_range``.
        current_temp_c: Measured temperature at the start of the horizon.

    Returns:
        A function that gives the condition for a step after step 0.
    """
    cool = config.cooling_rate_k_per_hour * ctx.dt

    def condition(t: int) -> StopCondition:
        lowest_before, _ = reachable[t - 1]
        if current_temp_c < config.min_temp_c:
            # The rest of the house can delay the recovery of a cold tank, so
            # only the temperature without any heat is certain.
            lowest_before = current_temp_c - cool * t
        _, highest = reachable[t]
        return (
            tank_temp[t - 1],
            lowest_before - TEMP_SLACK_K,
            highest + cool - TEMP_SLACK_K,
        )

    return condition


def add_min_run_until_full(
    ctx: ModelContext,
    on: Mapping[int, Any],
    min_run_steps: int,
    conditions: Sequence[Callable[[int], StopCondition]],
) -> None:
    """Keep a device that heats a tank on for its minimum run, or until it has to stop.

    A run shorter than ``min_run_steps`` may end only when every condition
    holds, or at the end of the horizon. See IMPLEMENTATION_DETAILS.md §8,
    subsection "Minimum run of a device that heats a tank".

    Args:
        ctx: The current solve context.
        on: Binary on/off variable of the device for each step.
        min_run_steps: The minimum run length. 0 and 1 mean that there is none.
        conditions: What must hold in the step in which a short run ends.
    """
    if min_run_steps <= 1:
        return
    for t in range(1, len(ctx.T)):
        # short_stop[t]: 1 if a run shorter than the minimum ends at the start
        # of step t. It may be continuous, because the rows below already push
        # it to 1 in that case, and leaving it at 0 is always allowed otherwise.
        short_stop = ctx.solver.add_var(lb=0.0, ub=1.0)

        # The device stops at t and was off k steps ago, or that was before the
        # horizon. Then the run was shorter than the minimum. Without these
        # rows any run could end early.
        stops = on[t - 1] - on[t]
        for k in range(2, min(min_run_steps, t) + 1):
            ctx.solver.add_constraint(stops - on[t - k] <= short_stop)
        if t < min_run_steps:
            ctx.solver.add_constraint(stops <= short_stop)

        # A short stop needs a full tank. With short_stop at 0 the row asks
        # only for the least value that is possible anyway.
        for condition in conditions:
            value, least, when_full = condition(t)
            if when_full > least:
                ctx.solver.add_constraint(value >= least + (when_full - least) * short_stop)


def allow_tank_recovery(
    ctx: ModelContext,
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    *,
    device: str,
    cop: float,
    tank_temp: Mapping[int, Any],
    current_temp_c: float,
) -> dict[int, Any]:
    """Return the real temperature of a tank, which may start outside its range.

    Args:
        ctx: The current solve context.
        config: The device that heats the tank.
        device: Its name.
        cop: Its coefficient of performance for heating water.
        tank_temp: Solver variables that are kept between ``min_temp_c`` and
            ``setpoint_c``.
        current_temp_c: Measured temperature at the start of the horizon.

    Returns:
        The temperature at the end of each step, see ``allow_recovery``.
    """
    kwh_per_k = config.volume_liters * _WATER_THERMAL_CAP_KWH_PER_LITRE_K
    cool = config.cooling_rate_k_per_hour * ctx.dt
    too_cold = current_temp_c < config.min_temp_c
    # Heat at full power brings back a cold tank, and only cooling a hot one.
    rise = config.elec_power_kw * cop * ctx.dt / kwh_per_k if too_cold else 0.0
    return allow_recovery(
        ctx,
        device=device,
        state=tank_temp,
        start=current_temp_c,
        low=config.min_temp_c,
        high=config.setpoint_c,
        best=lambda t, temp: temp - cool + rise,
        kwh_per_unit=kwh_per_k / cop,
        always_possible=not too_cold,
    )


class ThermalBoilerDevice:
    """Models a thermal boiler as a MILP sub-problem.

    Each instance corresponds to one entry in ``config.thermal_boilers``. The
    model builder creates one ``ThermalBoilerDevice`` per named boiler in the
    config, calls ``add_variables`` once, then calls ``add_constraints`` with
    the live tank temperature from the current ``SolveBundle``.

    The device exposes the following solver variables after ``add_variables``:

        _T_tank[t]    — Water temperature at the end of step t, in °C.
        _heater_on[t] — Binary; 1 = heater active during step t, 0 = off.

    Attributes:
        name: Device name matching the key in ``config.thermal_boilers``.
        config: Static thermal boiler configuration.
    """

    setpoint_type: ClassVar[DeviceType] = "thermal_boiler"
    baseline_total: ClassVar[HouseholdTotal | None] = None
    is_load: ClassVar[bool] = True

    def __init__(self, name: str, config: ThermalBoilerConfig) -> None:
        """Initialise the ThermalBoilerDevice.

        Args:
            name: Device name, matching the key in ``MimirheimConfig.thermal_boilers``.
            config: Validated static configuration for this thermal boiler.
        """
        self.name = name
        self.config = config

        # Solver variables populated by add_variables.
        self._T_tank: dict[int, Any] = {}
        self._heater_on: dict[int, Any] = {}

        self._dt: float = 0.25  # set from ctx in add_variables

    def add_variables(self, ctx: ModelContext) -> None:
        """Declare all MILP variables for this thermal boiler.

        For each time step t in ctx.T:

        - ``_T_tank[t]``: Water temperature at the end of step t, in degrees
          Celsius. Lower bound: ``min_temp_c − 5`` (small numerical slack below
          the hard bound, which is enforced as a constraint). Upper bound:
          ``setpoint_c + 5`` (corresponding slack above the setpoint). These
          loose variable bounds prevent the LP from becoming infeasible due to
          numerical noise; the hard temperature bounds are enforced explicitly
          in ``add_constraints``.

        - ``_heater_on[t]``: Binary variable. 1 = the heating element or heat
          pump compressor is active during step t. 0 = off. The on/off state
          determines the thermal power added to the tank at this step.

        Args:
            ctx: The current solve context. Variables are registered on
                ``ctx.solver``.
        """
        self._dt = ctx.dt
        cfg = self.config

        for t in ctx.T:
            # T_tank[t]: tank temperature at the end of step t.
            # A small slack on the bounds (±5°C) keeps the LP feasible under
            # minor numerical noise while the real bounds are handled as
            # explicit solver constraints in add_constraints.
            self._T_tank[t] = ctx.solver.add_var(
                lb=cfg.min_temp_c - 5.0,
                ub=cfg.setpoint_c + 5.0,
            )

            # heater_on[t]: binary on/off for the heating element.
            self._heater_on[t] = ctx.solver.add_var(lb=0.0, ub=1.0, integer=True)

    def add_constraints(self, ctx: ModelContext, inputs: ThermalBoilerInputs) -> None:
        """Add all MILP constraints for this thermal boiler.

        Adds, per step: the temperature dynamics equation (``T_tank[t] =
        T_tank[t-1] - cool_per_step + heat_rise_per_step * heater_on[t]``,
        with ``inputs.current_temp_c`` as the initial condition at ``t=0``),
        hard bounds (``min_temp_c <= T_tank[t] <= setpoint_c``, enforced as
        explicit constraints because the dynamics can otherwise push past
        tightened variable bounds; a tank measured outside them returns first,
        see ``allow_tank_recovery``), and, when ``min_run_steps > 1``, the
        minimum run-time constraint. See IMPLEMENTATION_DETAILS.md §8,
        subsections "Thermal boiler and DHW tank dynamics" and "Minimum run of a
        device that heats a tank".

        Args:
            ctx: The current solve context.
            inputs: Live temperature reading for this boiler. ``current_temp_c``
                is the initial tank temperature for the first step.
        """
        cfg = self.config

        # Thermal parameters derived from static config (plain floats, not
        # solver variables): cool_per_step is the unconditional temperature
        # drop per step when off (insulation losses plus hot water draws);
        # heat_rise_per_step is the rise per step when on (elec_power_kw *
        # cop * dt / thermal_cap_kwh_per_k — cop=1.0 for resistive elements,
        # >1 for heat pumps).
        thermal_cap_kwh_per_k = cfg.volume_liters * _WATER_THERMAL_CAP_KWH_PER_LITRE_K
        cool_per_step = cfg.cooling_rate_k_per_hour * ctx.dt
        heat_rise_per_step = cfg.elec_power_kw * cfg.cop * ctx.dt / thermal_cap_kwh_per_k

        # A tank measured outside its limits returns to them first. The real
        # temperature is then no longer the variable that the limits hold.
        within_limits = self._T_tank
        self._T_tank = allow_tank_recovery(
            ctx,
            cfg,
            device=self.name,
            cop=cfg.cop,
            tank_temp=within_limits,
            current_temp_c=inputs.current_temp_c,
        )
        reachable = reachable_tank_range(ctx, cfg, cfg.cop, inputs.current_temp_c)
        for t in ctx.T:
            # prior_temp: inputs.current_temp_c at t=0, else the previous
            # step's solver variable.
            prior_temp: Any = inputs.current_temp_c if t == 0 else self._T_tank[t - 1]
            ctx.solver.add_constraint(
                self._T_tank[t]
                == prior_temp - cool_per_step + heat_rise_per_step * self._heater_on[t]
            )
            add_tank_limits(ctx, cfg, within_limits[t], self._T_tank[t], reachable[t])

        # Minimum run length (e.g. a compressor that must run in blocks). A full
        # tank and the end of the horizon may cut a run short.
        full = tank_full_condition(ctx, cfg, self._T_tank, reachable, inputs.current_temp_c)
        add_min_run_until_full(ctx, self._heater_on, cfg.min_run_steps, [full])

    def net_power(self, t: int) -> Any:
        """Net AC power drawn from the home bus at step t, in kW.

        The boiler draws ``elec_power_kw`` from the AC bus when active and
        zero when off. The sign follows the Device Protocol convention:
        positive = producing power (injection), negative = consuming power
        (draw). A heater is always a consumer, so net_power is always <= 0.

        The return value is a solver expression because ``_heater_on[t]`` is a
        solver variable. The expression evaluates to exactly ``-elec_power_kw``
        when ``heater_on[t]=1`` and to 0 when ``heater_on[t]=0``.

        Args:
            t: Zero-based time step index.

        Returns:
            Solver expression for ``−elec_power_kw × heater_on[t]``.
        """
        return -self.config.elec_power_kw * self._heater_on[t]

    def objective_terms(self, t: int) -> list[Any]:
        """Return objective cost terms for time step t.

        The only optional cost term is the wear (cycling) cost, which penalises
        electrical consumption to discourage unnecessary short cycles. For
        resistive elements, ``wear_cost_eur_per_kwh`` should be 0.0. For heat
        pump compressors, a small positive value (e.g. 0.01 EUR/kWh) adds an
        energy-cost-independent penalty on top of the minimum run constraint.

        When ``wear_cost_eur_per_kwh`` is zero (the default), this method
        returns an empty list and contributes nothing to the objective.

        Args:
            t: Zero-based time step index.

        Returns:
            List containing zero or one solver expressions.
        """
        if self.config.wear_cost_eur_per_kwh <= 0.0:
            return []
        return [
            self.config.wear_cost_eur_per_kwh
            * self.config.elec_power_kw
            * self._heater_on[t]
            * self._dt
        ]

    def terminal_soc_var(self, ctx: ModelContext) -> Any | None:
        """Return a solver expression proportional to the thermal energy stored at T-1.

        The terminal value mechanism in ``ObjectiveBuilder`` multiplies the
        returned expression by ``−avg_import_price / dt``, creating a reward
        for leaving the tank warm at the end of the horizon.

        The expression represents the equivalent electrical kWh stored above the
        minimum temperature at the last step:

            (T_tank[T−1] − min_temp_c) × thermal_cap_kwh_per_k / cop

        Dividing by COP converts thermal kWh to electrical kWh equivalent,
        so the terminal value uses the same units as battery SOC (kWh_electric).
        This ensures an equal average import price coefficient applies to all
        storage devices regardless of their COP.

        Without this terminal value, the solver would drain the tank to
        ``min_temp_c`` at the end of the horizon (free heat storage is treated
        as worthless in a finite-horizon model). With the terminal value, the
        solver preserves tank temperature when the expected refill cost exceeds
        the export price.

        Args:
            ctx: The current solve context. Used to identify the last step.

        Returns:
            Solver expression in kWh_electric, or None if add_variables has
            not been called yet.
        """
        if ctx.T[-1] not in self._T_tank:
            return None
        thermal_cap = self.config.volume_liters * _WATER_THERMAL_CAP_KWH_PER_LITRE_K
        # (T_tank[T-1] - min_temp_c) gives the temperature surplus above the floor,
        # in K. Multiplying by thermal_cap converts to kWh_thermal. Dividing by cop
        # converts to the equivalent kWh_electric needed to produce that heat.
        factor = thermal_cap / self.config.cop
        return (self._T_tank[ctx.T[-1]] - self.config.min_temp_c) * factor

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return the heat in the tank, as the electricity it takes to replace it.

        It has no ``initial_kwh``, so ``soc_credit_eur`` leaves it out.
        """
        final_kwh = self.terminal_soc_var(ctx)
        if final_kwh is None:
            return None
        return StoredEnergy(final_kwh, initial_kwh=None, output_efficiency=1.0)

    def baseline_power_kw(self, ctx: ModelContext) -> list[float]:
        """Return the electricity of the plan, used at full power from the first step."""
        return from_first_step(ctx, self.net_power, self.config.elec_power_kw)

    def idle_power_kw(self, bundle: SolveBundle) -> list[float] | None:
        """Return None: heat stays mandatory when the gain is small."""
        return None

    def must_act(self, bundle: SolveBundle) -> bool:
        """Return False: idling does not change this device."""
        return False

    @classmethod
    def check_inputs(cls, bundle: SolveBundle, names: Collection[str]) -> None:
        """Require an entry in ``bundle.thermal_boiler_inputs`` for each device."""
        require_inputs(bundle, "thermal_boiler_inputs", "Thermal boiler", names)

    def add_constraints_from(self, ctx: ModelContext, bundle: SolveBundle) -> None:
        """Add the constraints with the inputs of this device in the bundle."""
        self.add_constraints(ctx, bundle.thermal_boiler_inputs[self.name])

    def read_setpoint(self, ctx: ModelContext, t: int, power_kw: float) -> DeviceSetpoint:
        """Return the solved setpoint for step ``t``."""
        return DeviceSetpoint(kw=power_kw, type=self.setpoint_type)
