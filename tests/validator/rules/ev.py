"""Rules for EV chargers: EV-01 to EV-06.

While no car is connected its state of charge is unknown, so only EV-01 and
EV-06 look at such a charger. A car that leaves within the horizon is connected
until the last step that ends by its departure.
"""

import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta

from mimirheim.config.schema import EvConfig
from mimirheim.core.bundle import EvInputs
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.ranges import spare_kw
from tests.validator.storage import (
    StorageStep,
    cell_power_range_kw,
    derated_limit_kw,
    max_power_kw,
    opposing_directions,
    recovers_the_other_way,
    recovery_problem,
    storage_steps,
)

_STEP = timedelta(hours=STEP_HOURS)

# Far below TOLERANCE. Keeps float error from making a step that just fits too large.
_ROUNDING_KWH = 1e-9

# Allowed when a car cannot have its target. The solver first finds the least by which
# each limit has to be missed, and then may miss it by a little more. Such a bit of the
# temperature of a heavy room is some tenths of a Wh of heat, which the car can miss.
_OUT_OF_REACH_TOLERANCE_KWH = 1e-3


@dataclass(frozen=True)
class _Charger:
    """One charger with the steps in which its car can be used.

    Attributes:
        name: Device name.
        config: Its configuration.
        inputs: The measured state and the wishes for departure.
        first_charge_step: First step that starts within the charging window.
        last_step: Last step that ends by the departure. It is -1 when the car
            leaves during the first step, and None when no departure is known or
            it lies beyond the horizon.
    """

    name: str
    config: EvConfig
    inputs: EvInputs
    first_charge_step: int
    last_step: int | None

    def connected(self, t: int) -> bool:
        """Return whether the car is there during all of step ``t``."""
        return self.inputs.available and (self.last_step is None or t <= self.last_step)

    def may_charge(self, t: int) -> bool:
        """Return whether the car is there and its charging window is open."""
        return self.connected(t) and t >= self.first_charge_step


def _chargers(case: Case) -> Iterator[_Charger]:
    now = case.bundle.solve_time_utc
    for name, config in case.config.ev_chargers.items():
        inputs = case.bundle.ev_inputs.get(name)
        if inputs is None:
            continue
        first = 0
        if inputs.window_earliest is not None:
            first = max(0, math.ceil((inputs.window_earliest - now) / _STEP))
        # A departure in the past is an old message that was never cleared. It
        # says nothing about the car that is connected now.
        leaves = inputs.window_latest
        last = None
        if leaves is not None and leaves > now:
            whole_steps = (leaves - now) // _STEP
            if whole_steps <= len(case.bundle.horizon_prices):
                last = whole_steps - 1
        yield _Charger(name, config, inputs, first, last)


def _steps(case: Case) -> Iterator[tuple[_Charger, StorageStep]]:
    """Yield the steps of every charger with a car, also after that has left."""
    for charger in _chargers(case):
        if charger.inputs.available:
            for step in storage_steps(case, charger.name, charger.inputs.soc_kwh):
                yield charger, step


def _max_charge_kw(config: EvConfig) -> float:
    return max_power_kw(config.charge_segments, None)


def _charge_limit_kw(config: EvConfig, soc_kwh: float) -> float:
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


@rule("EV-01")
def no_power_without_a_car(case: Case) -> Iterator[Finding]:
    """An absent car gets no power, and none is charged before its window opens.

    Nobody knows the charge of a car that is not plugged in, so none is published.
    """
    for charger in _chargers(case):
        for t, setpoint in case.setpoints(charger.name):
            if not charger.inputs.available and setpoint.soc_kwh is not None:
                yield Finding(
                    f"a charge of {setpoint.soc_kwh:.4f} kWh without a car", t, charger.name
                )
            if abs(setpoint.kw) <= TOLERANCE:
                continue
            if not charger.connected(t):
                yield Finding(f"power is {setpoint.kw:.4f} kW without a car", t, charger.name)
            elif setpoint.kw < 0 and not charger.may_charge(t):
                yield Finding(
                    f"charges {-setpoint.kw:.4f} kW before the window opens", t, charger.name
                )


@rule("EV-02")
def charge_and_power_stay_in_range(case: Case) -> Iterator[Finding]:
    """Charge stays between minimum and capacity, and power within the segments.

    A car that is measured outside its range returns to it as fast as its charger
    can, in the steps in which it may. Without discharge segments the highest
    discharge power is zero.
    """
    v2h_cars = {
        c.name: (c.inputs.soc_kwh, c.config.min_soc_kwh, c.config.capacity_kwh)
        for c in _chargers(case)
        if c.inputs.available and c.config.discharge_segments
    }
    for charger, step in _steps(case):
        config = charger.config
        for direction, kw, limit in (
            ("charge", step.charge_kw, _max_charge_kw(config)),
            ("discharge", step.discharge_kw, max_power_kw(config.discharge_segments, None)),
        ):
            if kw > limit + TOLERANCE:
                yield Finding(f"{direction} of {kw:.4f} kW is above {limit} kW", step.t, charger.name)
        stored = drawn = 0.0
        if charger.may_charge(step.t):
            limit = _charge_limit_kw(config, step.before_kwh)
            _, stored = cell_power_range_kw(limit, config.charge_segments, None, charging=True)
        if charger.connected(step.t) and config.discharge_segments:
            limit = max_power_kw(config.discharge_segments, None)
            _, drawn = cell_power_range_kw(limit, config.discharge_segments, None, charging=False)
        problem = recovery_problem(
            case,
            step,
            charger.inputs.soc_kwh,
            config.min_soc_kwh,
            config.capacity_kwh,
            most_stored_kw=stored,
            most_drawn_kw=drawn,
            min_charge_kw=config.min_charge_kw,
            min_discharge_kw=config.min_discharge_kw,
            must_wait=charger.name in v2h_cars
            and recovers_the_other_way(case, charger.name, step.t, v2h_cars),
        )
        if problem:
            yield Finding(f"charge in kWh of {problem}", step.t, charger.name)


@rule("EV-03")
def charge_follows_power(case: Case) -> Iterator[Finding]:
    """The change in charge is what the power leaves after losses."""
    for charger, step in _steps(case):
        if step.after_kwh is None:
            yield Finding("the schedule has no state of charge", step.t, charger.name)
            continue
        config = charger.config
        stored = cell_power_range_kw(step.charge_kw, config.charge_segments, None, charging=True)
        drawn = cell_power_range_kw(
            step.discharge_kw, config.discharge_segments, None, charging=False
        )
        lowest = (stored[0] - drawn[1]) * STEP_HOURS
        highest = (stored[1] - drawn[0]) * STEP_HOURS
        change = step.after_kwh - step.before_kwh
        if not lowest - TOLERANCE <= change <= highest + TOLERANCE:
            yield Finding(
                f"charge changes by {change:.4f} kWh, but the power gives "
                f"{lowest:.4f} to {highest:.4f} kWh",
                step.t,
                charger.name,
            )


def _reachable_kwh(charger: _Charger, last_step: int) -> float:
    """Return the highest charge the car can have at the end of ``last_step``.

    README, "Departure target" and "EV charge derating": the target is lowered
    to what the charger can reach before the deadline. Charging at the limit
    in every step gives the most, also with a taper: more charge lowers the
    limit of the next step by less than it adds, unless the car is full anyway.

    A step at the minimum charge power that would pass the capacity cannot be
    made, so the last bit before full can be unreachable. A number of steps fits
    if it does so with each step at the least, and then the steps can also be
    made larger until the car is full. Where the taper lies below the minimum,
    the minimum does not apply.

    A V2H car could make room by discharging first, but that is not required.
    """
    config = charger.config
    start, capacity = charger.inputs.soc_kwh, config.capacity_kwh
    minimum = config.min_charge_kw or 0.0
    if minimum > _max_charge_kw(config):
        return start
    least, _ = cell_power_range_kw(minimum, config.charge_segments, None, charging=True)
    room = capacity - start + _ROUNDING_KWH

    soc = start
    for made in range(last_step + 1 - charger.first_charge_step):
        limit = _charge_limit_kw(config, soc)
        if limit >= minimum and (made + 1) * least * STEP_HOURS > room:
            break
        # The highest of the range fills the most efficient segments first.
        _, stored = cell_power_range_kw(limit, config.charge_segments, None, charging=True)
        soc = min(capacity, soc + stored * STEP_HOURS)
    return soc


def _kwh_that_fits(case: Case, charger: _Charger, last_step: int) -> float:
    """Return a charge that the car can have at ``last_step`` while all else stays as planned.

    In each step it charges with its own power and what the connection has left,
    or rests when that is below its minimum. This is a plan that the house
    can carry out, so a schedule may leave the car with more, but not with less.
    """
    config = charger.config
    v2h = [name for name, other in case.config.ev_chargers.items() if other.discharge_segments]
    soc = charger.inputs.soc_kwh
    for step in storage_steps(case, charger.name, charger.inputs.soc_kwh):
        if step.t > last_step:
            break
        planned = case.result.schedule[step.t].devices
        others_discharge = charger.name in v2h and any(
            planned[name].kw > TOLERANCE for name in v2h if name in planned
        )
        limit = _charge_limit_kw(config, soc)
        # What the connection leaves for the car if it stops discharging, too. Below
        # zero, the house cannot do without its discharge.
        left = step.charge_kw - step.discharge_kw + max(0.0, spare_kw(case, step.t, "import"))
        kw = min(limit, left)
        if left < -TOLERANCE:
            _, drawn = cell_power_range_kw(
                step.discharge_kw, config.discharge_segments, None, charging=False
            )
            soc -= drawn * STEP_HOURS
            continue
        if others_discharge or kw <= 0.0 or not charger.may_charge(step.t):
            continue
        # Only as much as the car has room for.
        _, stored = cell_power_range_kw(kw, config.charge_segments, None, charging=True)
        room = (config.capacity_kwh - soc) / STEP_HOURS
        if room <= 0.0:
            continue
        if stored > room:
            kw, stored = kw * room / stored, room
        if limit >= (config.min_charge_kw or 0.0) > kw + TOLERANCE:
            continue
        soc += stored * STEP_HOURS
    return soc


@rule("EV-04")
def departure_target_is_met(case: Case) -> Iterator[Finding]:
    """The car leaves with its target charge, or as close to it as it can get.

    The charger limits what is reachable, and so does the rest of the house, for
    instance on a grid connection that is too small. Then 1 Wh less is allowed.
    """
    for charger in _chargers(case):
        target, last = charger.inputs.target_soc_kwh, charger.last_step
        if not charger.inputs.available or target is None or last is None:
            continue
        required = min(target, _reachable_kwh(charger, last))
        required = min(required, _kwh_that_fits(case, charger, last))
        out_of_reach = required < target - TOLERANCE
        tolerance = _OUT_OF_REACH_TOLERANCE_KWH if out_of_reach else TOLERANCE
        for step in storage_steps(case, charger.name, charger.inputs.soc_kwh):
            if (
                step.t == last
                and step.after_kwh is not None
                and step.after_kwh < required - tolerance
            ):
                yield Finding(
                    f"leaves with {step.after_kwh:.4f} kWh; the target is {target} kWh, of which "
                    f"{required:.4f} kWh is reachable",
                    step.t,
                    charger.name,
                )


@rule("EV-05")
def power_is_derated_and_not_below_the_minimum(case: Case) -> Iterator[Finding]:
    """Near full the limit falls, and a charger runs at its minimum power or rests.

    Both follow the charge at the start of the step. Where the limit lies below
    the minimum, the car draws less than the charger offers and only the limit
    applies.
    """
    for charger, step in _steps(case):
        config = charger.config
        limit = _charge_limit_kw(config, step.before_kwh)
        # At full power EV-02 applies.
        if limit < _max_charge_kw(config) and step.charge_kw > limit + TOLERANCE:
            yield Finding(
                f"charge of {step.charge_kw:.4f} kW is above the {limit:.4f} kW allowed at "
                f"{step.before_kwh:.4f} kWh",
                step.t,
                charger.name,
            )
        min_charge = config.min_charge_kw
        if min_charge is not None and limit < min_charge + TOLERANCE:
            min_charge = None
        for direction, kw, minimum in (
            ("charge", step.charge_kw, min_charge),
            ("discharge", step.discharge_kw, config.min_discharge_kw),
        ):
            if minimum is not None and TOLERANCE < kw < minimum - TOLERANCE:
                yield Finding(
                    f"{direction} of {kw:.4f} kW is below {minimum} kW", step.t, charger.name
                )


@rule("EV-06")
def cars_share_one_direction(case: Case) -> Iterator[Finding]:
    """No V2H car charges while another discharges; that only loses energy.

    A car without V2H may charge from another car, because it can have a
    deadline during expensive hours.
    """
    v2h = [name for name, config in case.config.ev_chargers.items() if config.discharge_segments]
    yield from opposing_directions(case, v2h, "cars")
