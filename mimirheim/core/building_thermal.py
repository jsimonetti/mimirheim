"""Building thermal model (BTM) constraints, shared by the heat pump devices.

Both ``SpaceHeatingDevice`` and ``CombiHeatPumpDevice`` can be configured with a
``building_thermal`` block. When they are, the degree-days total-heat lower
bound is replaced by a first-order thermal model of the building, and the solver
schedules the heat pump to keep indoor temperature inside a comfort band rather
than to deliver a fixed quantity of heat. That lets it pre-heat when electricity
is cheap and coast on the building's stored heat when it is not.

The two devices differ only in how they express the thermal power the heat pump
delivers at each step: one has an on/off binary or an SOS2 stage set, the other a
space-heating mode binary. Everything else about the model is the same, so the
dynamics live here and each device passes in a callable for its own heat power.

This module has no I/O and no state. It imports from ``mimirheim.config`` for the
``BuildingThermalConfig`` type and from ``mimirheim.core.context``; it never
imports from ``mimirheim.io`` or ``mimirheim.devices``.
"""

from collections.abc import Callable, Sequence
from typing import Any

from mimirheim.config.schema import BuildingThermalConfig
from mimirheim.core.context import ModelContext
from mimirheim.core.recovery import allow_recovery, allow_shortfall
from mimirheim.core.start_plan import HeatStore

# Slack in degrees below the top of the band for a start plan, so that rounding in
# the solver does not reject it.
_START_SLACK_K = 1e-6


def share_lost_per_step(btm: BuildingThermalConfig, dt: float) -> float:
    """Return which share of the difference with outdoors a building loses in one step.

    Without heating, the indoor temperature moves by this share towards the
    outdoor temperature: ``T_next = (1 - share) * T + share * T_outdoor``.

    Args:
        btm: The building thermal configuration.
        dt: Length of a step in hours.
    """
    return dt * btm.heat_loss_coeff_kw_per_k / btm.thermal_capacity_kwh_per_k


def room_store(
    btm: BuildingThermalConfig,
    dt: float,
    *,
    heat_kw: float,
    current_indoor_temp_c: float,
    outdoor_temp_forecast_c: Sequence[float],
) -> HeatStore:
    """Describe the room to ``simple_plan``, with the dynamics of this module.

    Args:
        btm: The building thermal configuration.
        dt: Length of a step in hours.
        heat_kw: The heat that the room gets in a step in which it is heated.
        current_indoor_temp_c: Measured indoor temperature now.
        outdoor_temp_forecast_c: Outdoor temperature for each step.
    """
    lost = share_lost_per_step(btm, dt)
    gain = heat_kw * dt / btm.thermal_capacity_kwh_per_k
    return HeatStore(
        start=current_indoor_temp_c,
        most=btm.comfort_max_c - _START_SLACK_K,
        after=lambda t, temp, heated: (
            (1.0 - lost) * temp + lost * outdoor_temp_forecast_c[t] + gain * heated
        ),
    )


def allow_room_recovery(
    ctx: ModelContext,
    *,
    device_name: str,
    btm: BuildingThermalConfig,
    indoor_temp: dict[int, Any],
    current_indoor_temp_c: float | None,
    outdoor_temp_forecast_c: list[float] | None,
    most_heat_kw: Sequence[float],
    cop: float,
    heats: Callable[[int], Any],
) -> dict[int, Any]:
    """Return the real indoor temperature, which may lie outside the comfort band.

    It does when the room starts there. With ``ctx.limits_may_give`` it also may
    when the room starts inside, but only as far as nothing can prevent.

    Args:
        ctx: The current solve context.
        device_name: Name of the heat pump, for the log.
        btm: The device's validated building thermal configuration.
        indoor_temp: Solver variables that are kept inside the comfort band.
        current_indoor_temp_c: Measured indoor temperature now.
        outdoor_temp_forecast_c: Outdoor temperature for each step.
        most_heat_kw: The most heat that the heat pump can give in each step.
        cop: Coefficient of performance at that power.
        heats: Returns the yes/no variable that is 1 when the heat pump heats the
            room in a step.

    Returns:
        The temperature at the end of each step, see ``allow_recovery``.
        ``indoor_temp`` itself when an input is missing;
        ``add_building_thermal_constraints`` reports that.
    """
    start, outdoor = current_indoor_temp_c, outdoor_temp_forecast_c
    if start is None or outdoor is None or len(outdoor) < len(ctx.T):
        return indoor_temp
    too_cold = start < btm.comfort_min_c
    lost = share_lost_per_step(btm, ctx.dt)

    def best(t: int, temp: float) -> float:
        # Heat at full power brings back a cold room, and only the weather a warm one.
        heat_kw = most_heat_kw[t] if too_cold else 0.0
        gain = heat_kw * ctx.dt / btm.thermal_capacity_kwh_per_k
        return (1.0 - lost) * temp + lost * outdoor[t] + gain

    kwh_per_k = btm.thermal_capacity_kwh_per_k / cop
    real = allow_recovery(
        ctx,
        device=device_name,
        state=indoor_temp,
        start=start,
        low=btm.comfort_min_c,
        high=btm.comfort_max_c,
        best=best,
        kwh_per_unit=kwh_per_k,
        always_possible=not too_cold,
    )
    if not ctx.limits_may_give:
        return real

    if not too_cold:  # allow_recovery already lets a room that starts too cold be colder
        # below[t]: how many degrees the room is colder than the band after step t,
        # because frost or the rest of the house leaves it too little heat.
        below = allow_shortfall(
            ctx,
            device=device_name,
            limit=f"a room temperature of at least {btm.comfort_min_c:g} C",
            unit="C",
            most=[1e30] * len(ctx.T),
            kwh_per_unit=kwh_per_k,
        )
        real = {t: real[t] - below[t] for t in ctx.T}

    # excess[t]: how far the weather alone can take a room above the band, if it
    # is at the top of the band before. Zero unless it is warmer outside than that.
    excess = []
    hottest = max(start, btm.comfort_max_c)
    for t in ctx.T:
        hottest = max(btm.comfort_max_c, (1.0 - lost) * hottest + lost * outdoor[t])
        excess.append(hottest - btm.comfort_max_c)
    if max(excess) > 0.0:
        # above[t]: how many degrees the room is warmer than the band after step t.
        above = allow_shortfall(
            ctx,
            device=device_name,
            limit=f"a room temperature of at most {btm.comfort_max_c:g} C",
            unit="C",
            most=excess,
            kwh_per_unit=kwh_per_k,
        )
        for t in ctx.T:
            # No heat in a step that ends too warm. Otherwise the plan could overheat
            # the room before a cold night, and break a limit that can be kept.
            ctx.solver.add_constraint(above[t] <= excess[t] * (1 - heats(t)))
        real = {t: real[t] + above[t] for t in ctx.T}
    return real


def add_building_thermal_constraints(
    ctx: ModelContext,
    *,
    device_name: str,
    btm: BuildingThermalConfig,
    indoor_temp: dict[int, Any],
    current_indoor_temp_c: float | None,
    outdoor_temp_forecast_c: list[float] | None,
    heat_power_kw: Callable[[int], Any],
) -> None:
    """Constrain indoor temperature to the building's first-order thermal dynamics.

    ``T_indoor[t] = alpha * T_prev + (dt / C) * P_heat[t] + beta_outdoor *
    T_outdoor[t]``, where ``C`` is ``thermal_capacity_kwh_per_k``, ``L`` is
    ``heat_loss_coeff_kw_per_k``, and ``T_prev`` is ``current_indoor_temp_c``
    at ``t=0`` or the previous step's variable thereafter. See ADR 0007, "The
    building", for the derivation of ``alpha``/``beta_outdoor`` and the
    linearity argument. The comfort band is not enforced here — it is expressed
    as bounds on the ``indoor_temp`` variables, which the calling device
    declares.

    Args:
        ctx: The current solve context.
        device_name: Used in error messages so an operator can tell which
            device is missing an input.
        btm: The device's validated building thermal configuration.
        indoor_temp: The device's indoor temperature variables, keyed by step.
            Must cover every step in ``ctx.T``.
        current_indoor_temp_c: Measured indoor temperature now, in degrees
            Celsius. Supplies the initial condition at t=0.
        outdoor_temp_forecast_c: Per-step outdoor temperature forecast in
            degrees Celsius. Must be at least as long as the horizon.
        heat_power_kw: Callable returning the thermal power the device delivers
            at a step, in kW, as a solver expression.

    Raises:
        ValueError: If ``current_indoor_temp_c`` is None, or if
            ``outdoor_temp_forecast_c`` is None or shorter than the horizon.
            Both are required whenever ``building_thermal`` is configured; the
            model has no initial condition and no driving temperature without
            them.
    """
    horizon = len(ctx.T)

    if current_indoor_temp_c is None:
        raise ValueError(
            f"Device {device_name!r}: building_thermal is configured but "
            "current_indoor_temp_c is None."
        )
    if outdoor_temp_forecast_c is None or len(outdoor_temp_forecast_c) < horizon:
        have = len(outdoor_temp_forecast_c) if outdoor_temp_forecast_c else 0
        raise ValueError(
            f"Device {device_name!r}: outdoor_temp_forecast_c has {have} values "
            f"but the horizon requires {horizon}."
        )

    beta_outdoor = share_lost_per_step(btm, ctx.dt)
    alpha = 1.0 - beta_outdoor
    dt_over_capacity = ctx.dt / btm.thermal_capacity_kwh_per_k

    for t in ctx.T:
        t_prev = current_indoor_temp_c if t == 0 else indoor_temp[t - 1]
        p_heat = heat_power_kw(t)

        # Rearranged so that solver variables sit on the left and constants on
        # the right, which is the form add_constraint expects. At t=0 the
        # previous temperature is a measured constant and moves to the right;
        # at later steps it is the previous step's variable and stays on the
        # left.
        rhs = beta_outdoor * outdoor_temp_forecast_c[t]
        if t == 0:
            rhs += alpha * t_prev
            ctx.solver.add_constraint(
                indoor_temp[t] - dt_over_capacity * p_heat == rhs
            )
        else:
            ctx.solver.add_constraint(
                indoor_temp[t] - dt_over_capacity * p_heat - alpha * t_prev == rhs
            )
