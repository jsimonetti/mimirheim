"""Rules for batteries: BAT-01 to BAT-08.

BAT-07 and BAT-08 restate the periodic full charge of README, "Periodic full
charge (soc_ratchet)". What was last measured is an input, so what is due
follows from the inputs. How far the charge can be reached and held is found by
the solver and reported in ``SolveResult.battery_care``; the schedule must then
deliver what is reported.
"""

import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from mimirheim.config.schema import BatteryConfig, SocRatchetConfig
from mimirheim.core.bundle import BatteryInputs
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.storage import (
    StorageStep,
    cell_power_range_kw,
    derated_limit_kw,
    max_power_kw,
    most_cell_power_kw,
    opposing_directions,
    recovers_the_other_way,
    recovery_problem,
    storage_steps,
)


def _batteries(case: Case) -> Iterator[tuple[str, BatteryConfig, BatteryInputs]]:
    for name, config in case.config.batteries.items():
        if name in case.bundle.battery_inputs:
            yield name, config, case.bundle.battery_inputs[name]


def _steps(case: Case) -> Iterator[tuple[str, BatteryConfig, StorageStep]]:
    for name, config, inputs in _batteries(case):
        for step in storage_steps(case, name, inputs.soc_kwh):
            yield name, config, step


@rule("BAT-01")
def charge_stays_in_range(case: Case) -> Iterator[Finding]:
    """The charge stays between ``min_soc_kwh`` and ``capacity_kwh``.

    A battery that is measured outside that range returns to it as fast as it
    can, and then stays inside.
    """
    batteries = {
        name: (inputs.soc_kwh, config.min_soc_kwh, config.capacity_kwh)
        for name, config, inputs in _batteries(case)
    }
    for name, config, step in _steps(case):
        initial, low, high = batteries[name]
        problem = recovery_problem(
            case,
            step,
            initial,
            low,
            high,
            most_stored_kw=most_cell_power_kw(
                _charge_limit_kw(config, step.before_kwh),
                config.charge_segments,
                config.charge_efficiency_curve,
                charging=True,
            ),
            most_drawn_kw=most_cell_power_kw(
                _discharge_limit_kw(config, step.before_kwh),
                config.discharge_segments,
                config.discharge_efficiency_curve,
                charging=False,
            ),
            min_charge_kw=config.min_charge_kw,
            min_discharge_kw=config.min_discharge_kw,
            must_wait=recovers_the_other_way(case, name, step.t, batteries),
        )
        if problem:
            yield Finding(f"charge in kWh of {problem}", step.t, name)


@rule("BAT-02")
def power_stays_within_the_efficiency_model(case: Case) -> Iterator[Finding]:
    """Power is at most the sum of the segments, or the last point of the curve."""
    for name, config, step in _steps(case):
        for direction, kw, limit in (
            ("charge", step.charge_kw, _max_charge_kw(config)),
            ("discharge", step.discharge_kw, _max_discharge_kw(config)),
        ):
            if kw > limit + TOLERANCE:
                yield Finding(f"{direction} of {kw:.4f} kW is above {limit} kW", step.t, name)


@rule("BAT-03")
def charge_follows_power(case: Case) -> Iterator[Finding]:
    """The change in charge is what the power leaves after losses."""
    for name, config, step in _steps(case):
        if step.after_kwh is None:
            yield Finding("the schedule has no state of charge", step.t, name)
            continue
        stored = cell_power_range_kw(
            step.charge_kw, config.charge_segments, config.charge_efficiency_curve, charging=True
        )
        drawn = cell_power_range_kw(
            step.discharge_kw,
            config.discharge_segments,
            config.discharge_efficiency_curve,
            charging=False,
        )
        lowest = (stored[0] - drawn[1]) * STEP_HOURS
        highest = (stored[1] - drawn[0]) * STEP_HOURS
        change = step.after_kwh - step.before_kwh
        if not lowest - TOLERANCE <= change <= highest + TOLERANCE:
            yield Finding(
                f"charge changes by {change:.4f} kWh, but the power gives "
                f"{lowest:.4f} to {highest:.4f} kWh",
                step.t,
                name,
            )


@rule("BAT-04")
def power_is_derated_near_the_ends(case: Case) -> Iterator[Finding]:
    """Near full and near empty the limit falls with the charge at the start of the step."""
    for name, config, step in _steps(case):
        limits = []
        # At full power BAT-02 applies.
        limit = _charge_limit_kw(config, step.before_kwh)
        if limit < _max_charge_kw(config):
            limits.append(("charge", step.charge_kw, limit))
        limit = _discharge_limit_kw(config, step.before_kwh)
        if limit < _max_discharge_kw(config):
            limits.append(("discharge", step.discharge_kw, limit))
        for direction, kw, limit in limits:
            if kw > limit + TOLERANCE:
                yield Finding(
                    f"{direction} of {kw:.4f} kW is above the {limit:.4f} kW allowed at "
                    f"{step.before_kwh:.4f} kWh",
                    step.t,
                    name,
                )


@rule("BAT-05")
def minimum_power_or_idle(case: Case) -> Iterator[Finding]:
    """A battery runs at or above its minimum power, or not at all."""
    for name, config, step in _steps(case):
        for direction, kw, minimum in (
            ("charge", step.charge_kw, config.min_charge_kw),
            ("discharge", step.discharge_kw, config.min_discharge_kw),
        ):
            if minimum is not None and TOLERANCE < kw < minimum - TOLERANCE:
                yield Finding(f"{direction} of {kw:.4f} kW is below {minimum} kW", step.t, name)


@rule("BAT-06")
def batteries_share_one_direction(case: Case) -> Iterator[Finding]:
    """No battery charges while another discharges; that only loses energy."""
    yield from opposing_directions(case, list(case.config.batteries), "batteries")


@dataclass(frozen=True)
class _FullCharge:
    """What the full-charge policy asks for at the time of the solve.

    Attributes:
        floor_kwh: The raised minimum charge.
        deadline_step: Step from which the charge must be reached, None if it
            is not due within the horizon.
        target_kwh: The charge to reach.
        hold_steps: Number of steps to stay there.
    """

    floor_kwh: float
    deadline_step: int | None
    target_kwh: float
    hold_steps: int


def _full_charge(
    policy: SocRatchetConfig, capacity_kwh: float, inputs: BatteryInputs, now: datetime, steps: int
) -> _FullCharge:
    """Work out what is due, counting from the last measured full charge.

    A battery that was never seen full counts from its first reading. With
    neither, nothing can be due.
    """
    target = capacity_kwh * policy.target_pct / 100
    hold = math.ceil(round(policy.hold_hours / STEP_HOURS, 6))
    since = inputs.last_full_utc or inputs.care_since_utc
    if since is None:
        return _FullCharge(0.0, None, target, hold)
    since = since if since.tzinfo else since.replace(tzinfo=UTC)
    interval = timedelta(days=policy.target_interval_days)
    missed = max(0, (now - since) // interval)
    floor = capacity_kwh * min(missed * policy.step_pct, policy.cap_pct) / 100

    step_length = timedelta(hours=STEP_HOURS)
    remaining = since + interval - now
    if remaining > steps * step_length:
        return _FullCharge(floor, None, target, hold)
    # The last step that ends by the due time. A charge that is overdue, or due
    # before the first step ends, is wanted from the first step.
    return _FullCharge(floor, max(0, remaining // step_length - 1), target, hold)


def _policies(case: Case) -> Iterator[tuple[str, BatteryInputs, _FullCharge]]:
    for name, config, inputs in _batteries(case):
        if config.soc_ratchet.enabled:
            steps = len(case.bundle.horizon_prices)
            yield (
                name,
                inputs,
                _full_charge(
                    config.soc_ratchet, config.capacity_kwh, inputs, case.bundle.solve_time_utc, steps
                ),
            )


@rule("BAT-07")
def charge_stays_above_the_raised_floor(case: Case) -> Iterator[Finding]:
    """Each missed interval raises the minimum charge.

    A battery that starts below the raised floor may not drop below where it
    started. It may charge and return to that level; IMPLEMENTATION_DETAILS
    section 8, "SOC ratchet floor clamp", accepts that.
    """
    for name, inputs, due in _policies(case):
        floor = min(due.floor_kwh, inputs.soc_kwh)
        for step in storage_steps(case, name, inputs.soc_kwh):
            if step.after_kwh is not None and step.after_kwh < floor - TOLERANCE:
                yield Finding(
                    f"charge of {step.after_kwh:.4f} kWh is below the raised floor of "
                    f"{floor:.4f} kWh",
                    step.t,
                    name,
                )


@rule("BAT-08")
def due_full_charge_is_reached_and_held(case: Case) -> Iterator[Finding]:
    """A full charge that is due within the horizon is planned, reached and held.

    The solver may lower the target or shorten the hold when it cannot deliver
    them, and reports that. Whether it could have is not checked here:
    IMPLEMENTATION_DETAILS section 8, "Known under-enforcement cases", accepts
    that it sometimes asks for less than was possible.

    A target that is due but not enforced at all is reported. That is allowed
    only when the solver ran out of time, which a test household must not do.
    """
    for name, inputs, due in _policies(case):
        care = case.result.battery_care.get(name)
        if care is None:
            yield Finding("the result has no status of the full-charge policy", device=name)
            continue
        if due.deadline_step is None:
            if care.enforced_target_kwh is not None:
                yield Finding("a full charge is enforced, but none is due", device=name)
            continue
        if care.full_target_kwh is None or care.deadline_step is None:
            yield Finding("a full charge is due within the horizon, but not planned", device=name)
            continue
        if (
            abs(care.full_target_kwh - due.target_kwh) > TOLERANCE
            or care.deadline_step != due.deadline_step
        ):
            yield Finding(
                f"{care.full_target_kwh} kWh is planned from step {care.deadline_step}, but "
                f"{due.target_kwh} kWh is due from step {due.deadline_step}",
                device=name,
            )
        if care.enforced_target_kwh is None or care.enforced_step is None:
            yield Finding("a full charge is due within the horizon, but not enforced", device=name)
            continue
        if care.enforced_step < due.deadline_step:
            yield Finding(
                f"enforced from step {care.enforced_step}, before the deadline at step "
                f"{due.deadline_step}",
                device=name,
            )
        hold = care.enforced_hold_steps or 0
        # A hold of n steps lies between n + 1 step ends, unless the battery is
        # already full at the start of the horizon.
        starts_full = care.enforced_step == 0 and inputs.soc_kwh >= due.target_kwh - TOLERANCE
        ends = max(1, hold + (0 if starts_full else 1))
        for step in storage_steps(case, name, inputs.soc_kwh):
            if (
                care.enforced_step <= step.t < care.enforced_step + ends
                and step.after_kwh is not None
                and step.after_kwh < care.enforced_target_kwh - TOLERANCE
            ):
                yield Finding(
                    f"charge of {step.after_kwh:.4f} kWh is below the enforced "
                    f"{care.enforced_target_kwh:.4f} kWh",
                    step.t,
                    name,
                )


def _max_charge_kw(config: BatteryConfig) -> float:
    return max_power_kw(config.charge_segments, config.charge_efficiency_curve)


def _max_discharge_kw(config: BatteryConfig) -> float:
    return max_power_kw(config.discharge_segments, config.discharge_efficiency_curve)


def _charge_limit_kw(config: BatteryConfig, soc_kwh: float) -> float:
    """Return the highest charge power at a state of charge, with the derating near full."""
    full = _max_charge_kw(config)
    if config.reduce_charge_above_soc_kwh is None or config.reduce_charge_min_kw is None:
        return full
    return derated_limit_kw(
        soc_kwh,
        full_kw=full,
        from_kwh=config.reduce_charge_above_soc_kwh,
        reduced_kw=config.reduce_charge_min_kw,
        at_kwh=config.capacity_kwh,
    )


def _discharge_limit_kw(config: BatteryConfig, soc_kwh: float) -> float:
    """Return the highest discharge power at a state of charge, with the derating near empty."""
    full = _max_discharge_kw(config)
    if config.reduce_discharge_below_soc_kwh is None or config.reduce_discharge_min_kw is None:
        return full
    return derated_limit_kw(
        soc_kwh,
        full_kw=full,
        from_kwh=config.reduce_discharge_below_soc_kwh,
        reduced_kw=config.reduce_discharge_min_kw,
        at_kwh=config.min_soc_kwh,
    )
