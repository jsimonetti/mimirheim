"""Rules for combined heat pumps: CHP-01 to CHP-03.

The schedule publishes only the total power. The part of it that heats water
and the part that heats the house are the unpublished values ``hot_water_kw``
and ``space_heating_kw``, both electrical power per step. CHP-01 ties them to
the published power, so the other rules cannot pass on values that have nothing
to do with the schedule.

The indoor temperature is checked by BTM-01.
"""

from collections.abc import Iterator

from mimirheim.config.schema import CombiHeatPumpConfig
from mimirheim.core.bundle import CombiHeatPumpInputs
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.thermal import (
    off_or_rated,
    possible_power,
    short_runs,
    steps_that_water_needs,
    tank_findings,
)


def _heat_pumps(case: Case) -> Iterator[tuple[str, CombiHeatPumpConfig, CombiHeatPumpInputs]]:
    for name, config in case.config.combi_heat_pumps.items():
        if name in case.bundle.combi_hp_inputs:
            yield name, config, case.bundle.combi_hp_inputs[name]


def _total_kw(case: Case, name: str) -> list[float]:
    """Return the power for both uses together in each step."""
    water, space = case.internal(name, "hot_water_kw"), case.internal(name, "space_heating_kw")
    return [w + s for w, s in zip(water, space, strict=True)]


@rule("CHP-01")
def one_use_at_a_time(case: Case) -> Iterator[Finding]:
    """In each step the unit is off, or runs at rated power for one of its uses."""
    for name, config, _ in _heat_pumps(case):
        water = case.internal(name, "hot_water_kw")
        space = case.internal(name, "space_heating_kw")
        for t, setpoint in case.setpoints(name):
            if water[t] > TOLERANCE and space[t] > TOLERANCE:
                yield Finding(
                    f"uses {water[t]:.4f} kW for hot water and {space[t]:.4f} kW for space "
                    "heating at once",
                    t,
                    name,
                )
            elif abs(water[t] + space[t] + setpoint.kw) > TOLERANCE:
                yield Finding(
                    f"publishes {-setpoint.kw:.4f} kW, but uses {water[t] + space[t]:.4f} kW", t, name
                )
        yield from off_or_rated(name, water, config.elec_power_kw)
        yield from off_or_rated(name, space, config.elec_power_kw)


@rule("CHP-02")
def tank_and_heat_demand_are_met(case: Case) -> Iterator[Finding]:
    """The tank stays in its range, and the house gets its ``heat_needed_kwh``.

    A demand of zero means that no space heating is needed
    (``CombiHeatPumpInputs``), so then there is none. With a building model the
    demand is ignored.

    A demand can be more than the unit can give within the horizon. Hot water
    comes first, and all steps that it does not need then heat the house.
    """
    for name, config, inputs in _heat_pumps(case):
        water = case.internal(name, "hot_water_kw")
        possible = possible_power(case, _total_kw(case, name), config.elec_power_kw)
        yield from tank_findings(
            config,
            name,
            inputs.current_temp_c,
            [kw * config.cop_dhw for kw in water],
            [kw * config.cop_dhw for kw in possible],
        )
        if config.building_thermal is not None:
            continue
        space = case.internal(name, "space_heating_kw")
        if inputs.heat_needed_kwh == 0:
            for t, kw in enumerate(space):
                if kw > TOLERANCE:
                    yield Finding(f"heats the house at {kw:.4f} kW without heat demand", t, name)
            continue
        heat = sum(space) * config.cop_sh * STEP_HOURS
        steps = len(space)
        free_steps = steps - steps_that_water_needs(config, inputs.current_temp_c, steps)
        required = inputs.heat_needed_kwh
        if required > free_steps * config.elec_power_kw * config.cop_sh * STEP_HOURS:
            blocked = sum(kw < config.elec_power_kw - TOLERANCE for kw in possible)
            required = (free_steps - blocked) * config.elec_power_kw * config.cop_sh * STEP_HOURS
        if heat < required - TOLERANCE:
            yield Finding(
                f"gives {heat:.4f} kWh of heat, but needs {required:.4f} kWh", device=name
            )


@rule("CHP-03")
def combi_runs_for_its_minimum(case: Case) -> Iterator[Finding]:
    """A unit that starts keeps running for ``min_run_steps``.

    The minimum protects the compressor, so a change of use does not end a run
    (``mimirheim/docs/adr/0007-thermal-device-models.md``).
    """
    for name, config, _ in _heat_pumps(case):
        power = [-setpoint.kw for _, setpoint in case.setpoints(name)]
        yield from short_runs(name, power, config.min_run_steps)
