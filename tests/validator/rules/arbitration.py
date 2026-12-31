"""Rules for closed-loop control: ARB-01 and ARB-02.

An enforcer measures the current at the grid connection and holds it at zero by
itself. Restated from mimirheim/docs/specs/closed-loop-enforcer.md.

The flags are set after the solve. In a schedule straight from the solver they
are all off, and these rules find nothing. Validate the schedule after control
authority is assigned; ``arbitrated`` in ``tests/validator_support.py`` does that.

Not checked: whether the enforcer that was chosen is the best one, and whether
it has enough room to regulate.
"""

from collections.abc import Iterator

from mimirheim.core.bundle import ScheduleStep
from tests.validator.engine import TOLERANCE, Case, Finding, rule


def _capable(case: Case) -> set[str]:
    """Return the devices that can hold the grid at zero.

    A car can only do so while it is connected.
    """
    config = case.config
    return {
        *(n for n, c in config.batteries.items() if c.capabilities.zero_exchange),
        *(n for n, c in config.hybrid_inverters.items() if c.capabilities.zero_exchange),
        *(n for n, c in config.pv_arrays.items() if c.capabilities.zero_export),
        *(
            n
            for n, c in config.ev_chargers.items()
            if c.capabilities.zero_exchange
            and n in case.bundle.ev_inputs
            and case.bundle.ev_inputs[n].available
        ),
    }


def _enforcers(step: ScheduleStep) -> list[str]:
    return [name for name, setpoint in step.devices.items() if setpoint.zero_exchange_active]


@rule("ARB-01")
def at_most_one_enforcer(case: Case) -> Iterator[Finding]:
    """At most one device enforces, it can do so, and the plan has no exchange then.

    Two controllers on the same current work against each other. An enforcer in
    a step with a planned import or export would undo that plan.
    """
    capable = _capable(case)
    epsilon = case.config.control.exchange_epsilon_kw
    for t, step in enumerate(case.result.schedule):
        enforcers = _enforcers(step)
        if len(enforcers) > 1:
            yield Finding(f"{', '.join(enforcers)} all hold the grid at zero", t)
        exchange = max(step.grid_import_kw, step.grid_export_kw)
        for name in enforcers:
            if name not in capable:
                yield Finding("holds the grid at zero, but cannot do that now", t, name)
            elif exchange > epsilon + TOLERANCE:
                yield Finding(
                    f"holds the grid at zero, while an exchange of {exchange:.4f} kW is planned",
                    t,
                    name,
                )


@rule("ARB-02")
def no_load_balancing_while_a_battery_enforces(case: Case) -> Iterator[Finding]:
    """A car does not follow the solar surplus while a battery or the car itself enforces.

    Both would regulate on the same grid current. A PV array or a hybrid inverter
    that enforces does not stop load balancing; the maintainer decided to keep
    that for hybrid inverters until it is tested on hardware.
    """
    for t, step in enumerate(case.result.schedule):
        batteries = [name for name in _enforcers(step) if name in case.config.batteries]
        for name, setpoint in step.devices.items():
            if not setpoint.loadbalance_active:
                continue
            if batteries:
                yield Finding(
                    f"follows the solar surplus while {', '.join(batteries)} holds the grid at zero",
                    t,
                    name,
                )
            elif setpoint.zero_exchange_active:
                yield Finding("follows the solar surplus and holds the grid at zero", t, name)
