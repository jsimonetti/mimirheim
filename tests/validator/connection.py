"""What a house needs from the grid connection, and whether it could need less.

Restated from ADR 0013 of mimirheim, "Power that cannot change above a limit". The
grid limits may be exceeded only for devices whose power is no decision, and only as
far as nothing else in the house can help. This is judged without a solver: a change
of one device in one step, which the house can surely carry out, may not lower the
excess. Holds no rules.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import timedelta

from mimirheim.config.schema import (
    BatteryConfig,
    EfficiencyBreakpoint,
    EvConfig,
    PvConfig,
)
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case
from tests.validator.forecasts import own_forecast
from tests.validator.ranges import spare_kw
from tests.validator.storage import cell_power_range_kw, max_power_kw

_STEP = timedelta(hours=STEP_HOURS)

# A change smaller than this in kW is not asked for. The solver finds the smallest
# excess over all steps together, to about 1e-3 kW.
_WORTH_KW = 1e-2


def cannot_be_limited(panels: PvConfig) -> bool:
    """Return whether an array always gives its whole forecast."""
    can = panels.capabilities
    return not (can.power_limit or can.on_off or panels.production_stages)


def _without_a_choice(case: Case) -> set[str]:
    """Return the devices whose power is no decision."""
    config, bundle = case.config, case.bundle
    fixed = set(config.static_loads)
    fixed |= {name for name, panels in config.pv_arrays.items() if cannot_be_limited(panels)}
    for name, load in config.deferrable_loads.items():
        start = bundle.deferrable_start_times.get(name)
        # A run that has ended no longer counts: a window then asks for a new one.
        if start is not None and start + len(load.power_profile) * _STEP > bundle.solve_time_utc:
            fixed.add(name)
    return fixed


def unavoidable_kw(case: Case, t: int, direction: str) -> float:
    """Return what the grid carries in a step when every device with a choice is off."""
    setpoints = case.result.schedule[t].devices
    delivered = sum(setpoints[name].kw for name in _without_a_choice(case) if name in setpoints)
    return delivered if direction == "export" else -delivered


def excess_with(case: Case, t: int, more_kw: float) -> tuple[float, float] | None:
    """Return the power above the limits when a device draws more in step ``t``, or less.

    All other devices keep their plan. Only panels that can be limited, and stores that
    discharge, give less when the device draws less.

    Args:
        case: The schedule.
        t: The step.
        more_kw: The change of the power that the device draws. Negative is less.

    Returns:
        The power in kW above the limit of the connection, and above the cap of
        ``constraints``. None if the house may not do this: only devices without a
        choice may pass a limit, and by no more than they need.
    """
    step = case.result.schedule[t]
    export_kw = step.grid_export_kw - step.grid_import_kw - more_kw
    if not more_kw:
        return _above_limits(case, export_kw)
    found = []
    for less_kw in _less_kw(case, t) if more_kw < 0.0 else [(0.0, 0.0)]:
        kw = _as_far_as_allowed(case, export_kw - less_kw[0], less_kw[1])
        above = _above_limits(case, kw)
        needed_kw = unavoidable_kw(case, t, "export" if kw > 0.0 else "import")
        if max(above) <= TOLERANCE or abs(kw) <= needed_kw + TOLERANCE:
            found.append(above)
    return min(found, default=None)


def _less_kw(case: Case, t: int) -> list[tuple[float, float]]:
    """Return by how much panels and stores could give less in step ``t``.

    Each pair is a whole step of the panels that have only steps, and the most that the
    other devices could give less, by any amount.
    """
    devices, config = case.result.schedule[t].devices, case.config
    steps, any_amount = [0.0], 0.0
    for name, panels in config.pv_arrays.items():
        now_kw = devices[name].kw if name in devices else 0.0
        if panels.production_stages:
            lower = [kw for kw in panels.production_stages if kw < now_kw]
        elif panels.capabilities.power_limit:
            lower = []
            any_amount += now_kw
        else:
            lower = [0.0] if panels.capabilities.on_off else []
        steps = [less + more for less in steps for more in (0.0, *(now_kw - kw for kw in lower))]
    for name in (*config.batteries, *config.hybrid_inverters, *config.ev_chargers):
        if name in devices:
            any_amount += max(0.0, devices[name].kw)
    return [(less, any_amount) for less in steps]


def _as_far_as_allowed(case: Case, export_kw: float, less_kw: float) -> float:
    """Return the export after ``less_kw`` at most took away what is above a limit."""
    cap = case.config.constraints.max_export_kw
    limit = case.config.grid.export_limit_kw
    allowed_kw = limit if cap is None else min(limit, cap)
    return export_kw - min(less_kw, max(0.0, export_kw - allowed_kw))


def _above_limits(case: Case, export_kw: float) -> tuple[float, float]:
    """Return the power above the limit of the connection, and above the cap."""
    grid, caps = case.config.grid, case.config.constraints
    limit, cap = (
        (grid.export_limit_kw, caps.max_export_kw)
        if export_kw > 0.0
        else (grid.import_limit_kw, caps.max_import_kw)
    )
    kw = abs(export_kw)
    return max(0.0, kw - limit), 0.0 if cap is None else max(0.0, kw - cap)


def what_could_help(case: Case, t: int, direction: str, excess_kw: float) -> str | None:
    """Return a change that lowers the excess in step ``t`` and touches no other step.

    Only changes that every house can carry out count, so the answer None does not
    prove that the excess is the least possible. Not looked at: a battery that
    prepares in earlier steps, heating at the time of a surplus, and the battery of
    a hybrid inverter.

    Args:
        case: The schedule.
        t: A step in which the grid power is above a limit.
        direction: The direction of that power.
        excess_kw: How far it is above the limit.
    """
    config, setpoints = case.config, case.result.schedule[t].devices
    # most_kw: a larger change would turn the power around and pass the limit of the other
    # direction, so it does not help. Panels with only a switch, for example, can be on
    # just because a heat pump takes what may not be exported.
    most_kw = spare_kw(case, t, "export" if direction == "import" else "import")
    # A charge that is not bought now can be needed later, and one that is given now can
    # make room for later. So these are judged by their charge.
    stores = {*config.batteries, *_cars_that_discharge(case)}
    fixed = _without_a_choice(case)
    for name, setpoint in setpoints.items():
        if name in fixed or name in stores:
            continue
        if name in config.hybrid_inverters and (
            direction == "import" or _gives_from_its_battery(case, name, t)
        ):
            continue
        # The rest can stay off: each limit that this breaks may be missed.
        kw = setpoint.kw if direction == "export" else -setpoint.kw
        one_step = direction == "export" or name in config.ev_chargers
        if TOLERANCE < kw <= most_kw and (one_step or _run_can_go(case, name, t)):
            return f"{name} could be off"
    if direction == "import":
        for name, panels in config.pv_arrays.items():
            forecast = own_forecast(
                name, case.bundle.pv_forecasts, case.bundle.pv_forecast, len(config.pv_arrays)
            )
            highest_kw = min([panels.max_power_kw, *(panels.production_stages or [])[-1:]])
            more_kw = min(highest_kw, max(0.0, forecast[t])) - setpoints[name].kw
            if TOLERANCE < more_kw <= most_kw:
                return f"{name} could give {more_kw:.4f} kW more"
    for storage in _storages(case):
        helped_kw = storage.could_help_kw(case, t, direction, excess_kw)
        if helped_kw:
            verb = "take" if direction == "export" else "give"
            return f"{storage.name} could {verb} {helped_kw:.4f} kW more"
    return None


@dataclass(frozen=True)
class _Storage:
    """A battery or a connected car, with what limits a change in one step.

    Attributes:
        name: Device name.
        config: Its configuration.
        before_kwh: The measured charge.
        curves: The charge and discharge curve of a battery.
        sharing: The devices that must have the same direction.
        first: First step in which it may charge.
        end: The step after the last one in which it can be used.
    """

    name: str
    config: BatteryConfig | EvConfig
    before_kwh: float
    curves: tuple[Sequence[EfficiencyBreakpoint] | None, Sequence[EfficiencyBreakpoint] | None]
    sharing: list[str]
    first: int
    end: int

    def could_help_kw(self, case: Case, t: int, direction: str, excess_kw: float) -> float:
        """Return by how much this storage alone can lower the excess, or 0.

        The charge is then higher (export) or lower (import) from this step on, and
        its power in all other steps is the same. That needs room between the charge
        and the end of its range in every later step.
        """
        config, charging = self.config, direction == "export"
        schedule = case.result.schedule
        charge = [step.devices[self.name].soc_kwh for step in schedule]
        in_range = config.min_soc_kwh <= self.before_kwh <= config.capacity_kwh
        if not in_range or None in charge or not t < self.end:
            return 0.0
        if charging:
            # With reduced power near full, a higher charge could block a later step.
            if t < self.first or config.reduce_charge_above_soc_kwh is not None:
                return 0.0
            room_kwh = config.capacity_kwh - max(kwh for kwh in charge[t:] if kwh is not None)
        else:
            if isinstance(config, BatteryConfig) and (
                config.reduce_discharge_below_soc_kwh is not None or config.soc_ratchet.enabled
            ):
                return 0.0
            room_kwh = min(kwh for kwh in charge[t:] if kwh is not None) - config.min_soc_kwh
        kw = schedule[t].devices[self.name].kw
        sign = -1.0 if charging else 1.0
        others = [schedule[t].devices[name].kw * sign for name in self.sharing if name != self.name]
        lower = min(others, default=0.0) < -TOLERANCE

        change_kw = excess_kw
        while change_kw >= _WORTH_KW:
            new_kw = kw + sign * change_kw
            if not (lower and new_kw * sign > 0.0) and self._possible(new_kw):
                # The most that this can change the charge, however the segments are used.
                changed = abs(self._cells_kw(new_kw, kw)) * STEP_HOURS
                if changed <= room_kwh - TOLERANCE:
                    return change_kw
            change_kw /= 2
        return 0.0

    def _possible(self, kw: float) -> bool:
        config = self.config
        if kw < 0.0:
            segments, curve, least = config.charge_segments, self.curves[0], config.min_charge_kw
        else:
            segments, curve = config.discharge_segments, self.curves[1]
            least = config.min_discharge_kw
        return kw == 0.0 or (least or 0.0) <= abs(kw) <= max_power_kw(segments, curve)

    def _cells_kw(self, new_kw: float, old_kw: float) -> float:
        """Return the largest difference in power at the cells between two AC powers."""

        def at_cells(kw: float) -> tuple[float, float]:
            into = cell_power_range_kw(
                max(0.0, -kw), self.config.charge_segments, self.curves[0], charging=True
            )
            out = cell_power_range_kw(
                max(0.0, kw), self.config.discharge_segments, self.curves[1], charging=False
            )
            return into[0] - out[1], into[1] - out[0]

        new, old = at_cells(new_kw), at_cells(old_kw)
        return max(abs(new[1] - old[0]), abs(new[0] - old[1]))


def _run_can_go(case: Case, name: str, t: int) -> bool:
    """Return whether the house can do without the whole run of a device around step ``t``.

    A heat pump or an appliance cannot stop halfway. Without its run, no step of it may
    export more than the limit, which could need panels to give less.
    """
    drawn = [-step.devices[name].kw for step in case.result.schedule]
    first = last = t
    while first > 0 and drawn[first - 1] > TOLERANCE:
        first -= 1
    while last + 1 < len(drawn) and drawn[last + 1] > TOLERANCE:
        last += 1
    return all(drawn[s] <= spare_kw(case, s, "export") for s in range(first, last + 1))


def _gives_from_its_battery(case: Case, inverter: str, t: int) -> bool:
    """Return whether the charge of a hybrid inverter falls in a step."""
    before = case.bundle.hybrid_inverter_inputs[inverter].soc_kwh
    if t > 0:
        before = case.result.schedule[t - 1].devices[inverter].soc_kwh or 0.0
    after = case.result.schedule[t].devices[inverter].soc_kwh
    return after is None or after < before - TOLERANCE


def _cars_that_discharge(case: Case) -> list[str]:
    return [name for name, car in case.config.ev_chargers.items() if car.discharge_segments]


def _storages(case: Case) -> Iterator[_Storage]:
    """Yield the batteries, and the cars that can be used for some of the horizon.

    A hybrid inverter is left out: what its battery can take depends on its panels.
    """
    config, bundle = case.config, case.bundle
    steps = len(case.result.schedule)
    for name, battery in config.batteries.items():
        curves = (battery.charge_efficiency_curve, battery.discharge_efficiency_curve)
        soc = bundle.battery_inputs[name].soc_kwh
        yield _Storage(name, battery, soc, curves, list(config.batteries), 0, steps)
    now = bundle.solve_time_utc
    v2h = _cars_that_discharge(case)
    for name, car in config.ev_chargers.items():
        inputs = bundle.ev_inputs[name]
        if not inputs.available:
            continue
        opens, leaves = inputs.window_earliest, inputs.window_latest
        first = 0 if opens is None else max(0, -((now - opens) // _STEP))
        end = steps if leaves is None or leaves <= now else min(steps, (leaves - now) // _STEP)
        sharing = v2h if name in v2h else []
        yield _Storage(name, car, inputs.soc_kwh, (None, None), sharing, first, end)
