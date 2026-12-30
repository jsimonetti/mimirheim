"""Rules for the household as a whole: BAL-01 and BAL-02.

BAL-02 compares with the configuration. A device that is left out of the
schedule still balances, so BAL-01 alone would not notice it.
"""

from collections.abc import Callable, Iterator, Mapping

from mimirheim.core.bundle import SolveBundle
from tests.validator.engine import TOLERANCE, Case, Finding, rule

# Per device section of the configuration: the type its setpoints carry, and
# the inputs that decide whether a device takes part. None means that a device
# always takes part: PV and static loads fall back to the summed forecast, and
# a deferrable load without a window is in the schedule at zero power.
DEVICE_SECTIONS: dict[str, tuple[str, Callable[[SolveBundle], Mapping[str, object]] | None]] = {
    "batteries": ("battery", lambda b: b.battery_inputs),
    "pv_arrays": ("pv", None),
    "ev_chargers": ("ev_charger", lambda b: b.ev_inputs),
    "deferrable_loads": ("deferrable_load", None),
    "static_loads": ("static_load", None),
    "hybrid_inverters": ("hybrid_inverter", lambda b: b.hybrid_inverter_inputs),
    "thermal_boilers": ("thermal_boiler", lambda b: b.thermal_boiler_inputs),
    "space_heating_hps": ("space_heating_hp", lambda b: b.space_heating_inputs),
    "combi_heat_pumps": ("combi_heat_pump", lambda b: b.combi_hp_inputs),
}


@rule("BAL-01")
def power_balances(case: Case) -> Iterator[Finding]:
    """What is produced and imported equals what is consumed and exported."""
    for t, step in enumerate(case.result.schedule):
        supply = step.grid_import_kw + sum(d.kw for d in step.devices.values() if d.kw > 0)
        demand = step.grid_export_kw - sum(d.kw for d in step.devices.values() if d.kw < 0)
        if abs(supply - demand) > TOLERANCE:
            yield Finding(f"supply is {supply:.4f} kW and demand is {demand:.4f} kW", t)


@rule("BAL-02")
def every_configured_device_takes_part(case: Case) -> Iterator[Finding]:
    """The schedule covers every step and every configured device with inputs."""
    horizon = len(case.bundle.horizon_prices)
    numbers = [step.t for step in case.result.schedule]
    if numbers != list(range(horizon)):
        yield Finding(
            f"the horizon has {horizon} steps, but the schedule has {len(numbers)}"
            + (", numbered out of order" if len(numbers) == horizon else "")
        )

    expected: dict[str, str] = {}
    for section, (kind, inputs) in DEVICE_SECTIONS.items():
        for name in getattr(case.config, section):
            if inputs is None or name in inputs(case.bundle):
                expected[name] = kind

    for t, step in enumerate(case.result.schedule):
        for name, kind in expected.items():
            if name not in step.devices:
                yield Finding(f"the configured {kind} is not in the schedule", t, name)
            elif step.devices[name].type != kind:
                yield Finding(f"a {kind} is scheduled as {step.devices[name].type}", t, name)
        for name in step.devices.keys() - expected.keys():
            yield Finding("is in the schedule, but has no configuration or no inputs", t, name)
