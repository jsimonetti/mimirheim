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
from mimirheim.core.recovery import allow_recovery, allow_shortfall
from mimirheim.core.start_plan import HeatStore, StartPlan, simple_plan
from mimirheim.devices.baseline import from_first_step
from mimirheim.devices.contract import HouseholdTotal, StoredEnergy
from mimirheim.devices.inputs import require_inputs
from mimirheim.devices.minimum_run import StopCondition, add_min_run

# Specific heat capacity of water: 4186 J/(kg·K). One litre weighs about 1 kg, so
# dividing by 3600 s/h and 1000 W/kW gives about 0.001163 kWh/(L·K).
WATER_KWH_PER_LITRE_K: float = 4186 / 3600 / 1000

# Slack in degrees on a temperature that a tank can reach, so that rounding in
# the solver does not change what is allowed. One step of heat is thousands of
# times larger.
TEMP_SLACK_K: float = 1e-6


def tank_kwh_per_k(config: ThermalBoilerConfig | CombiHeatPumpConfig) -> float:
    """Return the heat in kWh that warms the whole tank by one degree."""
    return config.volume_liters * WATER_KWH_PER_LITRE_K


def tank_rise_k(config: ThermalBoilerConfig | CombiHeatPumpConfig, cop: float, dt: float) -> float:
    """Return by how many degrees one step of heating warms the tank.

    Args:
        config: The device that heats the tank.
        cop: Its coefficient of performance for heating water.
        dt: Length of a step in hours.
    """
    return config.elec_power_kw * cop * dt / tank_kwh_per_k(config)


def tank_store(
    config: ThermalBoilerConfig | CombiHeatPumpConfig, cop: float, current_temp_c: float, dt: float
) -> HeatStore:
    """Describe the tank to ``simple_plan``.

    Args:
        config: The device that heats the tank.
        cop: Its coefficient of performance for heating water.
        current_temp_c: Measured temperature at the start of the horizon.
        dt: Length of a step in hours.
    """
    cool = config.cooling_rate_k_per_hour * dt
    rise = tank_rise_k(config, cop, dt)
    return HeatStore(
        start=current_temp_c,
        most=config.setpoint_c + TEMP_SLACK_K / 2,
        after=lambda t, temp, heated: temp - cool + rise * heated,
    )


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
    rise = tank_rise_k(config, cop, ctx.dt)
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
    ADR 0007, "Which temperatures a tank can reach". With ``ctx.limits_may_give``
    the lower limit is not rounded: the tank may be below it then, and
    ``allow_tank_recovery`` must count from the limit itself.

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
    if ctx.limits_may_give:
        lowest = config.min_temp_c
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
        if current_temp_c < config.min_temp_c or ctx.limits_may_give:
            # The rest of the house can delay the recovery of a cold tank, and a
            # tank that cannot stay warm may be colder than its limit. So only
            # the temperature without any heat is certain.
            lowest_before = current_temp_c - cool * t
        _, highest = reachable[t]
        return (
            tank_temp[t - 1],
            lowest_before - TEMP_SLACK_K,
            highest + cool - TEMP_SLACK_K,
        )

    return condition


def allow_tank_recovery(
    ctx: ModelContext,
    config: ThermalBoilerConfig | CombiHeatPumpConfig,
    *,
    device: str,
    cop: float,
    tank_temp: Mapping[int, Any],
    current_temp_c: float,
    reachable: Sequence[tuple[float, float]],
) -> dict[int, Any]:
    """Return the real temperature of a tank, which may lie outside its range.

    It does when the tank starts there. With ``ctx.limits_may_give`` it also may
    be too cold when the tank starts warm enough, but only as far as nothing can
    prevent. Heat never takes a tank above ``setpoint_c``, see ADR 0013, "A tank
    that cannot stay warm".

    Args:
        ctx: The current solve context.
        config: The device that heats the tank.
        device: Its name.
        cop: Its coefficient of performance for heating water.
        tank_temp: Solver variables that are kept between ``min_temp_c`` and
            ``setpoint_c``.
        current_temp_c: Measured temperature at the start of the horizon.
        reachable: The result of ``reachable_tank_range``.

    Returns:
        The temperature at the end of each step, see ``allow_recovery``.
    """
    cool = config.cooling_rate_k_per_hour * ctx.dt
    too_cold = current_temp_c < config.min_temp_c
    # Heat at full power brings back a cold tank, and only cooling a hot one.
    rise = tank_rise_k(config, cop, ctx.dt) if too_cold else 0.0
    kwh_per_k = tank_kwh_per_k(config) / cop
    real = allow_recovery(
        ctx,
        device=device,
        state=tank_temp,
        start=current_temp_c,
        low=config.min_temp_c,
        high=config.setpoint_c,
        best=lambda t, temp: temp - cool + rise,
        kwh_per_unit=kwh_per_k,
        always_possible=not too_cold,
    )
    # allow_recovery already lets a tank that starts too cold be colder.
    if not ctx.limits_may_give or too_cold:
        return real

    # below[t]: how many degrees the water is colder than min_temp_c after step t.
    # At most what it is without any heat, so zero as long as cooling alone does
    # not take it below the limit.
    below = allow_shortfall(
        ctx,
        device=device,
        limit=f"a tank temperature of at least {config.min_temp_c:g} C",
        unit="C",
        most=[max(0.0, config.min_temp_c - current_temp_c + cool * (t + 1)) for t in ctx.T],
        kwh_per_unit=kwh_per_k,
    )
    real = {t: real[t] - below[t] for t in ctx.T}

    # The heater runs for whole steps, so a tank that is too cold lacks at least
    # ``smallest`` degrees, and one more step of heat then reaches ``lowest``. This
    # row removes no schedule. It tells the solver what a missing step costs, so
    # that it does not count on a part of a step. See ADR 0013. Without heat, the
    # row asks for exactly the most that below[t] can be. The slack gives rounding
    # room there, see ADR 0001, "Rows without room".
    step_k = tank_rise_k(config, cop, ctx.dt)
    for t in ctx.T:
        lowest, _ = reachable[t]
        smallest = min(config.min_temp_c - (lowest - step_k), step_k)
        if lowest > current_temp_c - cool * (t + 1) and smallest > 0.0:
            ctx.solver.add_constraint(
                below[t] >= smallest / step_k * (lowest - real[t]) - TEMP_SLACK_K
            )
    return real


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
    takes_what_is_left: ClassVar[bool] = False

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
        and one that cannot stay warm is as little too cold as possible, see
        ``allow_tank_recovery``), and, when ``min_run_steps > 1``, the minimum
        run-time constraint. See ADR 0007, "The tank" and "The minimum
        run".

        Args:
            ctx: The current solve context.
            inputs: Live temperature reading for this boiler. ``current_temp_c``
                is the initial tank temperature for the first step.
        """
        cfg = self.config

        # Thermal parameters derived from static config (plain floats, not
        # solver variables): cool_per_step is the unconditional temperature
        # drop per step when off (insulation losses plus hot water draws);
        # heat_rise_per_step is the rise per step when on (cop=1.0 for
        # resistive elements, >1 for heat pumps).
        cool_per_step = cfg.cooling_rate_k_per_hour * ctx.dt
        heat_rise_per_step = tank_rise_k(cfg, cfg.cop, ctx.dt)

        # A tank measured outside its limits returns to them first. The real
        # temperature is then no longer the variable that the limits hold.
        reachable = reachable_tank_range(ctx, cfg, cfg.cop, inputs.current_temp_c)
        within_limits = self._T_tank
        self._T_tank = allow_tank_recovery(
            ctx,
            cfg,
            device=self.name,
            cop=cfg.cop,
            tank_temp=within_limits,
            current_temp_c=inputs.current_temp_c,
            reachable=reachable,
        )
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
        add_min_run(ctx, self._heater_on, cfg.min_run_steps, [full])

    def start_plan(
        self, ctx: ModelContext, bundle: SolveBundle, spare_kw: Sequence[float]
    ) -> StartPlan:
        """Return a plan that heats the tank as soon as a step of heat fits."""
        cfg = self.config
        temp = bundle.thermal_boiler_inputs[self.name].current_temp_c
        plan = simple_plan(
            [tank_store(cfg, cfg.cop, temp, ctx.dt)],
            power_kw=cfg.elec_power_kw,
            spare_kw=spare_kw,
            min_run_steps=cfg.min_run_steps,
            may_stop_when_full=True,
        )
        return StartPlan(
            values=[(self._heater_on[t], float(plan[t] is not None)) for t in ctx.T],
            power_kw=[0.0 if heated is None else cfg.elec_power_kw for heated in plan],
        )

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

    def stored_energy(self, ctx: ModelContext) -> StoredEnergy | None:
        """Return the heat in the tank, as the electricity it takes to replace it.

        That is the heat above ``min_temp_c``, divided by the COP:

            (T_tank[T−1] − min_temp_c) × tank_kwh_per_k / cop

        In electricity it has the same unit as the charge of a battery, so the
        objective can value both at the average import price, whatever the COP.

        Without a value the solver would let the tank cool down to
        ``min_temp_c`` at the end of the horizon, because it does not see that
        the heat must be bought again later.

        It has no ``initial_kwh``, so ``soc_credit_eur`` leaves it out.
        """
        # The factor is computed first: kWh of electricity per degree.
        factor = tank_kwh_per_k(self.config) / self.config.cop
        final_kwh = (self._T_tank[ctx.T[-1]] - self.config.min_temp_c) * factor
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
