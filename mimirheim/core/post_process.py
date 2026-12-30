"""Post-solve transformations applied to a SolveResult before publication.

This module sits between ``model_builder.build_and_solve`` (which is a pure
MILP solver) and ``io.mqtt_publisher`` (which publishes the result). It applies
lightweight arithmetic decisions that are derived from the solved schedule but
do not require re-solving the MILP.

Current transformations, applied in order by the solve loop in ``__main__``:

1. ``apply_gain_threshold`` — if the benefit of the optimised schedule over the
   naive baseline, stored energy included, is below
   ``config.objectives.min_dispatch_gain_eur``, replace the schedule with an idle one (all storage idle, grid covers what is left),
   unless that idle schedule would break a grid limit.

Closed-loop enforcer assignment (setting ``DeviceSetpoint.zero_exchange_active``)
is performed by ``mimirheim.core.control_arbitration.assign_control_authority``,
not by this module.

What this module does not do:

- It does not run the MILP solver or modify solver variables.
- It does not publish to MQTT.
- It does not read configuration from files or environment variables directly;
  all inputs are passed as function arguments.
- It does not import from ``mimirheim.io``.
"""

import logging
from datetime import datetime, timedelta

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import DeviceSetpoint, ScheduleStep, SolveBundle, SolveResult

logger = logging.getLogger("mimirheim.post_process")

# Device types whose kw setpoint is replaced in an idle schedule: by zero, or for
# a hybrid inverter by what its own panels deliver. PV and static_load setpoints
# are derived from forecasts and are independent of the dispatch decision; they
# are preserved unchanged.
_CONTROLLABLE_TYPES: frozenset[str] = frozenset({"battery", "ev_charger", "deferrable_load", "hybrid_inverter"})

# Strategies for which the gain threshold is meaningful. The threshold compares
# EUR costs, so it is only applicable when the objective involves EUR. The
# minimize_consumption strategy minimises kWh from the grid, not EUR, so a
# cost-based threshold would have no semantic relationship to its objective.
_THRESHOLD_STRATEGIES: frozenset[str] = frozenset({"minimize_cost", "balanced"})

# How far, in kWh, a measured charge may lie outside its range before it has to
# return. It absorbs the rounding of a percentage that was converted to kWh.
_RANGE_TOLERANCE_KWH: float = 1e-4

# How far, in kW, idle grid power may pass a limit before it counts as a breach.
# The setpoints it is summed from are rounded to 0.0001 kW, so without this a
# balanced step could seem to export at a limit of zero.
_LIMIT_TOLERANCE_KW: float = 1e-4

# The solver may stop at a plan that is this much worse than the best one, as a
# share of the objective. Without this a plan that saves nothing would be
# carried out whenever its gain comes out just below zero.
_SOLVER_GAP: float = 5e-3
_STEP_HOURS: float = 0.25


def apply_gain_threshold(
    result: SolveResult, bundle: SolveBundle, config: MimirheimConfig
) -> SolveResult:
    """Replace the schedule with an idle one if the gain is below the configured threshold.

    The gain is ``naive_cost_eur - optimised_cost_eur + soc_credit_eur``: how
    much cheaper the optimised schedule is than the naive baseline (no storage
    dispatch, flexible loads and heating run without optimisation; see
    ``SolveResult.naive_cost_eur``), counting the energy it leaves in storage.
    Without the credit, a plan that stores energy for later would seem to save
    too little, and one that empties the battery too much.

    When the gain is below ``config.objectives.min_dispatch_gain_eur``, cycling
    storage would cause wear for a benefit too small to justify it. In that
    case this function returns a new ``SolveResult`` whose schedule is idle
    (all controllable device setpoints zero, except that a hybrid inverter
    delivers what its panels give) and whose ``dispatch_suppressed`` flag is
    ``True``. The three costs are preserved from the original solve so the
    status topic still reports the quantitative reason for suppression.

    Suppression is bypassed unconditionally when:

    - ``config.objectives.min_dispatch_gain_eur`` is 0.0 (the default).
    - The solve was infeasible (nothing to suppress).
    - The active strategy is not ``minimize_cost`` or ``balanced``.
    - Any EV with an active charge deadline is connected. Deadline charging is
      mandatory; idling the EV charger would strand the vehicle.
    - Any deferrable load has an active scheduling window. The appliance must
      run within the window; idling it would miss the deadline entirely.
    - Any deferrable load is running or has a committed start. The baseline
      draws such a load exactly as the plan does, so its cost does not lower
      the gain, and idling an appliance that has started is not possible.
    - Any battery had a full-charge target above 0 enforced on this solve. The
      balance charge is mandatory work; idling the battery would strip it out
      while the retained status still reported the target as met. A target of 0
      requires nothing.
    - A battery, a hybrid inverter or a connected EV starts outside its range of
      charge and can return to it. Idle storage would stay outside.
    - The gain is negative by more than the solver gap. The baseline knows no limits, so it can be out of
      reach: it heats a tank before there is room for the heat, or passes a grid
      limit. The idle schedule has to do that work too, and can cost more than
      the plan. A plan can also cost money on purpose, for self-sufficiency or
      a low-SOC penalty.
    - The idle schedule would exceed a connection limit (``config.grid``) or a
      configured cap (``config.constraints``) in any step. Dispatch is then
      what keeps the household within its limits. The first breach is logged.

    Args:
        result: The output of ``build_and_solve``. Not mutated.
        bundle: The solve inputs used to produce ``result``.
        config: Static system configuration providing the threshold value.

    Returns:
        ``result`` unchanged if suppression does not apply, or a new
        ``SolveResult`` with an idle schedule and ``dispatch_suppressed=True``
        if suppression is triggered.
    """
    threshold = config.objectives.min_dispatch_gain_eur

    if threshold <= 0.0:
        return result

    if result.solve_status == "infeasible":
        return result

    if bundle.strategy not in _THRESHOLD_STRATEGIES:
        return result

    if _has_active_deadline(bundle, config):
        return result

    if _must_recover(bundle, config):
        return result

    if any(
        status.enforced_target_kwh is not None and status.enforced_target_kwh > 0.0
        for status in result.battery_care.values()
    ):
        return result

    gain = result.naive_cost_eur - result.optimised_cost_eur + result.soc_credit_eur

    # A negative gain says that the baseline is out of reach or that the plan
    # costs money on purpose, not that idling is cheaper. See the docstring.
    # Gain equal to or above the threshold means dispatch is worthwhile.
    # The objective is in EUR/h, so the step length converts it to EUR.
    solver_gap_eur = _SOLVER_GAP * abs(result.objective_value) * _STEP_HOURS + 1e-6
    if gain < -solver_gap_eur or gain >= threshold:
        return result

    idle = _build_idle_result(result, bundle, config)
    breach = _first_limit_breach(idle.schedule, config)
    if breach is not None:
        logger.info(
            "Gain %.4f EUR is below threshold %.4f EUR, but idling would break a grid limit: "
            "%s. Publishing the solved schedule.",
            gain,
            threshold,
            breach,
        )
        return result

    logger.info(
        "Gain %.4f EUR is below threshold %.4f EUR; publishing idle schedule.",
        gain,
        threshold,
    )
    return idle


def _first_limit_breach(schedule: list[ScheduleStep], config: MimirheimConfig) -> str | None:
    """Describe the first step in which grid power exceeds a limit.

    Args:
        schedule: The idle schedule to check.
        config: Static configuration providing the connection limits and caps.

    Returns:
        A description for the log, or None when every step is within all limits.
    """
    grid, caps = config.grid, config.constraints
    for step in schedule:
        for direction, kw, limits in (
            (
                "import",
                step.grid_import_kw,
                {"grid.import_limit_kw": grid.import_limit_kw, "constraints.max_import_kw": caps.max_import_kw},
            ),
            (
                "export",
                step.grid_export_kw,
                {"grid.export_limit_kw": grid.export_limit_kw, "constraints.max_export_kw": caps.max_export_kw},
            ),
        ):
            for name, limit in limits.items():
                if limit is not None and kw > limit + _LIMIT_TOLERANCE_KW:
                    return f"{direction} of {kw:.4f} kW in step {step.t} is above {name} ({limit:.4f} kW)"
    return None


def _has_active_deadline(bundle: SolveBundle, config: MimirheimConfig) -> bool:
    """Return True if any controllable device has a mandatory deadline this cycle.

    An EV deadline is active when a vehicle is plugged in, has a target SOC,
    and the deadline has not yet passed. A deferrable load deadline is active
    when the load has a scheduling window registered in the bundle.

    A battery full-charge deadline counts too, and for the same reason. The
    idle schedule zeroes battery power, so suppressing dispatch on a cycle
    where the solver was required to reach ``full_threshold_pct`` would strip
    out the balance charge while the retained status still reported the target
    as enforced — the policy would look satisfied on every topic and never
    actually run. The gain threshold exists to avoid cycling the battery for a
    few cents; it must not also veto mandatory work.

    A deferrable load with a start time is mandatory while its run has not
    ended: committed to a future start, or running now. A retained start time
    from a run that has ended is not.

    Args:
        bundle: The current solve inputs.
        config: Static configuration providing each deferrable load's profile.

    Returns:
        True if at least one active deadline exists.
    """
    for ev_inputs in bundle.ev_inputs.values():
        if (
            ev_inputs.available
            and ev_inputs.target_soc_kwh is not None
            and ev_inputs.window_latest is not None
            and _is_future(ev_inputs.window_latest, bundle.solve_time_utc)
        ):
            return True

    if bundle.deferrable_windows:
        return True

    step = timedelta(minutes=15)
    for name, start in bundle.deferrable_start_times.items():
        dl_cfg = config.deferrable_loads.get(name)
        if dl_cfg is not None and start + step * len(dl_cfg.power_profile) > bundle.solve_time_utc:
            return True

    return False


def _must_recover(bundle: SolveBundle, config: MimirheimConfig) -> bool:
    """Return whether any storage starts outside its range and can return to it.

    Args:
        bundle: The current solve inputs, with the measured charge.
        config: Static configuration with the range of each device.

    Returns:
        True if at least one battery, hybrid inverter or connected EV is below
        its minimum or above its capacity. An EV without V2H that is above its
        capacity does not count, because its charger cannot discharge it.
    """

    def too_low(soc_kwh: float, min_soc_kwh: float) -> bool:
        return soc_kwh < min_soc_kwh - _RANGE_TOLERANCE_KWH

    def too_high(soc_kwh: float, capacity_kwh: float) -> bool:
        return soc_kwh > capacity_kwh + _RANGE_TOLERANCE_KWH

    for name, battery in config.batteries.items():
        soc = bundle.battery_inputs[name].soc_kwh
        if too_low(soc, battery.min_soc_kwh) or too_high(soc, battery.capacity_kwh):
            return True
    for name, inverter in config.hybrid_inverters.items():
        soc = bundle.hybrid_inverter_inputs[name].soc_kwh
        if too_low(soc, inverter.min_soc_kwh) or too_high(soc, inverter.capacity_kwh):
            return True
    for name, car in config.ev_chargers.items():
        ev = bundle.ev_inputs[name]
        if ev.available and (
            too_low(ev.soc_kwh, car.min_soc_kwh)
            or (bool(car.discharge_segments) and too_high(ev.soc_kwh, car.capacity_kwh))
        ):
            return True
    return False


def _is_future(dt: datetime, reference: datetime) -> bool:
    """Return True if ``dt`` is strictly after ``reference``, timezone-aware.

    Args:
        dt: The datetime to test.
        reference: The reference point (typically ``bundle.solve_time_utc``).

    Returns:
        True if ``dt > reference``.
    """
    return dt > reference


def _build_idle_result(
    result: SolveResult, bundle: SolveBundle, config: MimirheimConfig
) -> SolveResult:
    """Build a SolveResult whose schedule idles all controllable devices.

    Batteries, EV chargers and deferrable loads are set to 0 kW. Suppression
    exists to avoid cycling storage for a gain too small to justify the wear,
    and those are the devices whose dispatch is discretionary.

    A hybrid inverter keeps its battery at rest too, but its panels sit behind
    the same AC connection. Its setpoint is therefore what the panels deliver
    through the inverter, as in the naive baseline. At 0 kW the house would lose
    that power, and idling could cost far more than the baseline it was chosen
    for.

    Everything else keeps the setpoint the solver chose. For PV and static
    loads that is because they are forecasts rather than decisions. For the
    three heat pump types it is because their output is a decision, but one
    driven by a thermal demand or comfort band that does not stop being
    mandatory when the arbitrage gain is small; zeroing them would leave the
    tank cold or the house below its comfort floor.

    Grid import and export are recomputed from the power balance to reflect
    the reduced dispatch.

    ``naive_cost_eur``, ``optimised_cost_eur`` and ``soc_credit_eur`` from the
    original result are preserved. They represent what the solver found, not
    what the idle schedule costs. This gives operators visibility into the quantitative
    reason for suppression on the status topic.

    Args:
        result: The original solved ``SolveResult``. Not mutated.
        bundle: The solve inputs, for the PV forecast of each hybrid inverter.
        config: Static configuration of each hybrid inverter.

    Returns:
        A new ``SolveResult`` with an idle schedule and ``dispatch_suppressed=True``.
    """
    # AC power per step of each hybrid inverter with its battery at rest.
    panel_kw = {
        name: bundle.hybrid_inverter_inputs[name].panel_ac_power_kw(
            hi_cfg.max_pv_kw, hi_cfg.inverter_efficiency
        )
        for name, hi_cfg in config.hybrid_inverters.items()
    }
    idle_schedule: list[ScheduleStep] = []

    for step in result.schedule:
        idle_devices: dict[str, DeviceSetpoint] = {}
        net_kw = 0.0

        for name, sp in step.devices.items():
            if sp.type in _CONTROLLABLE_TYPES:
                # Idle the controllable device but carry the auxiliary fields
                # across unchanged. The solve loop runs
                # assign_control_authority after this function, so the
                # closed-loop flags still hold their build_and_solve defaults
                # here; copying them keeps this function from deciding
                # something that is not its business.
                idle_devices[name] = DeviceSetpoint(
                    kw=panel_kw[name][step.t] if sp.type == "hybrid_inverter" else 0.0,
                    type=sp.type,
                    power_limit_kw=sp.power_limit_kw,
                    zero_exchange_active=sp.zero_exchange_active,
                    loadbalance_active=sp.loadbalance_active,
                )
            else:
                idle_devices[name] = sp
            # Sign convention: kw > 0 means producing (PV), kw < 0 means
            # consuming (static load).
            net_kw += idle_devices[name].kw

        # Power balance of the idle schedule:
        #   grid_import - grid_export = -net_kw
        # Positive net (PV surplus) → export; negative net (load deficit) → import.
        grid_import_kw = max(0.0, -net_kw)
        grid_export_kw = max(0.0, net_kw)

        idle_schedule.append(ScheduleStep(
            t=step.t,
            grid_import_kw=grid_import_kw,
            grid_export_kw=grid_export_kw,
            devices=idle_devices,
        ))

    # Use model_copy so that any future fields added to SolveResult are
    # carried through automatically. Constructing SolveResult(...) explicitly
    # would silently drop any field not listed here — a bug that has already
    # affected deferrable_recommended_starts once.
    return result.model_copy(update={
        "dispatch_suppressed": True,
        "schedule": idle_schedule,
    })
