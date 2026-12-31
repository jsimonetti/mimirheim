"""Post-solve transformations applied to a SolveResult before publication.

This module sits between ``model_builder.build_and_solve`` (which is a pure
MILP solver) and ``io.mqtt_publisher`` (which publishes the result). It applies
lightweight arithmetic decisions that are derived from the solved schedule but
do not require re-solving the MILP.

Current transformations, applied in order by the solve loop in ``__main__``:

1. ``apply_gain_threshold`` — if the optimised schedule, stored energy included,
   gains less than ``config.objectives.min_dispatch_gain_eur`` over an idle one
   (all storage idle, grid covers what is left), publish the idle schedule,
   unless that would break a grid limit. Under ``balanced``, a schedule that
   imports less than the idle one is kept as well. Energy that it takes out of
   storage counts as import.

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
from typing import Protocol, runtime_checkable

from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import DeviceSetpoint, ScheduleStep, SolveBundle, SolveResult
from mimirheim.core.model_builder import create_devices, grid_cost_eur
from mimirheim.core.steps import STEP_HOURS

logger = logging.getLogger("mimirheim.post_process")

# Strategies for which the gain threshold is meaningful. The threshold compares
# EUR costs, so it is only applicable when the objective involves EUR. The
# minimize_consumption strategy minimises kWh from the grid, not EUR, so a
# cost-based threshold would have no semantic relationship to its objective.
_THRESHOLD_STRATEGIES: frozenset[str] = frozenset({"minimize_cost", "balanced"})

# How far, in kW, idle grid power may pass a limit before it counts as a breach.
# The setpoints it is summed from are rounded to 0.0001 kW, so without this a
# balanced step could seem to export at a limit of zero.
_LIMIT_TOLERANCE_KW: float = 1e-4

# Setpoints that differ by less, in kW, are the same. This only absorbs the
# rounding of floating-point numbers.
_SAME_POWER_KW: float = 1e-9

# A plan imports less than its idle schedule only if the difference, with the change
# in stored energy, is larger than this, in kW on average over the horizon. That is 0.0024 kWh in a day. The solver
# may miss the power balance of a step by this much (``solver_backend``), so a
# smaller difference can be an error in the numbers.
_SAME_IMPORT_KW: float = 1e-4


@runtime_checkable
class StoresCharge(Protocol):
    """A device whose setpoints carry a state of charge."""

    def idle_soc_kwh(self, bundle: SolveBundle) -> float | None:
        """Return the charge in kWh that the device keeps in an idle schedule.

        This is one value for all steps, and it belongs to ``idle_power_kw``:
        at that power nothing may enter or leave the cells. A type for which
        that does not hold needs one value per step here.

        Returns:
            The measured charge, or None if it is unknown.
        """


def apply_gain_threshold(
    result: SolveResult, bundle: SolveBundle, config: MimirheimConfig
) -> SolveResult:
    """Replace the schedule with an idle one if the gain is below the configured threshold.

    When the gain is below ``config.objectives.min_dispatch_gain_eur``, cycling
    storage would cause wear for a benefit too small to justify it. In that
    case this function returns a new ``SolveResult`` whose schedule is idle
    (all controllable device setpoints zero, except that a hybrid inverter
    delivers what its panels give, and storage keeps its measured charge) and
    whose ``dispatch_suppressed`` flag is ``True``. The three costs are preserved
    from the original solve.

    ``idle_cost_eur`` of the returned result is the grid cost of that idle schedule,
    whether it is published or not. It stays None when idling is not an option.

    The gain is the grid cost of the idle schedule, minus ``optimised_cost_eur``,
    plus ``soc_credit_eur``. That is what idling would lose. A negative gain means
    that idling is cheaper, so it idles. See ADR 0003, "The gain threshold".

    The credit counts the energy that the plan leaves in storage. Without it, a
    plan that stores energy for later would seem to save too little, and one that
    empties the battery too much. The idle schedule has no credit, because its
    storage keeps its charge.

    Idling is not an option when:

    - ``config.objectives.min_dispatch_gain_eur`` is 0.0 (the default).
    - The solve was infeasible (nothing to suppress).
    - The active strategy is not ``minimize_cost`` or ``balanced``.
    - Any EV with an active charge deadline is connected. Deadline charging is
      mandatory; idling the EV charger would strand the vehicle.
    - Any deferrable load has a window in which the plan runs it. A window that
      has passed, or that leaves no room for a run in this horizon, does not count.
    - Any deferrable load is running or has a committed start. The baseline
      draws such a load exactly as the plan does, so its cost does not lower
      the gain, and idling an appliance that has started is not possible.
    - Any battery had a full-charge target above 0 enforced on this solve. The
      balance charge is mandatory work; idling the battery would strip it out
      while the retained status still reported the target as met. A target of 0
      requires nothing.
    - A battery, a hybrid inverter or a connected EV starts outside its range of
      charge and can return to it. Idle storage would stay outside.
    - The idle schedule would exceed a connection limit (``config.grid``) or a
      configured cap (``config.constraints``) in any step. Dispatch is then
      what keeps the household within its limits. The first breach is logged.

    A plan that gains less than the threshold is still carried out when:

    - The idle schedule has the same power for every device as the plan. Then
      there is nothing to suppress.
    - Under ``balanced``, the plan imports less than the idle schedule. It may
      cost money on purpose, for self-sufficiency. Energy that it takes out of
      storage counts as import, and energy that it adds as import saved.

    Args:
        result: The output of ``build_and_solve``. Not mutated.
        bundle: The solve inputs used to produce ``result``.
        config: Static system configuration providing the threshold value.

    Returns:
        ``result`` itself if idling was not an option. Otherwise a new
        ``SolveResult`` with ``idle_cost_eur``, and with an idle schedule and
        ``dispatch_suppressed=True`` if suppression is triggered.
    """
    threshold = config.objectives.min_dispatch_gain_eur

    if threshold <= 0.0:
        return result

    if result.solve_status == "infeasible":
        return result

    if bundle.strategy not in _THRESHOLD_STRATEGIES:
        return result

    devices = create_devices(config)
    if any(device.must_act(bundle) for device in devices):
        return result

    if any(
        status.enforced_target_kwh is not None and status.enforced_target_kwh > 0.0
        for status in result.battery_care.values()
    ):
        return result

    idle_kw = {d.name: kw for d in devices if (kw := d.idle_power_kw(bundle)) is not None}
    idle_soc_kwh = {d.name: d.idle_soc_kwh(bundle) for d in devices if isinstance(d, StoresCharge)}
    idle = _build_idle_result(result, idle_kw, idle_soc_kwh)

    idle_cost_eur = grid_cost_eur(bundle, idle.schedule, STEP_HOURS)
    gain = idle_cost_eur - result.optimised_cost_eur + result.soc_credit_eur
    more_import_kwh, more_stored_kwh = _compare_energy(result.schedule, idle.schedule)
    # Without storage that moves, plan and idle schedule are the same.
    has_choice = gain < threshold and not _same_power(result.schedule, idle.schedule)
    imports_less = (
        bundle.strategy == "balanced"
        and more_stored_kwh - more_import_kwh
        > _SAME_IMPORT_KW * STEP_HOURS * len(result.schedule)
    )
    # A gain equal to the threshold is worthwhile.
    carry_out = not has_choice or imports_less

    breach = _first_limit_breach(idle.schedule, config)
    if breach is not None:
        if not carry_out:
            logger.info(
                "Gain %.4f EUR is below threshold %.4f EUR, but idling would break a grid limit: "
                "%s. Publishing the solved schedule.",
                gain,
                threshold,
                breach,
            )
        return result

    if has_choice:
        logger.info(
            "Gain %.4f EUR is below threshold %.4f EUR%s. Compared with the idle schedule, "
            "the solved one has %+.3f kWh of import and %+.3f kWh of stored energy.",
            gain,
            threshold,
            ", but with stored energy counted the solved schedule imports less; publishing it"
            if carry_out
            else "; publishing idle schedule",
            more_import_kwh,
            more_stored_kwh,
        )
    if carry_out:
        return result.model_copy(update={"idle_cost_eur": idle_cost_eur})
    return idle.model_copy(update={"idle_cost_eur": idle_cost_eur})


def _same_power(plan: list[ScheduleStep], idle: list[ScheduleStep]) -> bool:
    """Return whether every device has the same power in both schedules, in every step."""
    return all(
        abs(setpoint.kw - other.devices[name].kw) <= _SAME_POWER_KW
        for step, other in zip(plan, idle, strict=True)
        for name, setpoint in step.devices.items()
    )


def _compare_energy(plan: list[ScheduleStep], idle: list[ScheduleStep]) -> tuple[float, float]:
    """Return how much more the plan imports and leaves in storage than the idle schedule.

    A kWh that the plan takes out of the cells counts as a kWh of import, and a
    kWh that it adds counts as a kWh less. So storing sun counts as importing
    less. Emptying storage or filling it from the grid never does, because the
    losses only make the grid side worse. See ADR 0003, "The gain threshold".

    Returns:
        The import over the horizon and the charge at the end, in kWh, each as
        the value of the plan minus that of the idle schedule.
    """
    more_import_kwh = STEP_HOURS * sum(
        step.grid_import_kw - other.grid_import_kw for step, other in zip(plan, idle, strict=True)
    )
    at_rest = idle[-1].devices
    more_stored_kwh = sum(
        setpoint.soc_kwh - rest_kwh
        for name, setpoint in plan[-1].devices.items()
        # Heat has no charge, and neither has a car that is not plugged in.
        if setpoint.soc_kwh is not None and (rest_kwh := at_rest[name].soc_kwh) is not None
    )
    return more_import_kwh, more_stored_kwh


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


def _build_idle_result(
    result: SolveResult, idle_kw: dict[str, list[float]], idle_soc_kwh: dict[str, float | None]
) -> SolveResult:
    """Build a SolveResult whose schedule idles all controllable devices.

    Suppression exists to avoid cycling storage for a gain too small to justify
    the wear, so only devices whose dispatch is discretionary change. Every other
    device keeps the setpoint the solver chose. Each device decides for itself,
    see ``Device.idle_power_kw``. Storage at rest keeps its charge, so every step
    carries the same one, see ``StoresCharge.idle_soc_kwh``.

    Grid import and export are recomputed from the power balance to reflect
    the reduced dispatch.

    ``naive_cost_eur``, ``optimised_cost_eur`` and ``soc_credit_eur`` from the
    original result are preserved. They represent what the solver found, not
    what the idle schedule costs.

    Args:
        result: The original solved ``SolveResult``. Not mutated.
        idle_kw: Per device that idling changes, its power in each step.
        idle_soc_kwh: Per storage device, its charge in kWh during the whole
            schedule. None for a car that is not plugged in.

    Returns:
        A new ``SolveResult`` with an idle schedule and ``dispatch_suppressed=True``.
    """
    idle_schedule: list[ScheduleStep] = []

    for step in result.schedule:
        idle_devices: dict[str, DeviceSetpoint] = {}
        net_kw = 0.0

        for name, sp in step.devices.items():
            if name in idle_kw:
                # Idle the controllable device but carry the auxiliary fields
                # across unchanged. The solve loop runs
                # assign_control_authority after this function, so the
                # closed-loop flags still hold their build_and_solve defaults
                # here; copying them keeps this function from deciding
                # something that is not its business.
                idle_devices[name] = DeviceSetpoint(
                    kw=idle_kw[name][step.t],
                    type=sp.type,
                    power_limit_kw=sp.power_limit_kw,
                    zero_exchange_active=sp.zero_exchange_active,
                    loadbalance_active=sp.loadbalance_active,
                    soc_kwh=idle_soc_kwh.get(name),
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
