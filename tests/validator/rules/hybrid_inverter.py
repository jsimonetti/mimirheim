"""Rules for hybrid inverters: HI-01 to HI-06.

The schedule publishes the AC power and the state of charge. What the panels
and the battery do on the DC side are the unpublished values ``pv_kw``,
``charge_kw`` and ``discharge_kw``, all in kW at the DC bus.

Restated from IMPLEMENTATION_DETAILS section 8, "Hybrid inverter DC bus power
balance", and the docstring of ``HybridInverterConfig``. HI-05 and HI-06 restate
the ``reduce_*`` and ``min_*_kw`` fields of README, "hybrid_inverters", and the
schema. They limit the battery at the DC bus, not the AC power, which also
carries what the panels give.
"""

from collections.abc import Iterator
from dataclasses import dataclass, replace

from mimirheim.config.schema import HybridInverterConfig
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.storage import StorageStep, derated_limit_kw, recovery_problem, storage_steps


@dataclass(frozen=True)
class _Flows:
    """What a hybrid inverter does in one step.

    Attributes:
        name: Device name.
        config: Its configuration.
        ac: AC power and state of charge, as published. Here "charge" is power
            from the house to the inverter, also when panels produce.
        available_kw: Highest power that the panels can give.
        pv_kw: Power from the panels.
        charge_kw: Power from the DC bus to the battery.
        discharge_kw: Power from the battery to the DC bus.
    """

    name: str
    config: HybridInverterConfig
    ac: StorageStep
    available_kw: float
    pv_kw: float
    charge_kw: float
    discharge_kw: float


def _flows(case: Case) -> Iterator[_Flows]:
    """Yield what each hybrid inverter does in each step.

    An idle schedule keeps the unpublished values of the solve it replaces, so
    they are not used. There the battery rests and the panels give all that they
    can, as in the naive baseline. Without a published state of charge the
    charge is taken as constant, whatever the AC power is.
    """
    for name, config in case.config.hybrid_inverters.items():
        if name not in case.bundle.hybrid_inverter_inputs:
            continue
        inputs = case.bundle.hybrid_inverter_inputs[name]
        dc = [case.internal(name, q) for q in ("pv_kw", "charge_kw", "discharge_kw")]
        for step in storage_steps(case, name, inputs.soc_kwh):
            available = min(max(inputs.pv_forecast_kw[step.t], 0.0), config.max_pv_kw)
            if case.result.dispatch_suppressed:
                pv, charge, discharge = available, 0.0, 0.0
                if step.after_kwh is None:
                    step = replace(step, after_kwh=step.before_kwh)
            else:
                pv, charge, discharge = (values[step.t] for values in dc)
            yield _Flows(name, config, step, available, pv, charge, discharge)


@rule("HI-01")
def dc_bus_balances(case: Case) -> Iterator[Finding]:
    """What comes onto the DC bus leaves it, and the panels give no more than they can.

    The panels may give less than the forecast: the inverter can curtail them.
    AC power is counted net, so taking and giving in one step shows up as a
    loss that the balance does not allow.
    """
    for f in _flows(case):
        if not -TOLERANCE <= f.pv_kw <= f.available_kw + TOLERANCE:
            yield Finding(
                f"the panels give {f.pv_kw:.4f} kW and can give {f.available_kw:.4f} kW",
                f.ac.t,
                f.name,
            )
        efficiency = f.config.inverter_efficiency
        supply = f.pv_kw + f.discharge_kw + f.ac.charge_kw * efficiency
        demand = f.charge_kw + f.ac.discharge_kw / efficiency
        if abs(supply - demand) > TOLERANCE:
            yield Finding(
                f"{supply:.4f} kW comes onto the DC bus and {demand:.4f} kW leaves it", f.ac.t, f.name
            )


@rule("HI-02")
def inverter_charge_stays_in_range(case: Case) -> Iterator[Finding]:
    """The charge stays between ``min_soc_kwh`` and ``capacity_kwh``.

    A battery that is measured outside that range returns to it as fast as it can.
    """
    for f in _flows(case):
        config = f.config
        problem = recovery_problem(
            case,
            replace(f.ac, charge_kw=f.charge_kw, discharge_kw=f.discharge_kw),
            case.bundle.hybrid_inverter_inputs[f.name].soc_kwh,
            config.min_soc_kwh,
            config.capacity_kwh,
            most_stored_kw=_charge_limit_kw(config, f.ac.before_kwh) * config.battery_charge_efficiency,
            most_drawn_kw=_discharge_limit_kw(config, f.ac.before_kwh)
            / config.battery_discharge_efficiency,
            min_charge_kw=config.min_charge_kw,
            min_discharge_kw=config.min_discharge_kw,
        )
        if problem:
            yield Finding(f"charge in kWh of {problem}", f.ac.t, f.name)


@rule("HI-03")
def inverter_charge_follows_power(case: Case) -> Iterator[Finding]:
    """The change in charge is what the battery takes or gives, after losses.

    It does one of the two in a step. Doing both would only lose energy.
    """
    for f in _flows(case):
        if min(f.charge_kw, f.discharge_kw) > TOLERANCE:
            yield Finding(
                f"the battery takes {f.charge_kw:.4f} kW and gives {f.discharge_kw:.4f} kW at once",
                f.ac.t,
                f.name,
            )
        if f.ac.after_kwh is None:
            yield Finding("the schedule has no state of charge", f.ac.t, f.name)
            continue
        expected = STEP_HOURS * (
            f.charge_kw * f.config.battery_charge_efficiency
            - f.discharge_kw / f.config.battery_discharge_efficiency
        )
        change = f.ac.after_kwh - f.ac.before_kwh
        if abs(change - expected) > TOLERANCE:
            yield Finding(
                f"charge changes by {change:.4f} kWh, but the power gives {expected:.4f} kWh",
                f.ac.t,
                f.name,
            )


@rule("HI-04")
def inverter_power_stays_within_limits(case: Case) -> Iterator[Finding]:
    """AC power and battery power stay within what the unit can do.

    The AC limits follow from the DC limits: at most what fills the battery at
    full power, and at most what panels and battery give together.
    """
    for f in _flows(case):
        config, efficiency = f.config, f.config.inverter_efficiency
        for what, kw, limit in (
            ("battery charge", f.charge_kw, config.max_charge_kw),
            ("battery discharge", f.discharge_kw, config.max_discharge_kw),
            ("AC import", f.ac.charge_kw, config.max_charge_kw / efficiency),
            (
                "AC export",
                f.ac.discharge_kw,
                (config.max_discharge_kw + config.max_pv_kw) * efficiency,
            ),
        ):
            if kw > limit + TOLERANCE:
                yield Finding(f"{what} of {kw:.4f} kW is above {limit:.4f} kW", f.ac.t, f.name)


def _charge_limit_kw(config: HybridInverterConfig, soc_kwh: float) -> float:
    """Return the highest charge power at the DC bus at a state of charge."""
    if config.reduce_charge_above_soc_kwh is None or config.reduce_charge_min_kw is None:
        return config.max_charge_kw
    return derated_limit_kw(
        soc_kwh,
        full_kw=config.max_charge_kw,
        from_kwh=config.reduce_charge_above_soc_kwh,
        reduced_kw=config.reduce_charge_min_kw,
        at_kwh=config.capacity_kwh,
    )


def _discharge_limit_kw(config: HybridInverterConfig, soc_kwh: float) -> float:
    """Return the highest discharge power at the DC bus at a state of charge."""
    if config.reduce_discharge_below_soc_kwh is None or config.reduce_discharge_min_kw is None:
        return config.max_discharge_kw
    return derated_limit_kw(
        soc_kwh,
        full_kw=config.max_discharge_kw,
        from_kwh=config.reduce_discharge_below_soc_kwh,
        reduced_kw=config.reduce_discharge_min_kw,
        at_kwh=config.min_soc_kwh,
    )


@rule("HI-05")
def inverter_power_is_derated_near_the_ends(case: Case) -> Iterator[Finding]:
    """Near full and near empty the battery limit falls with the charge at the start of the step."""
    for f in _flows(case):
        config, before = f.config, f.ac.before_kwh
        limits = [
            ("charge", f.charge_kw, _charge_limit_kw(config, before), config.max_charge_kw),
            ("discharge", f.discharge_kw, _discharge_limit_kw(config, before), config.max_discharge_kw),
        ]
        for direction, kw, limit, full in limits:
            # At full power HI-04 applies.
            if limit < full and kw > limit + TOLERANCE:
                yield Finding(
                    f"battery {direction} of {kw:.4f} kW is above the {limit:.4f} kW allowed at "
                    f"{before:.4f} kWh",
                    f.ac.t,
                    f.name,
                )


@rule("HI-06")
def inverter_minimum_power_or_idle(case: Case) -> Iterator[Finding]:
    """The battery charges and discharges at or above its minimum power, or not at all."""
    for f in _flows(case):
        for direction, kw, minimum in (
            ("charge", f.charge_kw, f.config.min_charge_kw),
            ("discharge", f.discharge_kw, f.config.min_discharge_kw),
        ):
            if minimum is not None and TOLERANCE < kw < minimum - TOLERANCE:
                yield Finding(
                    f"battery {direction} of {kw:.4f} kW is below {minimum} kW", f.ac.t, f.name
                )
